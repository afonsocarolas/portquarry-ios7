use super::{Mach, HEADER_SIZE, NDR};
use crate::battery::{BatteryState, HostBattery};
use crate::vm::Vm;
use pqcpu::mem::Memory;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const SERVICE: &[u8] = b"com.apple.UIKit.statusbarserver";

#[derive(Default)]
pub(super) struct StatusBar {
    port: Option<u32>,
    deadline: Option<Instant>,
}

impl Mach {
    pub(crate) fn enable_status_bar(&mut self) {
        self.status_bar = Some(StatusBar::default());
    }

    /// Shows the host's battery: the status bar this runtime serves changes at once, and
    /// SpringBoard, which reads the battery through IOKit, is told it changed.
    pub(crate) fn set_battery(&mut self, battery: HostBattery, memory: &mut Memory, vm: &mut Vm) {
        if self.battery == battery {
            return;
        }
        self.battery = battery;
        self.notify_battery_changed();
        if let Some(bar) = self.status_bar.as_mut().filter(|bar| bar.port.is_some()) {
            bar.deadline = Some(Instant::now());
            self.refresh_status_bar(memory, vm);
        }
    }

    pub(crate) fn status_bar_deadline(&self) -> Option<Instant> {
        self.status_bar.as_ref()?.deadline
    }

    pub(crate) fn refresh_status_bar(&mut self, memory: &mut Memory, vm: &mut Vm) {
        let now = Instant::now();
        let Some(bar) = self
            .status_bar
            .as_ref()
            .filter(|bar| bar.deadline.is_some_and(|deadline| deadline <= now))
        else {
            return;
        };
        if let Some(port) = bar
            .port
            .filter(|port| Some(port) == self.services.get(SERVICE))
        {
            if self
                .replies
                .get(&port)
                .is_some_and(|queue| queue.messages.len() < queue.queue_limit)
                && self.publish_status_bar(port, memory, vm)
            {
                return;
            }
        } else {
            self.status_bar = Some(StatusBar::default());
            return;
        }
        self.status_bar.as_mut().unwrap().deadline = Some(now + Duration::from_millis(250));
    }

    pub(super) fn seed_status_bar(&mut self, port: u32, memory: &mut Memory, vm: &mut Vm) {
        if self
            .status_bar
            .as_ref()
            .is_some_and(|bar| bar.port != Some(port))
            && self.services.get(SERVICE) == Some(&port)
            && self.replies[&port].messages.len() + 1 < self.replies[&port].queue_limit
        {
            self.publish_status_bar(port, memory, vm);
        }
    }

    fn publish_status_bar(&mut self, port: u32, memory: &mut Memory, vm: &mut Vm) -> bool {
        let wall = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default();
        let record = record(self.wide_context, wall.as_secs() as libc::time_t, self.battery);
        let length = record.len() as u32;
        let Ok(address) = vm.allocate(memory, length, 3) else {
            return false;
        };
        if !memory.write_raw(address, &record) {
            let _ = vm.deallocate(memory, address, length);
            return false;
        }
        let size = HEADER_SIZE as u32 + 32;
        let mut message: Vec<_> = [0x80001100u32, size, 0, port, 0, 33001, 1, address, length]
            .into_iter()
            .flat_map(u32::to_le_bytes)
            .collect();
        message.extend([1, 1, 0, 1]); // UIKit takes ownership of this out-of-line allocation.
        message.extend(NDR);
        message.extend(length.to_le_bytes());
        message.extend([0; 4]);
        self.enqueue_guest(port, message);
        *self.status_bar.as_mut().unwrap() = StatusBar {
            port: Some(port),
            deadline: Instant::now().checked_add(
                Duration::from_secs(60) - Duration::new(wall.as_secs() % 60, wall.subsec_nanos()),
            ),
        };
        true
    }
}

/// UIStatusBarComposedData's item for the battery percentage, next to the battery item (6).
const BATTERY_PERCENT_ITEM: usize = 7;

fn record(wide: bool, seconds: libc::time_t, battery: HostBattery) -> Vec<u8> {
    let (size, clock_offset, battery_offset) = if wide {
        (1964, 0x18, 0x600)
    } else {
        (2064, 0x17, 0x664)
    };
    let mut data = vec![0; size];
    let mut local = std::mem::MaybeUninit::<libc::tm>::uninit();
    if !unsafe { libc::localtime_r(&seconds, local.as_mut_ptr()) }.is_null() {
        let local = unsafe { local.assume_init() };
        let hour = (local.tm_hour + 11) % 12 + 1;
        let clock = format!("{hour}:{:02}", local.tm_min);
        data[0] = 1;
        data[clock_offset..clock_offset + clock.len()].copy_from_slice(clock.as_bytes());
    }
    data[6] = 1;
    data[BATTERY_PERCENT_ITEM] = 1;
    // The capacity, the state (unplugged, charging or charged) and the percentage shown beside it.
    let state = match battery.state {
        BatteryState::Unplugged => 0u32,
        BatteryState::Charging => 1,
        BatteryState::Full => 2,
    };
    data[battery_offset..battery_offset + 4].copy_from_slice(&u32::from(battery.level).to_le_bytes());
    data[battery_offset + 4..battery_offset + 8].copy_from_slice(&state.to_le_bytes());
    let percent = format!("{}%", battery.level);
    data[battery_offset + 8..battery_offset + 8 + percent.len()].copy_from_slice(percent.as_bytes());
    data
}
