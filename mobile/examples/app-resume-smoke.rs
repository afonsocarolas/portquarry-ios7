//! Opens apps from the original Home screen, leaves them with Home and checks that the last one
//! comes back where it was. Input goes through the same inbox as on a phone.

use portquarry_mobile::{GuestSession, ScreenFrame};
use portquarry_runtime::TouchPhase;
use std::fs::{self, File};
use std::io::{self, BufWriter, Write};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

const SETTINGS: (f32, f32) = (274.0, 326.0);
const NOTES: (f32, f32) = (46.0, 238.0);

struct Device {
    session: GuestSession,
    frame: Option<ScreenFrame>,
    output: PathBuf,
}

impl Device {
    /// Runs the guest as a host does and keeps its latest frame.
    fn run(&mut self, time: Duration) -> io::Result<()> {
        let end = Instant::now() + time;
        while Instant::now() < end {
            if let Some(frame) = self.session.render(Duration::from_millis(20))? {
                self.frame = Some(frame);
            }
        }
        Ok(())
    }

    fn wait(&mut self, what: &str, seconds: u64, accept: impl Fn(&ScreenFrame) -> bool) -> io::Result<Duration> {
        let start = Instant::now();
        while start.elapsed() < Duration::from_secs(seconds) {
            self.run(Duration::from_millis(20))?;
            if self.frame.as_ref().is_some_and(&accept) {
                return Ok(start.elapsed());
            }
        }
        self.save("failed")?;
        Err(io::Error::other(format!("timed out waiting for {what}")))
    }

    fn touch(&self, phase: TouchPhase, (x, y): (f32, f32)) {
        self.session.touch_inbox().post(phase, x, y, Duration::ZERO);
    }

    fn tap(&mut self, point: (f32, f32)) -> io::Result<()> {
        self.touch(TouchPhase::Down, point);
        self.run(Duration::from_millis(100))?;
        self.touch(TouchPhase::Up, point);
        Ok(())
    }

    fn drag(&mut self, from: (f32, f32), to: (f32, f32), steps: u32) -> io::Result<()> {
        self.touch(TouchPhase::Down, from);
        for step in 1..=steps {
            self.run(Duration::from_millis(16))?;
            let part = step as f32 / steps as f32;
            self.touch(TouchPhase::Move, (from.0 + (to.0 - from.0) * part, from.1 + (to.1 - from.1) * part));
        }
        Ok(())
    }

    fn home(&mut self) -> io::Result<()> {
        self.session.return_home()?;
        self.wait("the Home screen", 15, shows_home)?;
        self.run(Duration::from_millis(1500))
    }

    fn save(&self, name: &str) -> io::Result<()> {
        let Some(frame) = &self.frame else { return Ok(()) };
        let mut file = BufWriter::new(File::create(self.output.join(format!("{name}.ppm")))?);
        writeln!(file, "P6\n{} {}\n255", frame.width, frame.height)?;
        file.write_all(&frame.rgb_bytes())?;
        file.flush()
    }
}

