//! The running session's touch inbox, reachable from the host's UI thread. It also takes the
//! device's motion.

use portquarry_runtime::{TouchInbox, TouchPhase};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

static INBOX: Mutex<Option<Arc<TouchInbox>>> = Mutex::new(None);

pub(crate) fn connect(inbox: Option<Arc<TouchInbox>>) {
    *INBOX.lock().unwrap_or_else(PoisonError::into_inner) = inbox;
}

/// Uses the guest's phase numbers. `finger` is the host's id for the finger. Touches without a
/// running session are dropped.
pub(crate) fn post(finger: u32, phase: u32, x: f32, y: f32, age: Duration) {
    let phase = match phase {
        1 => TouchPhase::Down,
        2 => TouchPhase::Move,
        6 => TouchPhase::Up,
        8 => TouchPhase::Cancel,
        _ => return,
    };
    if let Some(inbox) = &*INBOX.lock().unwrap_or_else(PoisonError::into_inner) {
        inbox.post(finger, phase, x, y, age);
    }
}

fn with_inbox<T>(use_inbox: impl FnOnce(&TouchInbox) -> T) -> Option<T> {
    INBOX.lock().unwrap_or_else(PoisonError::into_inner).as_deref().map(use_inbox)
}

/// An accelerometer reading in g along the guest screen: x right, y up, z out of the screen.
pub(crate) fn post_acceleration(x: f32, y: f32, z: f32) {
    with_inbox(|inbox| inbox.post_acceleration([x, y, z]));
}

/// The device's orientation relative to the guest screen, as a UIDeviceOrientation (1 to 6).
pub(crate) fn post_orientation(orientation: u32) {
    with_inbox(|inbox| inbox.post_orientation(orientation));
}

/// Seconds between the readings the guest in front wants, or 0 when it wants none.
pub(crate) fn accelerometer_interval() -> f64 {
    with_inbox(|inbox| inbox.accelerometer_interval()).flatten().map_or(0.0, |interval| interval.as_secs_f64())
}
