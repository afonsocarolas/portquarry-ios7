use crate::macho::word;
use crate::notify::{self, Notify};
use crate::vm::{Vm, MEMORY_SIZE};
use pqcpu::mem::Memory;
use std::collections::{BTreeSet, HashMap, VecDeque};

const HOST_PORT: u32 = 0x103;
const TASK_PORT: u32 = 0x10b;
pub(crate) const THREAD_PORT: u32 = 0x10f;
const BOOTSTRAP_PORT: u32 = 0x113;
const SYSTEM_CLOCK_PORT: u32 = 0x117;
const CALENDAR_CLOCK_PORT: u32 = 0x11b;
const IO_MASTER_PORT: u32 = 0x11f;
const NOTIFY_PORT: u32 = 0x123;
const HOST_INFO: u32 = 200;
const HOST_GET_CLOCK_SERVICE: u32 = 206;
const MACH_PORTS_LOOKUP: u32 = 3404;
const TASK_GET_SPECIAL_PORT: u32 = 3409;
const TASK_GET_EXCEPTION_PORTS: u32 = 3414;
const SEMAPHORE_CREATE: u32 = 3418;
const SEMAPHORE_DESTROY: u32 = 3419;
const HEADER_SIZE: usize = 24;
const MAX_MESSAGE: u32 = 1024 * 1024;
const QUEUE_LIMIT: usize = 5;
pub(crate) const NDR: [u8; 8] = [0, 0, 0, 0, 1, 0, 0, 0];
const KERN_INVALID_ADDRESS: u32 = 1;
const KERN_RESOURCE_SHORTAGE: u32 = 6;
pub(crate) const KERN_INVALID_ARGUMENT: u32 = 4;
const KERN_INVALID_NAME: u32 = 15;
pub(crate) const KERN_NOT_WAITING: u32 = 24;
pub(crate) const KERN_TERMINATED: u32 = 37;
pub(crate) const KERN_OPERATION_TIMED_OUT: u32 = 49;
pub(crate) const KERN_INVALID_VALUE: u32 = 18;

const SEND: u32 = 1;
const RECEIVE: u32 = 2;
const RECEIVE_LARGE: u32 = 4;
const SEND_TIMEOUT: u32 = 0x10;
const RECEIVE_TIMEOUT: u32 = 0x100;
const SEND_INVALID_DATA: u32 = 0x10000002;
const SEND_INVALID_DEST: u32 = 0x10000003;
const SEND_TIMED_OUT: u32 = 0x10000004;
const RECEIVE_INVALID_NAME: u32 = 0x10004002;
const RECEIVE_TIMED_OUT: u32 = 0x10004003;
const RECEIVE_TOO_LARGE: u32 = 0x10004004;
const RECEIVE_INVALID_DATA: u32 = 0x10004008;
const RECEIVE_INVALID_TRAILER: u32 = 0x1000400f;

struct ReceivePort {
    messages: VecDeque<QueuedMessage>,
    queue_limit: usize,
    sequence: u32,
    context: u64,
}

struct QueuedMessage {
    arrival: u64,
    bytes: Vec<u8>,
}

impl ReceivePort {
    fn new() -> Self {
        Self {
            messages: VecDeque::new(),
            queue_limit: QUEUE_LIMIT,
            sequence: 0,
            context: 0,
        }
    }

    fn dequeue(&mut self) {
        self.messages.pop_front();
        self.sequence = self.sequence.wrapping_add(1);
    }
}

pub(crate) struct Mach {
    next_port: u32,
    replies: HashMap<u32, ReceivePort>,
    port_sets: HashMap<u32, BTreeSet<u32>>,
    next_message: u64,
    send_rights: HashMap<u32, u32>,
    semaphores: HashMap<u32, u32>,
    wide_context: bool,
    notify: Notify,
    services: HashMap<Vec<u8>, u32>,
    owned_prefix: Option<Vec<u8>>,
}

impl Mach {
    pub(crate) fn new(wide_context: bool) -> Self {
        Self {
            next_port: 0x203,
            replies: HashMap::new(),
            port_sets: HashMap::new(),
            next_message: 0,
            send_rights: [
                TASK_PORT,
                HOST_PORT,
                THREAD_PORT,
                BOOTSTRAP_PORT,
                IO_MASTER_PORT,
                NOTIFY_PORT,
            ]
            .into_iter()
            .map(|port| (port, 1))
            .collect(),
            semaphores: HashMap::new(),
            wide_context,
            notify: Notify::new(),
            services: [(notify::SERVICE.to_vec(), NOTIFY_PORT)].into(),
            owned_prefix: None,
        }
    }

