use super::{xpc, Mach, HEADER_SIZE, SEND_INVALID_DATA, SEND_INVALID_DEST, SEND_TIMED_OUT};
use crate::macho::word;
use sha2::{Digest, Sha256};
use std::collections::HashMap;

const SERVICE: &[u8] = b"com.apple.tccd";
const XPC_NULL: u32 = 0x1000;
const XPC_BOOL: u32 = 0x2000;
const XPC_STRING: u32 = 0x9000;

#[derive(Clone, Copy, PartialEq, Eq)]
enum Resource {
    AddressBook,
    Photos,
}

const FIRMWARE_PROGRAMS: &[(&[u8], &str, Resource)] = &[
    (
        b"/System/Library/CoreServices/SpringBoard.app/SpringBoard",
        "2d4681440248d5f916e0c95ce8c517921f22c54b75c2d6c0ea9d9a1d0c1f4a8e",
        Resource::AddressBook,
    ),
    (
        b"/System/Library/Frameworks/AddressBook.framework/Support/ABDatabaseDoctor",
        "490b719fa3367994da9a6641d5dda2413acd2a375edab49ccec817900272ecad",
        Resource::AddressBook,
    ),
    (
        b"/Applications/Contacts~iphone.app/Contacts~iphone",
        "503d72a0e6baf54d423a823aa763f3a5709c47f96e272144bb0e5a3a15c2924b",
        Resource::AddressBook,
    ),
    (
        b"/Applications/MobilePhone.app/MobilePhone",
        "93ecdb13e0898743557b8062adb9166dec0a05801450a24f718d36dd4cebe11c",
        Resource::AddressBook,
    ),
    (
        b"/Applications/MobileSMS.app/MobileSMS",
        "6b9c1eca29fb238430b5ce93fcfd0df4cafc84e8b29bdcc11210fa4f779ac575",
        Resource::AddressBook,
    ),
    (
        b"/Applications/MobileMail.app/MobileMail",
        "628494a893856640aa1c1726e08995df25466e5ae9f048f5a62852dbd4f530d5",
        Resource::AddressBook,
    ),
    (
        b"/Applications/MobileSlideShow.app/MobileSlideShow",
        "0f8ee34d952491514437b7463a9d3410f065ece26ad954a831fb7dc5fc53db2f",
        Resource::Photos,
    ),
    (
        b"/System/Library/Frameworks/AssetsLibrary.framework/Support/assetsd",
        "fe35def5396b0d4883300f0e8a75bc45af266b5848b9e627a8f6f733380ccf7d",
        Resource::Photos,
    ),
    (
        b"/Applications/Camera.app/Camera",
        "8c006a0c5fa70f72c1a50776a322115ed763c1fb7b0f0af38ef14cc767f45e8d",
        Resource::Photos,
    ),
    (
        b"/Applications/Preferences.app/Preferences",
        "099154cdbc65d7b7f590400fe451ae5652bb5fd036329351e87d9d0370156e06",
        Resource::Photos,
    ),
];

pub(super) struct Privacy {
    manager: u32,
    channels: HashMap<u32, u32>,
    resource: Option<Resource>,
}

impl Privacy {
    pub(super) fn owns(&self, port: u32) -> bool {
        self.manager == port || self.channels.contains_key(&port)
    }

    pub(super) fn remove_port(&mut self, name: u32) {
        self.channels
            .retain(|server, receiver| *server != name && *receiver != name);
    }
}

impl Mach {
    pub(crate) fn install_privacy(&mut self, executable: &[u8], image: &[u8]) -> Option<()> {
        // Authorize only the matching files in the original 10A403 firmware, for data in this guest.
        let resource = FIRMWARE_PROGRAMS
            .iter()
            .find(|(path, _, _)| *path == executable)
            .filter(|(_, digest, _)| format!("{:x}", Sha256::digest(image)) == *digest)
            .map(|(_, _, resource)| *resource);
        let manager = self.allocate_name()?;
        self.services.insert(SERVICE.to_vec(), manager);
        self.privacy = Some(Privacy {
            manager,
            channels: HashMap::new(),
            resource,
        });
        Some(())
    }

    pub(super) fn privacy_message(&mut self, destination: u32, request: &[u8]) -> Result<(), u32> {
        if !self.send_rights.contains_key(&destination) {
            return Err(SEND_INVALID_DEST);
        }
        let (bits, local, id) = (word(request, 0), word(request, 12), word(request, 20));
        let data = &request[HEADER_SIZE..];
        let privacy = self.privacy.as_ref().ok_or(SEND_INVALID_DEST)?;
        if destination == privacy.manager {
            if (bits, local, id) != (0x80000013, 0, xpc::CONNECT) {
                return Err(SEND_INVALID_DATA);
            }
            let (server, receiver) = self.open_xpc_channel(data)?;
            self.privacy
                .as_mut()
                .unwrap()
                .channels
                .insert(server, receiver);
            return Ok(());
        }
        if (bits, id) != (0x1513, xpc::MESSAGE) {
            return Err(SEND_INVALID_DATA);
        }
        let port = self.replies.get(&local).ok_or(SEND_INVALID_DATA)?;
        if port.messages.len() >= port.queue_limit {
            return Err(SEND_TIMED_OUT);
        }
        let requested = preflight(data)?;
        let allowed = requested.is_some() && requested == privacy.resource;
        let mut reply: Vec<_> = [xpc::MAGIC, xpc::VERSION, xpc::DICTIONARY, 20, 1]
            .into_iter()
            .flat_map(u32::to_le_bytes)
            .collect();
        reply.extend(b"result\0\0");
        reply.extend(XPC_BOOL.to_le_bytes());
        reply.extend(u32::from(allowed).to_le_bytes());
        self.enqueue_guest(local, xpc::packet(local, xpc::REPLY, 18, false, &reply));
        Ok(())
    }
}

