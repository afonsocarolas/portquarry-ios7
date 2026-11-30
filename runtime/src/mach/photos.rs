use super::{xpc, Mach, HEADER_SIZE, SEND_INVALID_DATA, SEND_INVALID_DEST, SEND_TIMED_OUT};
use crate::macho::word;
use crate::vm::Vm;
use pqcpu::mem::Memory;
use std::collections::{HashMap, VecDeque};

pub(crate) const GATEKEEPER: &[u8] = b"com.apple.PersistentURLTranslator.Gatekeeper";
const MAX_INLINE: usize = 16 * 1024;
const MAX_OUT_OF_LINE: usize = 32 * 1024 * 1024;
const MAX_PENDING_BYTES: usize = 64 * 1024 * 1024;
const MAX_CHANNELS: usize = 16;
const MAX_MESSAGES: usize = 64;
const INVALID_REPLY: u32 = 0x10000009;
const SEND_ONCE_DIED: u32 = 71;

enum Request {
    Connect(u32),
    Message {
        channel: u32,
        reply: Option<u32>,
        body: Vec<u8>,
        out_of_line: bool,
    },
}

impl Request {
    fn channel(&self) -> u32 {
        match self {
            Self::Connect(channel) | Self::Message { channel, .. } => *channel,
        }
    }

    fn bytes(&self) -> usize {
        match self {
            Self::Connect(_) => 0,
            Self::Message { body, .. } => body.len(),
        }
    }
}

pub(super) struct PhotoProxy {
    service: u32,
    channels: HashMap<u32, u32>,
    pending: VecDeque<Request>,
    replies_in_flight: usize,
}

impl PhotoProxy {
    pub(super) fn owns(&self, name: u32) -> bool {
        name == self.service || self.channels.contains_key(&name)
    }

    pub(super) fn remove_port(&mut self, name: u32) {
        self.channels
            .retain(|outgoing, incoming| *outgoing != name && *incoming != name);
    }
}

#[derive(Default)]
pub(crate) struct PhotoRelay {
    channels: HashMap<u32, (u32, u32)>,
    replies: HashMap<u32, u32>,
}

impl Mach {
    pub(crate) fn has_photo_requests(&self) -> bool {
        self.photo_proxy
            .as_ref()
            .is_some_and(|proxy| !proxy.pending.is_empty())
    }

    pub(crate) fn install_photo_proxy(&mut self) -> Option<()> {
        let service = self.allocate_name()?;
        self.services.insert(GATEKEEPER.to_vec(), service);
        self.photo_proxy = Some(PhotoProxy {
            service,
            channels: HashMap::new(),
            pending: VecDeque::new(),
            replies_in_flight: 0,
        });
        Some(())
    }

    pub(super) fn photo_proxy_message(
        &mut self,
        destination: u32,
        request: &[u8],
        memory: &mut Memory,
        vm: &mut Vm,
    ) -> Result<(), u32> {
        if !self.send_rights.contains_key(&destination) {
            return Err(SEND_INVALID_DEST);
        }
        if word(request, 16) != 0 {
            return Err(SEND_INVALID_DATA);
        }
        let proxy = self.photo_proxy.as_ref().unwrap();
        if proxy.pending.len() + proxy.replies_in_flight >= MAX_MESSAGES {
            return Err(SEND_TIMED_OUT);
        }
        let (bits, local, message) = (word(request, 0), word(request, 12), word(request, 20));
        let data = &request[HEADER_SIZE..];
        if destination == proxy.service {
            if (bits, local, message) != (0x80000013, 0, xpc::CONNECT) {
                return Err(SEND_INVALID_DATA);
            }
            if proxy.channels.len() >= MAX_CHANNELS {
                return Err(SEND_TIMED_OUT);
            }
            let (outgoing, incoming) = self.open_xpc_channel(data)?;
            let proxy = self.photo_proxy.as_mut().unwrap();
            proxy.channels.insert(outgoing, incoming);
            proxy.pending.push_back(Request::Connect(outgoing));
            return Ok(());
        }
        if message != xpc::MESSAGE || !matches!(bits & 0x7fffffff, 0x13 | 0x1513) {
            return Err(SEND_INVALID_DATA);
        }
        let reply = match (bits & 0x7fffffff, local) {
            (0x13, 0) => None,
            (0x1513, port) if self.replies.contains_key(&port) => Some(port),
            _ => return Err(INVALID_REPLY),
        };
        let out_of_line = bits & 0x80000000 != 0;
        let queued = proxy.pending.iter().map(Request::bytes).sum::<usize>();
        let body = if out_of_line {
            if data.len() != 16
                || word(data, 0) != 1
                || data[15] != 1
                || data[12] > 1
                || data[13] > 1
            {
                return Err(SEND_INVALID_DATA);
            }
            let size = word(data, 8) as usize;
            if !(20..=MAX_OUT_OF_LINE).contains(&size)
                || !size.is_multiple_of(4)
                || queued + size > MAX_PENDING_BYTES
            {
                return Err(SEND_INVALID_DATA);
            }
            let address = word(data, 4);
            let mut body = vec![0; size];
            if !memory.read_raw(address, &mut body) || !dictionary(&body, MAX_OUT_OF_LINE, false) {
                return Err(SEND_INVALID_DATA);
            }
            body.truncate(16 + word(&body, 12) as usize);
            if data[12] == 1 {
                vm.mach_deallocate(memory, u64::from(address), size as u64);
            }
            body
        } else {
            if queued + data.len() > MAX_PENDING_BYTES || !dictionary(data, MAX_INLINE, true) {
                return Err(SEND_INVALID_DATA);
            }
            data.to_vec()
        };
        self.photo_proxy
            .as_mut()
            .unwrap()
            .pending
            .push_back(Request::Message {
                channel: destination,
                reply,
                body,
                out_of_line,
            });
        Ok(())
    }