    pub(crate) fn trap(
        &mut self,
        number: i32,
        registers: &[u32; 16],
        memory: &mut Memory,
        current_thread: u32,
        vm: &mut Vm,
    ) -> Option<u32> {
        Some(match number {
            -15..=-10 if registers[0] != TASK_PORT => KERN_INVALID_ARGUMENT,
            -10 => vm.mach_allocate(
                memory,
                registers[1],
                wide_word(registers[2], registers[3]),
                registers[4],
                true,
            ),
            -11 => vm.mach_allocate(
                memory,
                registers[1],
                u64::from(registers[2]),
                registers[3],
                false,
            ),
            -12 => vm.mach_deallocate(
                memory,
                wide_word(registers[1], registers[2]),
                wide_word(registers[3], registers[4]),
            ),
            -13 => vm.mach_deallocate(memory, u64::from(registers[1]), u64::from(registers[2])),
            -14 if registers[5] > 1 => KERN_INVALID_ARGUMENT,
            -14 if registers[2] != 0 || registers[4] != 0 => KERN_INVALID_ADDRESS,
            -14 => vm.mach_protect(
                memory,
                u64::from(registers[1]),
                u64::from(registers[3]),
                registers[5] != 0,
                registers[6],
            ),
            -15 if registers[3] > 1 => KERN_INVALID_ARGUMENT,
            -15 => vm.mach_protect(
                memory,
                u64::from(registers[1]),
                u64::from(registers[2]),
                registers[3] != 0,
                registers[4],
            ),
            -16 => {
                let [task, right, output] = registers[..3].try_into().unwrap();
                if task != TASK_PORT || !matches!(right, 1 | 3) {
                    KERN_INVALID_ARGUMENT
                } else if let Some(port) = self.allocate_name() {
                    if !memory.write_raw(output, &port.to_le_bytes()) {
                        KERN_INVALID_ADDRESS
                    } else {
                        if right == 1 {
                            self.replies.insert(port, ReceivePort::new());
                        } else {
                            self.port_sets.insert(port, BTreeSet::new());
                        }
                        0
                    }
                } else {
                    KERN_RESOURCE_SHORTAGE
                }
            }
            -17 if registers[0] == TASK_PORT => self.destroy_port(registers[1]),
            -17 => KERN_INVALID_ARGUMENT,
            -18 => self.deallocate_send(registers[0], registers[1]),
            -19 => self.change_send_refs(
                registers[0],
                registers[1],
                registers[2],
                registers[3] as i32,
            ),
            -20 if registers[0] == TASK_PORT => self.move_member(registers[1], registers[2]),
            -22 | -23 if registers[0] == TASK_PORT => {
                self.change_membership(registers[1], registers[2], number == -22)
            }
            -20 | -22 | -23 => KERN_INVALID_ARGUMENT,
            -21 => {
                let [task, name, port, disposition] = registers[..4].try_into().unwrap();
                if task != TASK_PORT
                    || name != port
                    || disposition != 20
                    || !self.replies.contains_key(&port)
                {
                    KERN_INVALID_ARGUMENT
                } else {
                    self.issue_send(port);
                    0
                }
            }
            -26 => self.allocate_receive().unwrap_or(0),
            -27 => self.issue_send(current_thread),
            -28 => self.issue_send(TASK_PORT),
            -29 => self.issue_send(HOST_PORT),
            -31 => self.message(registers[..5].try_into().unwrap(), memory, vm),
            -89 => {
                let timebase = [1, 0, 0, 0, 1, 0, 0, 0];
                if memory.write_raw(registers[0], &timebase) {
                    0
                } else {
                    1
                } // KERN_INVALID_ADDRESS
            }
            _ => return None,
        })
    }

    fn allocate_receive(&mut self) -> Option<u32> {
        let port = self.allocate_name()?;
        self.replies.insert(port, ReceivePort::new());
        Some(port)
    }

