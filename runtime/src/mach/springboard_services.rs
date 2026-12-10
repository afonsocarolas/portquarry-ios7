//! The part of SpringBoard's `com.apple.springboard.services` an app uses to ask for the device's
//! motion. On a phone, UIKit's UIAccelerometer and UIDevice ask SpringBoard to send the frontmost
//! app GraphicsServices events with the accelerometer's readings and the device's orientation.
//! Each app here has its own namespace without SpringBoard, so the runtime answers in its place
//! and the app's input sends the events (`Input::deliver_motion`).

use super::{Mach, HEADER_SIZE, NDR, SEND_INVALID_DATA, SEND_INVALID_DEST};
use crate::macho::word;
use std::time::Duration;

const SERVICE: &[u8] = b"com.apple.springboard.services";
/// SBSetAccelerometerDeviceOrientationChangedEventsEnabled(port, enabled).
const ORIENTATION_EVENTS: u32 = 2_000_043;
/// SBSetAccelerometerRawEventsInterval(port, seconds); zero stops the readings.
const ACCELEROMETER_INTERVAL: u32 = 2_000_044;
/// UIAccelerometer allows 10 to 100 readings a second.
const FASTEST: Duration = Duration::from_millis(10);
const SLOWEST: Duration = Duration::from_secs(1);

pub(super) struct SpringBoardServices {
    port: u32,
    accelerometer: Option<Duration>,
    orientation_events: bool,
}

impl SpringBoardServices {
    pub(super) fn owns(&self, port: u32) -> bool {
        port == self.port
    }
}

impl Mach {
    pub(crate) fn install_springboard_services(&mut self) -> Option<()> {
        if self.services.contains_key(SERVICE) {
            return Some(());
        }
        let port = self.allocate_name()?;
        self.services.insert(SERVICE.to_vec(), port);
        self.springboard_services = Some(SpringBoardServices { port, accelerometer: None, orientation_events: false });
        Some(())
    }

    /// How often the app wants the accelerometer's readings, if at all.
    pub(crate) fn accelerometer_interval(&self) -> Option<Duration> {
        self.springboard_services.as_ref()?.accelerometer
    }

    pub(crate) fn wants_orientation_events(&self) -> bool {
        self.springboard_services.as_ref().is_some_and(|services| services.orientation_events)
    }

    /// Both requests are one-way; anything else fails as it would without SpringBoard.
    pub(super) fn springboard_services_message(&mut self, destination: u32, request: &[u8]) -> Result<(), u32> {
        if !self.send_rights.contains_key(&destination) {
            return Err(SEND_INVALID_DEST);
        }
        let body = &request[HEADER_SIZE..];
        if word(request, 0) != 0x13 || word(request, 12) != 0 || body.len() < 8 || body[..8] != NDR {
            return Err(SEND_INVALID_DATA);
        }
        let services = self.springboard_services.as_mut().unwrap();
        match (word(request, 20), body.len()) {
            (ORIENTATION_EVENTS, 12) => services.orientation_events = word(body, 8) != 0,
            (ACCELEROMETER_INTERVAL, 16) => {
                let seconds = f64::from_le_bytes(body[8..16].try_into().unwrap());
                services.accelerometer = (seconds > 0.0 && seconds.is_finite())
                    .then(|| Duration::from_secs_f64(seconds).clamp(FASTEST, SLOWEST));
            }
            _ => return Err(SEND_INVALID_DATA),
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn message(id: u32, body: &[u8], port: u32) -> Vec<u8> {
        let mut message: Vec<u8> = [0x13, (HEADER_SIZE + 8 + body.len()) as u32, port, 0, 0, id]
            .into_iter()
            .flat_map(u32::to_le_bytes)
            .collect();
        message.extend(NDR);
        message.extend(body);
        message
    }

    #[test]
    fn an_app_turns_the_accelerometer_and_orientation_events_on_and_off() {
        let mut mach = Mach::new(true);
        mach.install_springboard_services().unwrap();
        let port = mach.springboard_services.as_ref().unwrap().port;
        mach.issue_send(port);
        assert_eq!(mach.accelerometer_interval(), None);
        let interval = |seconds: f64| message(ACCELEROMETER_INTERVAL, &seconds.to_le_bytes(), port);
        mach.springboard_services_message(port, &interval(1.0 / 60.0)).unwrap();
        assert_eq!(mach.accelerometer_interval(), Some(Duration::from_secs_f64(1.0 / 60.0)));
        mach.springboard_services_message(port, &interval(0.001)).unwrap();
        assert_eq!(mach.accelerometer_interval(), Some(FASTEST));
        mach.springboard_services_message(port, &interval(0.0)).unwrap();
        assert_eq!(mach.accelerometer_interval(), None);
        mach.springboard_services_message(port, &message(ORIENTATION_EVENTS, &1u32.to_le_bytes(), port)).unwrap();
        assert!(mach.wants_orientation_events());
        // Other SpringBoard requests fail as they did without the service.
        assert_eq!(mach.springboard_services_message(port, &message(2_000_000, &[], port)), Err(SEND_INVALID_DATA));
    }
}
