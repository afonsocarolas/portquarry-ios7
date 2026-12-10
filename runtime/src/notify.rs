use crate::mach::NDR;
use crate::macho::word;
use pqcpu::mem::Memory;
use std::collections::BTreeMap;

pub(crate) const SERVICE: &[u8] = b"com.apple.system.notification_center";
const BASE: u32 = 78_945_668;
const INVALID_NAME: u32 = 1;
const INVALID_TOKEN: u32 = 2;
const INVALID_PORT: u32 = 3;

struct Subscription {
    name: Vec<u8>,
    port: u32,
    token: u32,
    changed: bool,
}

pub(crate) struct Notify {
    next: u32,
    subscriptions: BTreeMap<u32, Subscription>,
    states: BTreeMap<Vec<u8>, u64>,
}

pub(crate) struct Reply {
    pub(crate) body: Vec<u8>,
    pub(crate) posts: Vec<(u32, u32)>,
}

impl Notify {
    pub(crate) fn new() -> Self {
        Self {
            next: 1,
            subscriptions: BTreeMap::new(),
            states: BTreeMap::new(),
        }
    }

    pub(crate) fn remove_port(&mut self, port: u32) {
        self.subscriptions.retain(|_, item| item.port != port);
    }

    /// Sets the value `notify_get_state` returns for `name`, as the daemon that owns it would.
    pub(crate) fn set_state(&mut self, name: &[u8], value: u64) {
        self.states.insert(name.to_vec(), value);
    }

    pub(crate) fn publish(&mut self, name: &[u8]) -> Vec<(u32, u32)> {
        let mut posts = Vec::new();
        for item in self.subscriptions.values_mut().filter(|item| item.name == name) {
            item.changed = true;
            if item.port != 0 {
                posts.push((item.port, item.token));
            }
        }
        posts
    }

    pub(crate) fn request(
        &mut self,
        id: u32,
        body: &[u8],
        memory: &Memory,
        has_port: impl Fn(u32) -> bool,
    ) -> Option<Reply> {
        let mut reply = Reply {
            body: NDR.to_vec(),
            posts: Vec::new(),
        };
        let operation = id.wrapping_sub(BASE);
        match operation {
            0 | 1 | 2 | 5 => self.named_request(operation, body, memory, has_port, &mut reply)?,
            11..=14 => {
                if body.len() != if operation == 14 { 20 } else { 12 } || body[..8] != NDR {
                    return None;
                }
                let client = word(body, 8);
                let item = self.subscriptions.get_mut(&client);
                let status = if item.is_some() { 0 } else { INVALID_TOKEN };
                reply.body.extend(0u32.to_le_bytes());
                match operation {
                    11 => {
                        self.subscriptions.remove(&client);
                    }
                    12 => {
                        let changed =
                            item.is_some_and(|item| std::mem::replace(&mut item.changed, false));
                        reply.body.extend(u32::from(changed).to_le_bytes());
                    }
                    13 => {
                        let value = item
                            .and_then(|item| self.states.get(&item.name))
                            .copied()
                            .unwrap_or_default();
                        reply.body.extend(value.to_le_bytes());
                    }
                    14 => {
                        if let Some(item) = item {
                            self.states.insert(
                                item.name.clone(),
                                u64::from_le_bytes(body[12..20].try_into().unwrap()),
                            );
                        }
                    }
                    _ => unreachable!(),
                }
                reply.body.extend(status.to_le_bytes());
            }
            _ => reply.body.extend((-303i32).to_le_bytes()), // MIG_BAD_ID.
        }
        Some(reply)
    }

    fn named_request(
        &mut self,
        operation: u32,
        body: &[u8],
        memory: &Memory,
        has_port: impl Fn(u32) -> bool,
        reply: &mut Reply,
    ) -> Option<()> {
        let with_port = operation == 5;
        let ndr = if with_port { 28 } else { 16 };
        if body.len() != if with_port { 44 } else { 28 } || body[ndr..ndr + 8] != NDR {
            return None;
        }
        if word(body, 0) != 1 + u32::from(with_port) || body[15] != 1 {
            return None;
        }
        let length = word(body, 8);
        let mut name = Vec::new();
        if (1..=512).contains(&length) && length == word(body, ndr + 8) {
            name.resize(length as usize, 0);
            if !memory.read_raw(word(body, 4), &mut name) {
                return None;
            }
            if let Some(end) = name.iter().position(|&byte| byte == 0) {
                name.truncate(end);
            }
        }
        let (port, token) = if with_port {
            (word(body, 16), word(body, ndr + 12))
        } else {
            (0, 0)
        };
        let status = if name.is_empty() {
            INVALID_NAME
        } else if with_port && !has_port(port) {
            INVALID_PORT
        } else {
            0
        };
        reply.body.extend(0u32.to_le_bytes());
        if operation == 0 {
            if status == 0 {
                reply.posts = self.publish(&name);
            }
        } else {
            let client = if status == 0 {
                let id = self.next;
                self.next = id.checked_add(1)?;
                self.subscriptions.insert(
                    id,
                    Subscription {
                        name,
                        port,
                        token,
                        changed: true,
                    },
                );
                id
            } else {
                0
            };
            if operation == 2 {
                reply.body.extend((-1i32).to_le_bytes());
                reply.body.extend((-1i32).to_le_bytes());
            }
            reply.body.extend(client.to_le_bytes());
        }
        reply.body.extend(status.to_le_bytes());
        Some(())
    }
}