    fn move_member(&mut self, name: u32, group: u32) -> u32 {
        if !self.replies.contains_key(&name) || (group != 0 && !self.port_sets.contains_key(&group))
        {
            return KERN_INVALID_ARGUMENT;
        }
        for group in self.port_sets.values_mut() {
            group.remove(&name);
        }
        if group != 0 {
            self.port_sets.get_mut(&group).unwrap().insert(name);
        }
        0
    }

    fn change_membership(&mut self, name: u32, group: u32, joining: bool) -> u32 {
        let Some(group) = self.port_sets.get_mut(&group) else {
            return 17;
        }; // KERN_INVALID_RIGHT.
        if !self.replies.contains_key(&name) {
            return 20;
        } // KERN_INVALID_CAPABILITY.
        if joining {
            if group.insert(name) {
                0
            } else {
                11
            } // KERN_ALREADY_IN_SET.
        } else if group.remove(&name) {
            0
        } else {
            12
        } // KERN_NOT_IN_SET.
    }

    fn destroy_port(&mut self, name: u32) -> u32 {
        if self.port_sets.remove(&name).is_some() {
            return 0;
        }
        if self.replies.remove(&name).is_none() {
            return if self.send_rights.contains_key(&name) {
                17
            } else {
                KERN_INVALID_NAME
            };
        }
        self.send_rights.remove(&name);
        for group in self.port_sets.values_mut() {
            group.remove(&name);
        }
        self.notify.remove_port(name);
        for port in self.services.values_mut().filter(|port| **port == name) {
            *port = 0;
        }
        0
    }

    fn enqueue(&mut self, port: u32, bytes: Vec<u8>) {
        let arrival = self.next_message;
        self.next_message = self.next_message.wrapping_add(1);
        self.replies
            .get_mut(&port)
            .unwrap()
            .messages
            .push_back(QueuedMessage { arrival, bytes });
    }

    pub(crate) fn declare_services(
        &mut self,
        services: impl IntoIterator<Item = Vec<u8>>,
        owned_prefix: Option<Vec<u8>>,
    ) {
        for service in services {
            self.services.entry(service).or_default();
        }
        self.owned_prefix = owned_prefix;
    }

    pub(crate) fn new_thread_port(&mut self) -> Option<u32> {
        let port = self.allocate_name()?;
        Some(self.issue_send(port))
    }

    fn allocate_name(&mut self) -> Option<u32> {
        let port = self.next_port;
        self.next_port = port.checked_add(4)?;
        Some(port)
    }

    pub(crate) fn release_thread_send(&mut self, port: u32) {
        self.deallocate_send(TASK_PORT, port);
    }

    pub(crate) fn has_semaphore(&self, port: u32) -> bool {
        self.semaphores.contains_key(&port)
    }

    pub(crate) fn semaphore_acquire(&mut self, port: u32) -> Option<bool> {
        self.semaphores.get_mut(&port).map(|count| {
            let available = *count != 0;
            *count -= u32::from(available);
            available
        })
    }

    pub(crate) fn semaphore_give(&mut self, port: u32) {
        if let Some(count) = self.semaphores.get_mut(&port) {
            *count = count.saturating_add(1);
        }
    }

    fn issue_send(&mut self, port: u32) -> u32 {
        let rights = self.send_rights.entry(port).or_default();
        *rights = rights.saturating_add(1);
        port
    }

    fn deallocate_send(&mut self, task: u32, port: u32) -> u32 {
        self.change_send_refs(task, port, 0, -1)
    }

    fn change_send_refs(&mut self, task: u32, port: u32, right: u32, delta: i32) -> u32 {
        if task != TASK_PORT {
            return KERN_INVALID_ARGUMENT;
        }
        if right != 0 {
            return KERN_INVALID_ARGUMENT;
        }
        let Some(rights) = self.send_rights.get_mut(&port) else {
            return KERN_INVALID_NAME;
        };
        let Some(remaining) = rights.checked_add_signed(delta) else {
            return KERN_INVALID_NAME;
        };
        if remaining == 0 {
            self.send_rights.remove(&port);
        } else {
            *rights = remaining;
        }
        0
    }