    fn room_for_photo_message(&self, name: u32) -> bool {
        self.replies
            .get(&name)
            .is_some_and(|port| port.messages.len() < port.queue_limit)
    }

    fn stamp_photo_message(&mut self, name: u32, from: u32) {
        if let Some(message) = self
            .replies
            .get_mut(&name)
            .and_then(|port| port.messages.back_mut())
        {
            message.sender_pid = Some(from);
        }
    }
}

impl PhotoRelay {
    pub(crate) fn exchange(
        &mut self,
        client: &mut Mach,
        daemon: &mut Mach,
        memory: &mut Memory,
        vm: &mut Vm,
    ) -> Result<(), u32> {
        let Some(listener) = daemon
            .services
            .get(GATEKEEPER)
            .copied()
            .filter(|port| daemon.replies.contains_key(port))
        else {
            return Err(SEND_INVALID_DEST);
        };
        let retired: Vec<_> = self
            .channels
            .keys()
            .copied()
            .filter(|channel| {
                !client
                    .photo_proxy
                    .as_ref()
                    .unwrap()
                    .channels
                    .contains_key(channel)
            })
            .collect();
        for channel in retired {
            if let Some((request, callback)) = self.channels.remove(&channel) {
                daemon.destroy_port(request, false);
                daemon.destroy_port(callback, false);
            }
        }

        while let Some(item) = client.photo_proxy.as_ref().unwrap().pending.front() {
            let channel = item.channel();
            let destination = match item {
                Request::Connect(_) => Some(listener),
                Request::Message { .. } => self.channels.get(&channel).map(|ports| ports.0),
            };
            if destination.is_some_and(|name| {
                !daemon.room_for_photo_message(name) && daemon.replies.contains_key(&name)
            }) {
                break;
            }
            let item = client
                .photo_proxy
                .as_mut()
                .unwrap()
                .pending
                .pop_front()
                .unwrap();
            match item {
                Request::Connect(_)
                    if client
                        .photo_proxy
                        .as_ref()
                        .unwrap()
                        .channels
                        .contains_key(&channel) =>
                {
                    let ports = daemon
                        .connect_guest_xpc(GATEKEEPER, memory, vm)?
                        .ok_or(SEND_INVALID_DEST)?;
                    daemon.stamp_photo_message(listener, client.pid);
                    self.channels.insert(channel, ports);
                }
                Request::Connect(_) => (),
                Request::Message {
                    reply,
                    body,
                    out_of_line,
                    ..
                } => {
                    if let Some(reply) = reply {
                        if !client.replies.contains_key(&reply) {
                            continue;
                        }
                    }
                    if let Some(destination) =
                        destination.filter(|name| daemon.replies.contains_key(name))
                    {
                        let remote_reply = if reply.is_some() {
                            daemon.allocate_receive().ok_or(SEND_TIMED_OUT)?
                        } else {
                            0
                        };
                        match forward(
                            daemon,
                            memory,
                            vm,
                            destination,
                            remote_reply,
                            &body,
                            out_of_line,
                        ) {
                            Ok(()) => {
                                daemon.stamp_photo_message(destination, client.pid);
                                if let Some(reply) = reply {
                                    self.replies.insert(remote_reply, reply);
                                }
                            }
                            Err(_) => {
                                if let Some(reply) =
                                    reply.filter(|port| client.room_for_photo_message(*port))
                                {
                                    client.enqueue(
                                        reply,
                                        xpc::packet(reply, SEND_ONCE_DIED, 18, false, &[]),
                                    );
                                }
                                if remote_reply != 0 {
                                    daemon.destroy_port(remote_reply, false);
                                }
                            }
                        }
                    } else if let Some(reply) =
                        reply.filter(|port| client.room_for_photo_message(*port))
                    {
                        client.enqueue(reply, xpc::packet(reply, SEND_ONCE_DIED, 18, false, &[]));
                    }
                }
            }
        }

        let replies: Vec<_> = self.replies.iter().map(|(&from, &to)| (from, to)).collect();
        for (from, to) in replies {
            if !client.replies.contains_key(&to) {
                daemon.destroy_port(from, false);
                self.replies.remove(&from);
            } else if client.room_for_photo_message(to) {
                if let Some(packet) = daemon.take_service_reply(from) {
                    let data = &packet[HEADER_SIZE..];
                    if word(&packet, 0) == 0x1200
                        && word(&packet, 20) == xpc::REPLY
                        && dictionary(data, MAX_INLINE, true)
                    {
                        client.enqueue_guest(to, xpc::packet(to, xpc::REPLY, 18, false, data));
                        client.stamp_photo_message(to, daemon.pid);
                    } else {
                        client.enqueue(to, xpc::packet(to, SEND_ONCE_DIED, 18, false, &[]));
                    }
                    self.replies.remove(&from);
                }
            }
        }
        for (&channel, &(_, callback)) in &self.channels {
            let Some(&incoming) = client.photo_proxy.as_ref().unwrap().channels.get(&channel)
            else {
                continue;
            };
            while client.room_for_photo_message(incoming) {
                let Some(message) = daemon.replies.get_mut(&callback).and_then(|port| {
                    let message = port.messages.pop_front()?;
                    port.sequence = port.sequence.wrapping_add(1);
                    Some(message)
                }) else {
                    break;
                };
                daemon.notify_send_possible(callback);
                let packet = message.bytes;
                let data = &packet[HEADER_SIZE..];
                if word(&packet, 0) == 0x1100
                    && word(&packet, 20) == xpc::MESSAGE
                    && dictionary(data, MAX_INLINE, true)
                {
                    client.enqueue_guest(
                        incoming,
                        xpc::packet(incoming, xpc::MESSAGE, 17, false, data),
                    );
                    client.stamp_photo_message(incoming, daemon.pid);
                }
            }
        }
        client.photo_proxy.as_mut().unwrap().replies_in_flight = self.replies.len();
        Ok(())
    }
}