fn main() -> io::Result<()> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let [root, output] = args.as_slice() else {
        return Err(io::Error::other("usage: app-resume-smoke FIRMWARE_ROOT OUTPUT_DIRECTORY"));
    };
    let output = Path::new(output);
    fs::create_dir_all(output)?;
    let scratch = tempfile::Builder::new().prefix("device-").tempdir_in(output)?;
    portquarry_runtime::set_uikit_window_server(std::env::var_os("PQ_BITMAP_CAPTURE").is_none());
    let session = GuestSession::open_home(Path::new(root), &scratch.path().join("data"), scratch.path(), &[], false)?;
    let mut device = Device { session, frame: None, output: output.to_owned() };
    device.wait("the lock screen", 90, |frame| frame.rgb_pixel(60, 860).iter().all(|&value| value > 170))?;
    device.run(Duration::from_secs(2))?;
    device.drag((50.0, 430.0), (250.0, 430.0), 24)?;
    device.touch(TouchPhase::Up, (250.0, 430.0));
    device.wait("the Home screen", 25, shows_home)?;
    device.run(Duration::from_secs(3))?;

    device.tap(SETTINGS)?;
    let launch = device.wait("Settings", 30, shows_settings)?;
    device.run(Duration::from_secs(3))?;
    device.drag((160.0, 400.0), (160.0, 200.0), 30)?;
    device.run(Duration::from_millis(600))?;
    device.touch(TouchPhase::Up, (160.0, 200.0));
    device.run(Duration::from_secs(2))?;
    let scrolled = device.frame.clone().unwrap();
    device.save("scrolled")?;

    // Leave and come back several times. A fresh launch would show the top of the list.
    for round in 1..=5 {
        device.home()?;
        device.tap(SETTINGS)?;
        let resume = device.wait("the scrolled Settings list", 5, |frame| same(frame, &scrolled))?;
        println!("round {round}: Settings came back in {} ms (first launch {} ms)", resume.as_millis(), launch.as_millis());
        device.run(Duration::from_millis(800))?;
    }
    device.save("resumed")?;
    // The resumed app still takes touches.
    device.drag((160.0, 200.0), (160.0, 400.0), 30)?;
    device.run(Duration::from_millis(600))?;
    device.touch(TouchPhase::Up, (160.0, 400.0));
    device.wait("the top of the list after a drag", 8, shows_settings)?;
    println!("PASS: Settings resumed with its scroll position and kept taking touches");

    // Leaving with the finger down must not leave the app with a stuck touch.
    device.drag((160.0, 300.0), (160.0, 250.0), 10)?;
    device.home()?;
    device.touch(TouchPhase::Up, (160.0, 250.0));
    device.run(Duration::from_millis(300))?;
    device.tap(SETTINGS)?;
    device.wait("Settings after an interrupted drag", 5, |frame| !shows_home(frame))?;
    device.run(Duration::from_secs(2))?;
    device.tap((118.0, 363.0))?;
    let settings = device.frame.clone().unwrap();
    device.wait("a row opened by a tap", 8, |frame| !same(frame, &settings))?;
    println!("PASS: an interrupted drag ended with the app");

    // Another app replaces it. Both still open.
    device.home()?;
    device.tap(NOTES)?;
    device.wait("Notes", 30, |frame| !shows_home(frame))?;
    device.run(Duration::from_secs(4))?;
    let notes = device.frame.clone().unwrap();
    device.save("notes")?;
    device.home()?;
    device.tap(SETTINGS)?;
    device.wait("Settings after Notes", 30, |frame| !shows_home(frame) && !same(frame, &notes))?;
    device.run(Duration::from_secs(4))?;
    device.save("settings-after-notes")?;
    device.home()?;
    // Without the suspended process SpringBoard's record of it must not block a fresh launch.
    device.session.release_suspended();
    device.tap(SETTINGS)?;
    device.wait("Settings after releasing memory", 30, |frame| !shows_home(frame))?;
    device.run(Duration::from_secs(3))?;
    device.save("settings-after-release")?;
    device.home()?;
    println!("PASS: other apps and a released app opened afresh");
    Ok(())
}

fn near(frame: &ScreenFrame, x: usize, y: usize, colour: [u8; 3], tolerance: u8) -> bool {
    frame.rgb_pixel(x, y).iter().zip(colour).all(|(&value, wanted)| value.abs_diff(wanted) <= tolerance)
}

/// The same stock icon colours that the device checks look for.
fn shows_home(frame: &ScreenFrame) -> bool {
    near(frame, 85, 120, [0xe1, 0xea, 0xf2], 24)
        && near(frame, 378, 127, [0xc8, 0x81, 0x0e], 35)
        && near(frame, 435, 104, [0xf6, 0xe3, 0x5e], 35)
}

fn shows_settings(frame: &ScreenFrame) -> bool {
    near(frame, 278, 86, [0xff; 3], 12) && near(frame, 118, 193, [0; 3], 28) && near(frame, 425, 370, [0xf7; 3], 12)
}

fn same(frame: &ScreenFrame, other: &ScreenFrame) -> bool {
    let mut changed = 0;
    for y in (130..950).step_by(5) {
        for x in (10..630).step_by(5) {
            let (a, b) = (frame.rgb_pixel(x, y), other.rgb_pixel(x, y));
            changed += usize::from(a.iter().zip(b).any(|(&a, b)| a.abs_diff(b) > 24));
        }
    }
    changed < 160
}