    fn message(
        &mut self,
        [address, options, send_size, receive_size, receive_name]: [u32; 5],
        memory: &mut Memory,
        vm: &mut Vm,
    ) -> u32 {
        if options & !(SEND | RECEIVE | RECEIVE_LARGE | SEND_TIMEOUT | RECEIVE_TIMEOUT | 0x0f000000)
            != 0
            || options & (SEND | RECEIVE) == 0
        {
            return if options & SEND != 0 {
                SEND_INVALID_DATA
            } else {
                RECEIVE_INVALID_DATA
            };
        }
        if options & SEND != 0 {
            if !(HEADER_SIZE as u32..=MAX_MESSAGE).contains(&send_size) || send_size % 4 != 0 {
                return SEND_INVALID_DATA;
            }
            let mut request = vec![0; send_size as usize];
            if !memory.read_raw(address, &mut request) {
                return SEND_INVALID_DATA;
            }
            if let Err(error) = self.send(&request, memory, vm) {
                return error;
            }
        }
        if options & RECEIVE == 0 {
            return 0;
        }
        let trailer_words = match options >> 24 {
            0 => 2,
            1 => 3,
            2 => 5,
            3 => 13,
            4 => 15,
            7 | 8 => 17,
            _ => return RECEIVE_INVALID_TRAILER,
        };
        let receive_port = if let Some(group) = self.port_sets.get(&receive_name) {
            group
                .iter()
                .filter_map(|&port| {
                    Some((self.replies.get(&port)?.messages.front()?.arrival, port))
                })
                .min()
                .map(|(_, port)| port)
        } else if self.replies.contains_key(&receive_name) {
            Some(receive_name)
        } else {
            return RECEIVE_INVALID_NAME;
        };
        let Some(port) = receive_port.and_then(|port| self.replies.get_mut(&port)) else {
            return RECEIVE_TIMED_OUT;
        };
        let Some(reply) = port.messages.front().map(|message| &message.bytes) else {
            // Thread parking is handled by the scheduler once it owns this receive queue.
            return RECEIVE_TIMED_OUT;
        };
        let trailer_size = trailer_words * 4;
        if (receive_size as usize) < reply.len() + trailer_size {
            let size = word(reply, 4).to_le_bytes();
            if options & RECEIVE_LARGE == 0 {
                port.dequeue();
            }
            if receive_size >= 8
                && !address
                    .checked_add(4)
                    .is_some_and(|pointer| memory.write_raw(pointer, &size))
            {
                return RECEIVE_INVALID_DATA;
            }
            return RECEIVE_TOO_LARGE;
        }
        let mut trailer = [0u32; 17];
        trailer[1] = trailer_size as u32; // MACH_MSG_TRAILER_FORMAT_0.
        trailer[2] = port.sequence;
        trailer[4] = 1; // Kernel security token.
        trailer[13] = port.context as u32;
        trailer[14] = (port.context >> 32) as u32;
        let mut packet = Vec::with_capacity(reply.len() + trailer_size);
        packet.extend(reply);
        packet.extend(
            trailer[..trailer_words]
                .iter()
                .flat_map(|word| word.to_le_bytes()),
        );
        if !memory.write_raw(address, &packet) {
            return RECEIVE_INVALID_DATA;
        }
        port.dequeue();
        0
    }

