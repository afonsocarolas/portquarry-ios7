//! The running session's touch inbox, reachable from the host's UI thread.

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
