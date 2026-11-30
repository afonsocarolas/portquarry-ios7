use super::{append_port, ool_body, ool_plist, Mach, NDR, SEND_INVALID_DATA, SEND_TIMED_OUT};
use crate::macho::word;
use crate::vm::Vm;
use plist::Value;
use pqcpu::mem::Memory;
use std::collections::BTreeSet;

const SERVICE: &[u8] = b"com.apple.SystemConfiguration.configd";
const OPEN: u32 = 20000;
const CLOSE: u32 = 20001;
const GET: u32 = 20010;
const GET_MULTIPLE: u32 = 20018;
const NOTIFY_CHANGES: u32 = 20020;
const NOTIFY_VIA_PORT: u32 = 20021;
const NOTIFY_CANCEL: u32 = 20024;
const NOTIFY_SET: u32 = 20025;

#[derive(Default)]
pub(super) struct Configd {
    server: Option<u32>,
    sessions: BTreeSet<u32>,
}

impl Configd {
    pub(super) fn owns(&self, port: u32) -> bool {
        self.server == Some(port) || self.sessions.contains(&port)
    }

    pub(super) fn release(&mut self, port: u32) {
        self.sessions.remove(&port);
    }

    pub(super) fn expects_complex(&self, port: u32, id: u32) -> bool {
        self.server == Some(port) && id == OPEN
            || self.sessions.contains(&port)
                && matches!(id, GET | GET_MULTIPLE | NOTIFY_VIA_PORT | NOTIFY_SET)
    }
}

impl Mach {
    pub(crate) fn install_offline_configd(&mut self) -> Option<()> {
        let server = self.allocate_name()?;
        self.configd.server = Some(server);
        self.services.insert(SERVICE.to_vec(), server);
        Some(())
    }

    // This store describes a device without a network route. It accepts subscriptions, but
    // the store never changes, so there are no notifications to deliver.
    pub(super) fn configd_request(
        &mut self,
        port: u32,
        id: u32,
        body: &[u8],
        memory: &mut Memory,
        vm: &mut Vm,
    ) -> Result<(bool, Vec<u8>), u32> {
        if self.configd.server == Some(port) {
            if id != OPEN {
                return Ok(bad_id());
            }
            let name = ool_data::<2>(body, memory)?;
            if name[0].is_empty() || name[0].len() > 512 {
                return Err(SEND_INVALID_DATA);
            }
            let session = self.allocate_name().ok_or(SEND_TIMED_OUT)?;
            self.configd.sessions.insert(session);
            let mut reply = Vec::new();
            append_port(&mut reply, self.issue_send(session), 17);
            reply.extend(NDR);
            reply.extend(0u32.to_le_bytes());
            return Ok((true, reply));
        }

        match id {
            CLOSE | NOTIFY_CANCEL if body.is_empty() => {
                if id == CLOSE {
                    self.configd.release(port);
                }
                Ok(success())
            }
            NOTIFY_VIA_PORT
                if body.len() == 28
                    && word(body, 0) == 1
                    && body[15] == 0
                    && matches!(body[14], 17 | 19 | 20)
                    && body[16..24] == NDR
                    && self.replies.contains_key(&word(body, 4)) =>
            {
                Ok(success())
            }
            NOTIFY_SET | GET_MULTIPLE => {
                let groups = ool_data::<2>(body, memory)?;
                for group in groups.iter().filter(|group| !group.is_empty()) {
                    let list = Value::from_reader(std::io::Cursor::new(group))
                        .map_err(|_| SEND_INVALID_DATA)?;
                    if !list
                        .as_array()
                        .is_some_and(|keys| keys.iter().all(|entry| entry.as_string().is_some()))
                    {
                        return Err(SEND_INVALID_DATA);
                    }
                }
                if id == NOTIFY_SET {
                    Ok(success())
                } else {
                    store_reply(Value::Dictionary(Default::default()), memory, vm)
                }
            }
            NOTIFY_CHANGES if body.is_empty() => store_reply(Value::Array(vec![]), memory, vm),
            GET => {
                ool_data::<1>(body, memory)?;
                let mut reply = ool_body(0, 0);
                reply.extend(0u32.to_le_bytes()); // Instance number.
                reply.extend(1004u32.to_le_bytes()); // kSCStatusNoKey.
                Ok((true, reply))
            }
            _ => Ok(bad_id()),
        }
    }
}

pub(super) fn ool_data<const COUNT: usize>(
    body: &[u8],
    memory: &Memory,
) -> Result<[Vec<u8>; COUNT], u32> {
    let ndr_offset = 4 + 12 * COUNT;
    if body.len() != ndr_offset + 8 + 4 * COUNT
        || word(body, 0) != COUNT as u32
        || body[ndr_offset..ndr_offset + 8] != NDR
    {
        return Err(SEND_INVALID_DATA);
    }
    let mut values = std::array::from_fn(|_| Vec::new());
    for (index, value) in values.iter_mut().enumerate() {
        let descriptor = 4 + 12 * index;
        let size = word(body, descriptor + 4);
        if size > 64 * 1024
            || size != word(body, ndr_offset + 8 + 4 * index)
            || body[descriptor + 8] > 1
            || body[descriptor + 9] != 1
            || body[descriptor + 11] != 1
        {
            return Err(SEND_INVALID_DATA);
        }
        value.resize(size as usize, 0);
        if size != 0 && !memory.read_raw(word(body, descriptor), value) {
            return Err(SEND_INVALID_DATA);
        }
    }
    Ok(values)
}

fn store_reply(value: Value, memory: &mut Memory, vm: &mut Vm) -> Result<(bool, Vec<u8>), u32> {
    let mut reply = ool_plist(value, memory, vm)?;
    reply.extend(0u32.to_le_bytes());
    Ok((true, reply))
}

fn success() -> (bool, Vec<u8>) {
    let mut reply = NDR.to_vec();
    reply.extend([0; 8]); // MIG result and store status.
    (false, reply)
}

fn bad_id() -> (bool, Vec<u8>) {
    let mut reply = NDR.to_vec();
    reply.extend((-303i32).to_le_bytes());
    (false, reply)
}