    fn send(&mut self, request: &[u8], memory: &mut Memory, vm: &mut Vm) -> Result<(), u32> {
        let destination = word(request, 8);
        if !self.send_rights.contains_key(&destination) {
            return Err(SEND_INVALID_DEST);
        }
        let message_id = word(request, 20);
        let route = (destination, message_id);
        let request_bits = word(request, 0);
        let expected_bits = if route == (TASK_PORT, SEMAPHORE_DESTROY)
            || route == (BOOTSTRAP_PORT, 403)
            || destination == TASK_PORT && matches!(message_id, 3812 | 3826 | 4811)
            || destination == NOTIFY_PORT && request_bits & 0x80000000 != 0
        {
            0x80001513
        } else {
            0x1513
        };
        if request_bits != expected_bits {
            return Err(SEND_INVALID_DATA);
        }
        let reply_port = word(request, 12);
        let queue = self.replies.get(&reply_port).ok_or(SEND_INVALID_DATA)?;
        if queue.messages.len() >= queue.queue_limit {
            return Err(SEND_TIMED_OUT);
        }
        let body = &request[HEADER_SIZE..];
        let mut reply = vec![0; HEADER_SIZE];
        let mut reply_bits = 18u32 << 8;
        if route == (HOST_PORT, HOST_INFO) {
            if body.len() != 16 {
                return Err(SEND_INVALID_DATA);
            }
            reply.extend(NDR);
            let words: &[u32] = match word(body, 8) {
                1 => &[1, 1, MEMORY_SIZE, 12, 9, 0, 1, 1, 1, 1, MEMORY_SIZE, 0],
                5 => &[80, 64, 52, 31, 0, 0, 0, 127],
                _ => &[],
            };
            if body[..8] != NDR || words.is_empty() {
                reply.extend(4u32.to_le_bytes()); // KERN_INVALID_ARGUMENT
            } else {
                let count = word(body, 12).min(words.len() as u32);
                reply.extend(0u32.to_le_bytes());
                reply.extend(count.to_le_bytes());
                for word in &words[..count as usize] {
                    reply.extend(word.to_le_bytes());
                }
            }
        } else if matches!(
            (destination, message_id),
            (HOST_PORT, HOST_GET_CLOCK_SERVICE) | (TASK_PORT, TASK_GET_SPECIAL_PORT)
        ) {
            if body.len() != 12 {
                return Err(SEND_INVALID_DATA);
            }
            let port = match (destination, word(body, 8)) {
                (TASK_PORT, 4) => Some(BOOTSTRAP_PORT),
                (HOST_PORT, 0) => Some(SYSTEM_CLOCK_PORT),
                (HOST_PORT, 1) => Some(CALENDAR_CLOCK_PORT),
                _ => None,
            };
            if let Some(port) = port.filter(|_| body[..8] == NDR) {
                self.issue_send(port);
                reply_bits |= 0x80000000;
                append_port(&mut reply, port, 17);
            } else {
                reply.extend(NDR);
                reply.extend(4u32.to_le_bytes());
            }
        } else if destination == BOOTSTRAP_PORT && (402..=404).contains(&message_id) {
            let (complex, body) = self.bootstrap(message_id, body).ok_or(SEND_INVALID_DATA)?;
            if complex {
                reply_bits |= 0x80000000;
            }
            reply.extend(body);
        } else if destination == NOTIFY_PORT {
            let result = self
                .notify
                .request(message_id, body, memory, |port| {
                    self.replies.contains_key(&port)
                })
                .ok_or(SEND_INVALID_DATA)?;
            for (port, token) in result.posts {
                self.post_notification(port, token);
            }
            reply.extend(result.body);
        } else if destination == TASK_PORT && matches!(message_id, 3812 | 3826 | 4811) {
            reply.extend(NDR);
            match vm_map(message_id, body, memory, vm).ok_or(SEND_INVALID_DATA)? {
                Ok(address) => {
                    reply.extend(0u32.to_le_bytes());
                    reply.extend(address.to_le_bytes());
                    if message_id == 4811 {
                        reply.extend(0u32.to_le_bytes());
                    }
                }
                Err(status) => reply.extend(status.to_le_bytes()),
            }
        } else if route == (TASK_PORT, MACH_PORTS_LOOKUP) {
            if !body.is_empty() {
                return Err(SEND_INVALID_DATA);
            }
            reply_bits |= 0x80000000;
            // A direct launch inherits three empty registered ports.
            let address = vm.allocate(memory, 12, 3).map_err(|_| SEND_TIMED_OUT)?;
            reply.extend(1u32.to_le_bytes());
            reply.extend(address.to_le_bytes());
            reply.extend(3u32.to_le_bytes());
            reply.extend([1, 1, 17, 2]);
            reply.extend(NDR);
            reply.extend(3u32.to_le_bytes());
        } else if route == (TASK_PORT, TASK_GET_EXCEPTION_PORTS) {
            if body.len() != 12 {
                return Err(SEND_INVALID_DATA);
            }
            reply_bits |= 0x80000000;
            reply.extend(32u32.to_le_bytes());
            for _ in 0..32 {
                reply.extend([0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 17, 0]);
            }
            reply.extend(NDR);
            reply.extend(0u32.to_le_bytes());
        } else if route == (TASK_PORT, 3217) {
            if body.len() != 20 {
                return Err(SEND_INVALID_DATA);
            }
            let port = self.replies.get(&word(body, 8));
            reply.extend(NDR);
            if body[..8] != NDR || word(body, 12) != 1 || word(body, 16) == 0 {
                reply.extend(KERN_INVALID_ARGUMENT.to_le_bytes());
            } else if let Some(port) = port {
                reply.extend(0u32.to_le_bytes());
                reply.extend(1u32.to_le_bytes());
                reply.extend((port.queue_limit as u32).to_le_bytes());
            } else {
                reply.extend(KERN_INVALID_NAME.to_le_bytes());
            }
        } else if route == (TASK_PORT, 3218) {
            if body.len() < 20 {
                return Err(SEND_INVALID_DATA);
            }
            let (flavor, count) = (word(body, 12), word(body, 16) as usize);
            if count > (body.len() - 20) / 4 || body.len() != 20 + count * 4 {
                return Err(SEND_INVALID_DATA);
            }
            let mut status = KERN_INVALID_ARGUMENT;
            if let Some(port) = self
                .replies
                .get_mut(&word(body, 8))
                .filter(|_| body[..8] == NDR)
            {
                if flavor == 1 && count != 0 && word(body, 20) <= 1024 {
                    port.queue_limit = word(body, 20) as usize;
                    status = 0;
                } else if flavor == 4 && count == 0 && self.wide_context {
                    // All receive rights belong to this task, so no priority donation is needed.
                    status = 0;
                }
            }
            reply.extend(NDR);
            reply.extend(status.to_le_bytes());
        } else if destination == TASK_PORT && matches!(message_id, 3228 | 3229) {
            let setting = message_id == 3229;
            let width = if self.wide_context { 8 } else { 4 };
            if body.len() != 12 + if setting { width } else { 0 } {
                return Err(SEND_INVALID_DATA);
            }
            reply.extend(NDR);
            if let Some(port) = self
                .replies
                .get_mut(&word(body, 8))
                .filter(|_| body[..8] == NDR)
            {
                if setting {
                    let mut context = [0; 8];
                    context[..width].copy_from_slice(&body[12..]);
                    port.context = u64::from_le_bytes(context);
                }
                reply.extend(0u32.to_le_bytes());
                if !setting {
                    reply.extend(&port.context.to_le_bytes()[..width]);
                }
            } else {
                reply.extend(KERN_INVALID_ARGUMENT.to_le_bytes());
            }
        } else if route == (TASK_PORT, SEMAPHORE_CREATE) {
            if body.len() != 16 {
                return Err(SEND_INVALID_DATA);
            }
            let initial = word(body, 12);
            let status = if body[..8] != NDR || word(body, 8) > 1 || initial > i32::MAX as u32 {
                KERN_INVALID_ARGUMENT
            } else if let Some(port) = self.allocate_name() {
                self.semaphores.insert(port, initial);
                self.issue_send(port);
                reply_bits |= 0x80000000;
                append_port(&mut reply, port, 17);
                0
            } else {
                KERN_RESOURCE_SHORTAGE
            };
            if status != 0 {
                reply.extend(NDR);
                reply.extend(status.to_le_bytes());
            }
        } else if route == (TASK_PORT, SEMAPHORE_DESTROY) {
            if body.len() != 16
                || word(body, 0) != 1
                || body[15] != 0
                || !matches!(body[14], 17 | 19)
            {
                return Err(SEND_INVALID_DATA);
            }
            let status = if self.semaphores.remove(&word(body, 4)).is_some() {
                0
            } else {
                KERN_INVALID_ARGUMENT
            };
            reply.extend(NDR);
            reply.extend(status.to_le_bytes());
        } else {
            reply.extend(NDR);
            reply.extend((-303i32).to_le_bytes()); // MIG_BAD_ID
        }
        let size = reply.len() as u32;
        reply[0..4].copy_from_slice(&reply_bits.to_le_bytes());
        reply[4..8].copy_from_slice(&size.to_le_bytes());
        reply[12..16].copy_from_slice(&reply_port.to_le_bytes());
        reply[20..24].copy_from_slice(&message_id.wrapping_add(100).to_le_bytes());
        self.enqueue(reply_port, reply);
        Ok(())
    }

