use super::{
    allocate_plist, append_ool, append_port, configd, ool_plist, Mach, HEADER_SIZE, NDR,
    SEND_INVALID_DATA, SEND_TIMED_OUT,
};
use crate::macho::word;
use crate::vm::Vm;
use crate::wifi_state::WifiState;
use plist::{Dictionary, Value};
use pqcpu::mem::Memory;
use std::collections::HashMap;
use std::io::Cursor;
use std::rc::Rc;
use std::time::{Duration, Instant};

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
const DEVICE_SCAN_ASYNC: u32 = 69730;
const DEVICE_SET_EVENT_MASK: u32 = 69736;
const SCAN_RESULTS: u32 = 96961;

#[derive(Default)]
pub(super) struct Wifi {
    manager: Option<u32>,
    clients: HashMap<u32, u32>,
    state: Rc<WifiState>,
    authorize_network: bool,
    scans: HashMap<u32, Instant>,
}

impl Wifi {
    pub(super) fn owns(&self, port: u32) -> bool {
        self.manager == Some(port) || self.clients.contains_key(&port)
    }

    pub(super) fn release(&mut self, port: u32) {
        if let Some(callback) = self.clients.remove(&port) {
            self.scans.remove(&callback);
        }
    }

    pub(super) fn expects_complex(&self, port: u32, id: u32) -> bool {
        self.manager == Some(port) && id == OPEN
            || self.clients.contains_key(&port)
                && matches!(
                    id,
                    DEVICE_GET_POWER | DEVICE_COPY_CURRENT_NETWORK | DEVICE_SCAN_ASYNC
                )
    }
}

impl Mach {
    pub(crate) fn install_wifi(
        &mut self,
        state: Rc<WifiState>,
        authorize_network: bool,
    ) -> Option<()> {
        let name = self.allocate_name()?;
        self.wifi.manager = Some(name);
        self.wifi.state = state;
        self.wifi.authorize_network = authorize_network;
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
            DEVICE_SCAN_ASYNC if scan_request(data, memory) => {
                if self.wifi.powered() {
                    let callback = self.wifi.clients[&port];
                    self.wifi
                        .scans
                        .entry(callback)
                        .or_insert_with(|| Instant::now() + Duration::from_millis(500));
                }
                Ok((false, scalar_reply(0, Some(0))))
            }
            GET_POWER if data.is_empty() => {
                Ok((false, scalar_reply(0, Some(u32::from(self.wifi.powered())))))
            }
            DEVICE_GET_POWER if interface_request(data, memory, false) => {
                Ok((false, scalar_reply(0, Some(u32::from(self.wifi.powered())))))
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

    pub(crate) fn wifi_deadline(&self) -> Option<Instant> {
        self.wifi.scans.values().copied().min()
    }

    pub(crate) fn refresh_wifi(&mut self, memory: &mut Memory, vm: &mut Vm) {
        if self.wifi.scans.is_empty() {
            return;
        }
        if !self.wifi.powered() {
            self.wifi.scans.clear();
            return;
        }
        let now = Instant::now();
        let ready: Vec<_> = self
            .wifi
            .scans
            .iter()
            .filter_map(|(&port, &deadline)| (deadline <= now).then_some(port))
            .collect();
        for port in ready {
            let Some(mailbox) = self.replies.get(&port) else {
                self.wifi.scans.remove(&port);
                continue;
            };
            if mailbox.messages.len() >= mailbox.queue_limit {
                self.wifi
                    .scans
                    .insert(port, now + Duration::from_millis(10));
                continue;
            }
            self.wifi.scans.remove(&port);
            if let Ok(message) = scan_results(port, self.wifi.authorize_network, memory, vm) {
                self.enqueue(port, message);
            }
        }
    }
}

impl Wifi {
    fn powered(&self) -> bool {
        self.state.powered(self.authorize_network)
    }

    fn set_power(&mut self, enabled: u32) -> Result<(), u32> {
        if enabled > 1 {
            return Err(SEND_INVALID_DATA);
        }
        self.state
            .set_power(enabled != 0)
            .map_err(|_| SEND_INVALID_DATA)
    }
}

fn scan_request(data: &[u8], memory: &Memory) -> bool {
    let Ok([device, options]) = configd::ool_data::<2>(data, memory) else {
        return false;
    };
    if !(1..=4096).contains(&device.len()) || !(1..=4096).contains(&options.len()) {
        return false;
    }
    Value::from_reader(Cursor::new(device)).is_ok_and(|value| value.as_string() == Some(INTERFACE))
        && Value::from_reader(Cursor::new(options))
            .is_ok_and(|value| value.as_dictionary().is_some())
}

fn scan_results(port: u32, online: bool, memory: &mut Memory, vm: &mut Vm) -> Result<Vec<u8>, u32> {
    let network = [
        ("SSID_STR", Value::String("PortQuarry Host".to_owned())),
        ("SSID", Value::Data(b"PortQuarry Host".to_vec())),
        ("BSSID", Value::String("02:50:51:00:00:01".to_owned())),
        ("RSSI", Value::Integer((-40i64).into())),
        ("CHANNEL", Value::Integer(1.into())),
        ("CAPABILITIES", Value::Integer(1.into())),
    ]
    .into_iter()
    .map(|(key, value)| (key.to_owned(), value))
    .collect();
    let networks = if online {
        vec![Value::Dictionary(network)]
    } else {
        vec![]
    };
    let interface = allocate_plist(Value::String(INTERFACE.to_owned()), memory, vm)?;
    let networks = match allocate_plist(Value::Array(networks), memory, vm) {
        Ok(region) => region,
        Err(error) => {
            let _ = vm.deallocate(memory, interface.0, interface.1);
            return Err(error);
        }
    };
    let mut message = vec![0; HEADER_SIZE];
    message.extend(2u32.to_le_bytes());
    append_ool(&mut message, interface.0, interface.1);
    append_ool(&mut message, networks.0, networks.1);
    message.extend(NDR);
    message.extend(interface.1.to_le_bytes());
    message.extend(networks.1.to_le_bytes());
    message.extend(0u32.to_le_bytes());
    let length = message.len() as u32;
    message[..4].copy_from_slice(&0x80001100u32.to_le_bytes());
    message[4..8].copy_from_slice(&length.to_le_bytes());
    message[12..16].copy_from_slice(&port.to_le_bytes());
    message[20..24].copy_from_slice(&SCAN_RESULTS.to_le_bytes());
    Ok(message)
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
    Ok((true, ool_plist(value, memory, vm)?))
}

fn scalar_reply(status: u32, value: Option<u32>) -> Vec<u8> {
    let mut reply = NDR.to_vec();
    reply.extend(status.to_le_bytes());
    if let Some(value) = value {
        reply.extend(value.to_le_bytes());
    }
    reply
}
