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
    time: Option<Instant>,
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
    pending_url: Option<Vec<u8>>,
}

impl Input {
    pub(crate) fn open_url(&mut self, url: &str) -> bool {
        let target = url
            .strip_prefix("http://")
            .or_else(|| url.strip_prefix("https://"));
        let host = target
            .and_then(|rest| rest.split(['/', '?', '#']).next())
            .and_then(|authority| authority.rsplit('@').next());
        if !host.is_some_and(|host| !host.is_empty() && !host.starts_with(':'))
            || url.len() > 4096
            || !url.bytes().all(|byte| (33..=126).contains(&byte))
        {
            return false;
        }
        // GraphicsServices adds two unused words before the NUL-terminated URL.
        let mut event = vec![0; 52 + 8];
        event[..4].copy_from_slice(&2006u32.to_le_bytes());
        event[48..52].copy_from_slice(&(url.len() as u32 + 9).to_le_bytes());
        event.extend(url.as_bytes());
        event.push(0);
        self.pending_url = Some(event);
        true
    }

    pub(crate) fn press_home(&mut self) {
        if self.home_button.is_none() {
            self.home_button = Some(None);
        }
    }

    pub(crate) fn touch(
        &mut self,
        phase: TouchPhase,
        x: f32,
        y: f32,
        time: Option<Instant>,
    ) -> bool {
        if !(0.0..320.0).contains(&x)
            || !(0.0..480.0).contains(&y)
            // Reserve room for the end of an active gesture even if moves fill the queue.
            || (self.pending.len() >= 255 && matches!(phase, TouchPhase::Down | TouchPhase::Move))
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
            time,
        });
        true
    }

    pub(crate) fn deliver(&mut self, mach: &mut Mach) {
        self.deliver_at(mach, Instant::now());
    }

    pub(crate) fn deliver_at(&mut self, mach: &mut Mach, now: Instant) {
        self.wake = None;
        if self.down_delivered && self.down_taken.is_none() && mach.input_queue_empty() {
            // The guest can consume the press while the user is still holding it.
            // Start the spacing at that point, before a release enters the queue.
            self.down_taken = Some(now);
        }
        if let Some(event) = &mut self.pending_url {
            event[28..36].copy_from_slice(&mach.monotonic_ticks().to_le_bytes());
            if !mach.post_input(event) {
                self.wake = Some(now + Duration::from_millis(2));
                return;
            }
            self.pending_url = None;
        }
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
                    self.wake = Some(now + Duration::from_millis(2));
                    return;
                }
                if touch.phase == TouchPhase::Up || touch.time.is_none() {
                    let ready = *self.down_taken.get_or_insert(now) + Duration::from_millis(50);
                    if now < ready {
                        self.wake = Some(ready);
                        return;
                    }
                }
                self.down_delivered = false;
            }
            let now_tick = mach.monotonic_ticks();
            let elapsed = touch
                .time
                .map_or(0, |time| time.elapsed().as_nanos() as u64);
            if !mach
                .post_input(&touch.data(now_tick.saturating_sub(elapsed), mach.uses_ios6_input()))
            {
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
        self.pending.is_empty()
            && self.home_button.is_none()
            && self.pending_url.is_none()
            && mach.input_queue_idle()
    }

    #[cfg(target_os = "android")]
    pub(crate) fn home_button_released(&self) -> bool {
        self.home_button.is_none()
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
        assert!(!input.touch(TouchPhase::Up, 118.0, 363.0, None));
        assert!(input.touch(TouchPhase::Down, 118.0, 363.0, None));
        assert!(!input.touch(TouchPhase::Down, 118.0, 363.0, None));
        assert!(input.touch(TouchPhase::Up, 118.0, 363.0, None));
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

    #[test]
    fn a_full_move_queue_cannot_drop_a_release() {
        let mut input = Input::default();
        assert!(input.touch(TouchPhase::Down, 40.0, 180.0, None));
        for index in 1..255 {
            assert!(input.touch(TouchPhase::Move, 40.0 + index as f32, 180.0, None));
        }
        assert!(!input.touch(TouchPhase::Move, 295.0, 180.0, None));
        assert!(input.touch(TouchPhase::Up, 295.0, 180.0, None));
        assert_eq!(input.pending.len(), 256);
        assert!(!input.active);
    }
}