    fn bootstrap(&mut self, id: u32, mut body: &[u8]) -> Option<(bool, Vec<u8>)> {
        let status = |result: u32| {
            let mut body = NDR.to_vec();
            body.extend(result.to_le_bytes());
            (false, body)
        };
        let (registration, disposition) = if id == 403 {
            if body.len() < 16
                || word(body, 0) != 1
                || body[15] != 0
                || !matches!(body[14], 17 | 19 | 20)
            {
                return None;
            }
            let values = (word(body, 4), body[14]);
            body = &body[16..];
            values
        } else {
            (0, 0)
        };
        if body.len() < 136 || body[..8] != NDR {
            return None;
        }
        let name = &body[8..136];
        let end = name.iter().position(|&byte| byte == 0)?;
        if end == 0 {
            return None;
        }
        let name = &name[..end];
        let present = self.services.get(name).copied();
        if id == 403 {
            let valid = if disposition == 20 {
                self.replies.contains_key(&registration)
            } else {
                self.send_rights.contains_key(&registration)
            };
            if !valid {
                return Some(status(KERN_INVALID_ARGUMENT));
            }
            if present.is_some_and(|port| port != 0 && port != registration) {
                return Some(status(1103));
            }
            self.services.insert(name.to_vec(), registration);
            if disposition == 17 {
                self.deallocate_send(TASK_PORT, registration);
            }
            return Some(status(0));
        }
        if id == 404 {
            let Some(port) = present.filter(|port| *port != 0) else {
                return Some(status(1102));
            };
            self.issue_send(port);
            let mut body = Vec::new();
            append_port(&mut body, port, 17);
            return Some((true, body));
        }
        if present.is_some_and(|port| port != 0) {
            return Some(status(1103));
        }
        if present.is_none()
            && !self
                .owned_prefix
                .as_ref()
                .is_some_and(|prefix| name.starts_with(prefix))
        {
            return Some(status(1102));
        }
        let Some(port) = self.allocate_receive() else {
            return Some(status(KERN_RESOURCE_SHORTAGE));
        };
        self.services.insert(name.to_vec(), port);
        let mut body = Vec::new();
        append_port(&mut body, port, 16);
        body.extend(NDR);
        body.extend([0; 16]);
        Some((true, body))
    }