fn dictionary(body: &[u8], maximum: usize, exact: bool) -> bool {
    if !(20..=maximum).contains(&body.len()) || !body.len().is_multiple_of(4) {
        return false;
    }
    let declared = word(body, 12) as usize;
    word(body, 0) == xpc::MAGIC
        && word(body, 4) == xpc::VERSION
        && word(body, 8) == xpc::DICTIONARY
        && (4..=body.len() - 16).contains(&declared)
        && (!exact || declared == body.len() - 16)
        && word(body, 16) as usize <= (declared - 4) / 8
}

fn forward(
    daemon: &mut Mach,
    memory: &mut Memory,
    vm: &mut Vm,
    destination: u32,
    reply: u32,
    body: &[u8],
    out_of_line: bool,
) -> Result<(), u32> {
    let (address, size, complex, payload) = if out_of_line {
        let size = body.len() as u32;
        let address = vm.allocate(memory, size, 3)?;
        if !memory.write_raw(address, body) {
            let _ = vm.deallocate(memory, address, size);
            return Err(SEND_INVALID_DATA);
        }
        let transfer: Vec<_> = [1, address, size, 0x01000101]
            .into_iter()
            .flat_map(u32::to_le_bytes)
            .collect();
        (address, size, 0x80000000, transfer)
    } else {
        (0, 0, 0, body.to_vec())
    };
    let bits = if reply == 0 { 0x13 } else { 0x1513 };
    let mut packet: Vec<_> = [
        bits | complex,
        (HEADER_SIZE + payload.len()) as u32,
        destination,
        reply,
        0,
        xpc::MESSAGE,
    ]
    .into_iter()
    .flat_map(u32::to_le_bytes)
    .collect();
    packet.extend(payload);
    let sent = daemon.send_local(&packet, memory, vm);
    if sent.is_err() && out_of_line {
        let _ = vm.deallocate(memory, address, size);
    }
    sent
}