fn preflight(data: &[u8]) -> Result<Option<Resource>, u32> {
    if !(20..=512).contains(&data.len())
        || word(data, 0) != xpc::MAGIC
        || word(data, 4) != xpc::VERSION
        || word(data, 8) != xpc::DICTIONARY
        || word(data, 12) as usize != data.len() - 16
        || word(data, 16) > 4
    {
        return Err(SEND_INVALID_DATA);
    }
    let mut remaining = &data[20..];
    let mut seen = 0;
    let mut matched = 0;
    let mut resource = None;
    for _ in 0..word(data, 16) {
        let end = remaining
            .iter()
            .position(|&byte| byte == 0)
            .ok_or(SEND_INVALID_DATA)?;
        let key = &remaining[..end];
        remaining = remaining
            .get((end + 1).next_multiple_of(4)..)
            .ok_or(SEND_INVALID_DATA)?;
        if remaining.len() < 4 {
            return Err(SEND_INVALID_DATA);
        }
        let kind = word(remaining, 0);
        remaining = &remaining[4..];
        let mut contents = &[][..];
        let mut flag = false;
        if kind != XPC_NULL {
            if remaining.len() < 4 {
                return Err(SEND_INVALID_DATA);
            }
            let count = word(remaining, 0) as usize;
            remaining = &remaining[4..];
            match kind {
                XPC_BOOL if count <= 1 => flag = count == 1,
                XPC_STRING if (1..=512).contains(&count) => {
                    contents = remaining
                        .get(..count)
                        .and_then(|bytes| bytes.strip_suffix(&[0]))
                        .ok_or(SEND_INVALID_DATA)?;
                    if contents.contains(&0) {
                        return Err(SEND_INVALID_DATA);
                    }
                    remaining = remaining
                        .get(count.next_multiple_of(4)..)
                        .ok_or(SEND_INVALID_DATA)?;
                }
                _ => return Err(SEND_INVALID_DATA),
            }
        }
        let (field, valid) = match key {
            b"function" => (1, kind == XPC_STRING && contents == b"TCCAccessRequest"),
            b"preflight" => (2, kind == XPC_BOOL && flag),
            b"service" => {
                resource = match contents {
                    b"kTCCServiceAddressBook" => Some(Resource::AddressBook),
                    b"kTCCServicePhotos" => Some(Resource::Photos),
                    _ => None,
                };
                (4, kind == XPC_STRING)
            }
            b"target_token" => (8, kind == XPC_NULL),
            _ => return Err(SEND_INVALID_DATA),
        };
        if seen & field != 0 {
            return Err(SEND_INVALID_DATA);
        }
        seen |= field;
        if valid {
            matched |= field;
        }
    }
    if !remaining.is_empty() {
        return Err(SEND_INVALID_DATA);
    }
    Ok(if matched == 15 { resource } else { None })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn allows_only_the_expected_guest_preflight() {
        let mut bytes: Vec<_> = [xpc::MAGIC, xpc::VERSION, xpc::DICTIONARY, 0, 4]
            .into_iter()
            .flat_map(u32::to_le_bytes)
            .collect();
        for (key, text) in [
            ("function", "TCCAccessRequest"),
            ("service", "kTCCServiceAddressBook"),
        ] {
            bytes.extend(key.as_bytes());
            bytes.resize((bytes.len() + 1).next_multiple_of(4), 0);
            bytes.extend(XPC_STRING.to_le_bytes());
            bytes.extend((text.len() as u32 + 1).to_le_bytes());
            bytes.extend(text.as_bytes());
            bytes.resize((bytes.len() + 1).next_multiple_of(4), 0);
        }
        bytes.extend(b"target_token\0\0\0\0");
        bytes.extend(XPC_NULL.to_le_bytes());
        bytes.extend(b"preflight\0\0\0");
        bytes.extend(XPC_BOOL.to_le_bytes());
        bytes.extend(1u32.to_le_bytes());
        let length = bytes.len() as u32 - 16;
        bytes[12..16].copy_from_slice(&length.to_le_bytes());
        assert!(matches!(preflight(&bytes), Ok(Some(Resource::AddressBook))));
        let last_word = bytes.len() - 4;
        bytes[last_word..].copy_from_slice(&0u32.to_le_bytes());
        assert!(matches!(preflight(&bytes), Ok(None)));
        assert_eq!(
            preflight(&bytes[..last_word]).err(),
            Some(SEND_INVALID_DATA)
        );
    }
}