    fn post_notification(&mut self, destination: u32, token: u32) {
        let Some(port) = self.replies.get(&destination) else {
            return;
        };
        if port.messages.len() >= port.queue_limit {
            return;
        }
        let message: Vec<_> = [17u32 << 8, HEADER_SIZE as u32, 0, destination, 0, token]
            .into_iter()
            .flat_map(u32::to_le_bytes)
            .collect();
        self.enqueue(destination, message);
    }
}

fn append_port(reply: &mut Vec<u8>, port: u32, disposition: u8) {
    reply.extend(1u32.to_le_bytes());
    reply.extend(port.to_le_bytes());
    reply.extend([0, 0, 0, 0, 0, 0, disposition, 0]);
}

fn wide_word(low: u32, high: u32) -> u64 {
    u64::from(low) | (u64::from(high) << 32)
}

fn vm_map(id: u32, body: &[u8], memory: &mut Memory, vm: &mut Vm) -> Option<Result<u32, u32>> {
    let expected = match id {
        3812 => 60,
        3826 => 64,
        4811 => 76,
        _ => return None,
    };
    if body.len() != expected
        || word(body, 0) != 1
        || body[15] != 0
        || !matches!(body[14], 17 | 19)
        || body[16..24] != NDR
    {
        return None;
    }
    let u32_at = |index| word(body, index);
    let u64_at = |index| wide_word(u32_at(index), u32_at(index + 4));
    let args = if id == 4811 {
        [u64_at(24), u64_at(32), u64_at(40)]
    } else {
        [
            u64::from(u32_at(24)),
            u64::from(u32_at(28)),
            u64::from(u32_at(32)),
        ]
    };
    let flags = u32_at(if id == 4811 { 48 } else { 36 });
    let offset = match id {
        3812 => u64::from(u32_at(40)),
        3826 => u64_at(40),
        _ => u64_at(52),
    };
    let tail = expected - 16;
    if word(body, 4) != 0 || offset != 0 || u32_at(tail) > 1 || u32_at(tail + 12) > 2 {
        return Some(Err(KERN_INVALID_ARGUMENT));
    }
    Some(vm.mach_map(memory, args, [flags, u32_at(tail + 4), u32_at(tail + 8)]))
}
