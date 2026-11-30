use super::{Mach, HEADER_SIZE, SEND_INVALID_DATA};
use crate::macho::word;

pub(super) const CONNECT: u32 = 0x77303074;
pub(super) const MESSAGE: u32 = 0x10000000;
pub(super) const REPLY: u32 = 0x20000000;
pub(super) const MAGIC: u32 = 0x58504321;
pub(super) const VERSION: u32 = 3;
pub(super) const DICTIONARY: u32 = 0xf000;

impl Mach {
    pub(super) fn open_xpc_channel(&mut self, data: &[u8]) -> Result<(u32, u32), u32> {
        if data.len() != 28
            || word(data, 0) != 2
            || data[14..16] != [16, 0]
            || data[26..28] != [20, 0]
        {
            return Err(SEND_INVALID_DATA);
        }
        let (server, receiver) = (word(data, 4), word(data, 16));
        if server == receiver
            || !self.send_rights.contains_key(&server)
            || !self.replies.contains_key(&server)
            || !self.replies.contains_key(&receiver)
            || [server, receiver].iter().any(|&port| {
                self.installation
                    .as_ref()
                    .is_some_and(|service| service.owns(port))
                    || self
                        .privacy
                        .as_ref()
                        .is_some_and(|service| service.owns(port))
            })
        {
            return Err(SEND_INVALID_DATA);
        }
        self.move_member(server, 0);
        let port = self.replies.get_mut(&receiver).unwrap();
        port.made_sends = port.made_sends.saturating_add(1);
        Ok((server, receiver))
    }
}

pub(super) fn packet(
    receiver: u32,
    id: u32,
    disposition: u32,
    complex: bool,
    body: &[u8],
) -> Vec<u8> {
    let bits = disposition << 8 | if complex { 0x80000000 } else { 0 };
    let mut packet: Vec<_> = [bits, (HEADER_SIZE + body.len()) as u32, 0, receiver, 0, id]
        .into_iter()
        .flat_map(u32::to_le_bytes)
        .collect();
    packet.extend(body);
    packet
}
