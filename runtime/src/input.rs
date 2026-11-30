use crate::mach::Mach;
use std::collections::VecDeque;
use std::time::{Duration, Instant};

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum TouchPhase {
    Down = 1,
    Move = 2,
    Up = 6,
    Cancel = 8,
}

#[derive(Clone, Copy)]
struct Touch {
    phase: TouchPhase,
    x: f32,
    y: f32,
    identity: u8,
    proximity: u8,
}

impl Touch {
    fn data(self, tick: u64, wide: bool) -> Vec<u8> {
        let mut data = vec![0; 52 + 36 + if wide { 28 } else { 24 }];
        data[..4].copy_from_slice(&3001u32.to_le_bytes());
        data[16..20].copy_from_slice(&self.x.to_le_bytes());
        data[20..24].copy_from_slice(&self.y.to_le_bytes());
        data[28..36].copy_from_slice(&tick.to_le_bytes());
        let payload = (data.len() - 52) as u32;
        data[48..52].copy_from_slice(&payload.to_le_bytes());
        data[52..56].copy_from_slice(&(self.phase as u32).to_le_bytes());
        data[86..88].copy_from_slice(&1u16.to_le_bytes());
        data[88..92].copy_from_slice(&[1, self.identity, self.proximity, 0]);
        data[100..104].copy_from_slice(&self.x.to_le_bytes());
        data[104..108].copy_from_slice(&self.y.to_le_bytes());
        data
    }
}

#[derive(Default)]
pub(crate) struct Input {
    pending: VecDeque<Touch>,
    active: bool,
    identity: u8,
    down_delivered: bool,
    down_taken: Option<Instant>,
    wake: Option<Instant>,
    home_button: Option<Option<Instant>>,
}

impl Input {
    pub(crate) fn press_home(&mut self) {
        if self.home_button.is_none() {
            self.home_button = Some(None);
        }
    }

    pub(crate) fn touch(&mut self, phase: TouchPhase, x: f32, y: f32) -> bool {
        if !(0.0..320.0).contains(&x)
            || !(0.0..480.0).contains(&y)
            || self.pending.len() >= 256
            || (phase == TouchPhase::Down) == self.active
        {
            return false;
        }
        if phase == TouchPhase::Down {
            self.active = true;
            self.identity = self.identity % 255 + 1;
        } else if matches!(phase, TouchPhase::Up | TouchPhase::Cancel) {
            self.active = false;
        }
        self.pending.push_back(Touch {
            phase,
            x,
            y,
            identity: self.identity,
            proximity: if self.active { 3 } else { 0 },
        });
        true
    }

    pub(crate) fn deliver(&mut self, mach: &mut Mach) {
        self.wake = None;
        let now = Instant::now();
        if let Some(release) = self.home_button {
            if let Some(release_at) = release.filter(|&release_at| now < release_at) {
                self.wake = Some(release_at);
                return;
            }
            let mut event = [0; 52];
            event[..4].copy_from_slice(&(1000u32 + u32::from(release.is_some())).to_le_bytes());
            event[28..36].copy_from_slice(&mach.monotonic_ticks().to_le_bytes());
            if !mach.post_input(&event) {
                self.wake = Some(now + Duration::from_millis(2));
                return;
            }
            if release.is_none() {
                let time = now + Duration::from_millis(100);
                self.home_button = Some(Some(time));
                self.wake = Some(time);
                return;
            }
            self.home_button = None;
        }
        while let Some(&touch) = self.pending.front() {
            if self.down_delivered && touch.phase != TouchPhase::Down {
                if !mach.input_queue_empty() {
                    self.down_taken = None;
                    self.wake = Some(now + Duration::from_millis(2));
                    return;
                }
                let ready = *self.down_taken.get_or_insert(now) + Duration::from_millis(50);
                if now < ready {
                    self.wake = Some(ready);
                    return;
                }
                self.down_delivered = false;
            }
            if !mach.post_input(&touch.data(mach.monotonic_ticks(), mach.uses_ios6_input())) {
                self.wake = Some(now + Duration::from_millis(2));
                return;
            }
            self.pending.pop_front();
            if touch.phase == TouchPhase::Down {
                self.down_delivered = true;
                self.down_taken = None;
            }
        }
    }

    pub(crate) fn drained(&self, mach: &Mach) -> bool {
        self.pending.is_empty() && self.home_button.is_none() && mach.input_queue_idle()
    }

    pub(crate) fn deadline(&self) -> Option<Instant> {
        self.wake
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::macho::word;

    #[test]
    fn a_tap_has_one_touch_identity_and_a_proximity_change() {
        let mut input = Input::default();
        assert!(!input.touch(TouchPhase::Up, 118.0, 363.0));
        assert!(input.touch(TouchPhase::Down, 118.0, 363.0));
        assert!(!input.touch(TouchPhase::Down, 118.0, 363.0));
        assert!(input.touch(TouchPhase::Up, 118.0, 363.0));
        let down = input.pending[0].data(1, true);
        let up = input.pending[1].data(2, true);
        assert_eq!(word(&down, 0), 3001);
        assert_eq!(word(&down, 48), 64);
        assert_eq!(word(&up, 48), 64);
        assert_eq!((word(&down, 52), word(&up, 52)), (1, 6));
        assert_eq!(down[89], up[89]);
        assert_eq!((down[90], up[90]), (3, 0));
        assert_eq!(
            (word(&down, 16), word(&down, 20)),
            (118f32.to_bits(), 363f32.to_bits())
        );
    }
}
