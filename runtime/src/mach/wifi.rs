use super::{append_port, Mach, NDR, SEND_INVALID_DATA, SEND_TIMED_OUT};
use crate::macho::word;
use crate::vm::Vm;
use plist::{Dictionary, Value};
use pqcpu::mem::Memory;
use std::collections::HashMap;
use std::io::Cursor;

const SERVICE: &[u8] = b"com.apple.wifi.manager";
const INTERFACE: &str = "en0";
const OPEN: u32 = 69690;
const CLOSE: u32 = 69691;
const COPY_DEVICES: u32 = 69692;
const COPY_NETWORKS: u32 = 69693;
const SET_POWER: u32 = 69703;
const GET_POWER: u32 = 69704;
const DEVICE_GET_POWER: u32 = 69726;
const DEVICE_SET_POWER: u32 = 69727;
const DEVICE_COPY_CURRENT_NETWORK: u32 = 69728;
const DEVICE_SET_EVENT_MASK: u32 = 69736;

#[derive(Default)]
pub(super) struct Wifi {
    manager: Option<u32>,
    clients: HashMap<u32, u32>,
    powered: bool,
}

impl Wifi {
    pub(super) fn owns(&self, port: u32) -> bool {
        self.manager == Some(port) || self.clients.contains_key(&port)
    }

    pub(super) fn release(&mut self, port: u32) {
        self.clients.remove(&port);
    }

    pub(super) fn expects_complex(&self, port: u32, id: u32) -> bool {
        self.manager == Some(port) && id == OPEN
            || self.clients.contains_key(&port)
                && matches!(id, DEVICE_GET_POWER | DEVICE_COPY_CURRENT_NETWORK)
    }
}

impl Mach {
    pub(crate) fn install_wifi(&mut self) -> Option<()> {
        let name = self.allocate_name()?;
        self.wifi.manager = Some(name);
        self.services.insert(SERVICE.to_vec(), name);
        Some(())
    }

    pub(super) fn wifi_request(
        &mut self,
        port: u32,
        id: u32,
        data: &[u8],
        memory: &mut Memory,
        vm: &mut Vm,
    ) -> Result<(bool, Vec<u8>), u32> {
        if self.wifi.manager == Some(port) {
            if id != OPEN
                || data.len() != 32
                || word(data, 0) != 1
                || data[14..16] != [17, 0]
                || data[16..24] != NDR
            {
                return Err(SEND_INVALID_DATA);
            }
            let callback = word(data, 4);
            if !self.replies.contains_key(&callback) || !self.send_rights.contains_key(&callback) {
                return Err(SEND_INVALID_DATA);
            }
            let client = self.allocate_name().ok_or(SEND_TIMED_OUT)?;
            self.wifi.clients.insert(client, callback);
            let mut body = Vec::new();
            append_port(&mut body, self.issue_send(client), 17);
            return Ok((true, body));
        }

        match id {
            COPY_DEVICES if data.is_empty() => plist_reply(
                Value::Array(vec![Value::Dictionary(
                    [
                        (
                            "VIRT_IF_NAME".to_owned(),
                            Value::String(INTERFACE.to_owned()),
                        ),
                        ("VIRT_IF_ROLE".to_owned(), Value::Integer(0.into())),
                    ]
                    .into_iter()
                    .collect(),
                )]),
                memory,
                vm,
            ),
            COPY_NETWORKS if data.len() == 12 && data[..8] == NDR => {
                plist_reply(Value::Array(vec![]), memory, vm)
            }
            DEVICE_COPY_CURRENT_NETWORK if interface_request(data, memory, false) => {
                plist_reply(Value::Dictionary(Dictionary::new()), memory, vm)
            }
            GET_POWER if data.is_empty() => {
                Ok((false, scalar_reply(0, Some(u32::from(self.wifi.powered)))))
            }
            DEVICE_GET_POWER if interface_request(data, memory, false) => {
                Ok((false, scalar_reply(0, Some(u32::from(self.wifi.powered)))))
            }
            _ => Ok((false, scalar_reply((-303i32) as u32, None))),
        }
    }

    pub(super) fn wifi_oneway(
        &mut self,
        port: u32,
        id: u32,
        bits: u32,
        data: &[u8],
        memory: &Memory,
    ) -> Result<(), u32> {
        if !self.wifi.clients.contains_key(&port) {
            return Err(SEND_INVALID_DATA);
        }
        match (id, bits) {
            (CLOSE, 0x13) if data.is_empty() => {
                self.wifi.release(port);
                self.send_rights.remove(&port);
            }
            (69702 | 69719 | 69720, 0x13) if data.len() == 12 && data[..8] == NDR => (),
            (SET_POWER, 0x13) if data.len() == 12 && data[..8] == NDR => {
                self.wifi.set_power(word(data, 8))?
            }
            (DEVICE_SET_POWER, 0x80000013) if interface_request(data, memory, true) => {
                self.wifi.set_power(word(data, 28))?
            }
            (DEVICE_SET_EVENT_MASK, 0x80000013) if interface_request(data, memory, true) => (),
            _ => return Err(SEND_INVALID_DATA),
        }
        Ok(())
    }
}

impl Wifi {
    fn set_power(&mut self, enabled: u32) -> Result<(), u32> {
        if enabled > 1 {
            return Err(SEND_INVALID_DATA);
        }
        self.powered = enabled != 0;
        Ok(())
    }
}

fn interface_request(request: &[u8], memory: &Memory, scalar: bool) -> bool {
    if request.len() != if scalar { 32 } else { 28 }
        || word(request, 0) != 1
        || request[16..24] != NDR
        || request[12] > 1
        || request[13] != 1
        || request[15] != 1
    {
        return false;
    }
    let length = word(request, 8);
    let mut bytes = [0; 256];
    if !(1..=256).contains(&length)
        || word(request, 24) != length
        || !memory.read_raw(word(request, 4), &mut bytes[..length as usize])
    {
        return false;
    }
    Value::from_reader(Cursor::new(&bytes[..length as usize]))
        .is_ok_and(|value| value.as_string() == Some(INTERFACE))
}

fn plist_reply(value: Value, memory: &mut Memory, vm: &mut Vm) -> Result<(bool, Vec<u8>), u32> {
    let mut bytes = Vec::new();
    value
        .to_writer_binary(&mut bytes)
        .map_err(|_| SEND_INVALID_DATA)?;
    let length = bytes.len() as u32;
    let address = vm.allocate(memory, length, 3).map_err(|_| SEND_TIMED_OUT)?;
    if !memory.write_raw(address, &bytes) {
        let _ = vm.deallocate(memory, address, length);
        return Err(SEND_INVALID_DATA);
    }
    let mut data: Vec<_> = [1u32, address, length]
        .into_iter()
        .flat_map(u32::to_le_bytes)
        .collect();
    data.extend([1, 1, 0, 1]);
    data.extend(NDR);
    data.extend(length.to_le_bytes());
    Ok((true, data))
}

fn scalar_reply(status: u32, value: Option<u32>) -> Vec<u8> {
    let mut reply = NDR.to_vec();
    reply.extend(status.to_le_bytes());
    if let Some(value) = value {
        reply.extend(value.to_le_bytes());
    }
    reply
}
