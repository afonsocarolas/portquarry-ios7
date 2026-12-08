//! Touches handed over by the host's UI thread while the guest runs on its own thread.

use crate::input::TouchPhase;
use std::collections::VecDeque;
use std::sync::{Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

#[derive(Clone, Copy, Debug, PartialEq)]
pub(crate) struct HostTouch {
    pub(crate) phase: TouchPhase,
    pub(crate) x: f32,
    pub(crate) y: f32,
    pub(crate) time: Instant,
}

#[derive(Default)]
pub struct TouchInbox {
    touches: Mutex<VecDeque<HostTouch>>,
    arrived: Condvar,
}

impl TouchInbox {
    /// `age` is how long ago the host sampled the finger.
    pub fn post(&self, phase: TouchPhase, x: f32, y: f32, age: Duration) {
        let now = Instant::now();
        let touch = HostTouch { phase, x, y, time: now.checked_sub(age).unwrap_or(now) };
        let mut touches = self.lock();
        match touches.back_mut() {
            // The guest only needs the finger's latest position.
            Some(last) if phase == TouchPhase::Move && last.phase == phase => *last = touch,
            _ => touches.push_back(touch),
        }
        drop(touches);
        self.arrived.notify_one();
    }

    pub(crate) fn take(&self) -> VecDeque<HostTouch> {
        std::mem::take(&mut *self.lock())
    }

    /// Sleeps until the timeout or the next touch, whichever is first.
    pub(crate) fn wait(&self, timeout: Duration) {
        let touches = self.lock();
        if touches.is_empty() {
            drop(self.arrived.wait_timeout(touches, timeout));
        }
    }

    fn lock(&self) -> MutexGuard<'_, VecDeque<HostTouch>> {
        self.touches.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;

    #[test]
    fn consecutive_moves_keep_the_latest_position_and_every_press_and_release() {
        let inbox = TouchInbox::default();
        for (phase, x) in [
            (TouchPhase::Down, 1.0), (TouchPhase::Move, 2.0), (TouchPhase::Move, 3.5),
            (TouchPhase::Up, 4.0), (TouchPhase::Down, 5.0), (TouchPhase::Move, 6.0),
        ] {
            inbox.post(phase, x, 10.0, Duration::ZERO);
        }
        let taken: Vec<_> = inbox.take().into_iter().map(|touch| (touch.phase as u32, touch.x)).collect();
        assert_eq!(taken, [(1, 1.0), (2, 3.5), (6, 4.0), (1, 5.0), (2, 6.0)]);
        assert!(inbox.take().is_empty());
    }

    #[test]
    fn a_touch_wakes_an_idle_guest() {
        let inbox = Arc::new(TouchInbox::default());
        let host = Arc::clone(&inbox);
        let start = Instant::now();
        let poster = std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(20));
            host.post(TouchPhase::Down, 1.0, 1.0, Duration::ZERO);
        });
        while inbox.take().is_empty() {
            inbox.wait(Duration::from_secs(10));
        }
        assert!(start.elapsed() < Duration::from_secs(5));
        poster.join().unwrap();
    }
}
