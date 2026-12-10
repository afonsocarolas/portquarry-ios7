//! Plays input into InputProbe and checks the calls UIKit makes in the app.
use portquarry_runtime::{Firmware, Process, TouchPhase};
use std::env;
use std::io;
use std::path::Path;
use std::time::Duration;

fn main() -> io::Result<()> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    let [root, bundle] = args.as_slice() else {
        return Err(io::Error::other("usage: input-probe-smoke FIRMWARE_ROOT InputProbe.app"));
    };
    let mut probe = Probe::launch(Path::new(root), Path::new(bundle))?;
    // Four fingers land and lift in different orders. A finger that stays down must stay one
    // UITouch: it never ends, or begins again, because another finger came or went.
    use TouchPhase::{Down, Move, Up};
    let steps = [
        (1, Down, 60.0, 400.0, "began 1 of 1"),
        (2, Down, 200.0, 200.0, "began 1 of 2"),
        (2, Move, 220.0, 200.0, "moved 1 of 2"),
        (2, Up, 220.0, 200.0, "ended 1 of 2"),
        (1, Move, 62.0, 400.0, "moved 1 of 1"),
        (3, Down, 100.0, 100.0, "began 1 of 2"),
        (1, Up, 62.0, 400.0, "ended 1 of 2"),
        (3, Move, 110.0, 100.0, "moved 1 of 1"),
        (4, Down, 150.0, 300.0, "began 1 of 2"),
        (2, Down, 250.0, 50.0, "began 1 of 3"),
        (4, Move, 160.0, 300.0, "moved 1 of 3"),
        (3, Up, 110.0, 100.0, "ended 1 of 3"),
        (2, Up, 250.0, 50.0, "ended 1 of 2"),
        (4, Move, 170.0, 300.0, "moved 1 of 1"),
        (4, Up, 170.0, 300.0, "ended 1 of 1"),
    ];
    for (finger, phase, x, y, expected) in steps {
        if !probe.guest.queue_finger_touch(finger, phase, x, y) {
            return Err(io::Error::other(format!("could not queue {phase:?} of finger {finger}")));
        }
        let seen = probe.settle()?;
        if seen != [expected] {
            return Err(io::Error::other(format!(
                "{phase:?} of finger {finger}: expected [{expected}], UIKit called {seen:?}"
            )));
        }
    }
    println!("PASS: {} touches of four fingers gave UIKit's expected calls", steps.len());
    Ok(())
}

struct Probe {
    guest: Process,
    log: Vec<u8>,
}

impl Probe {
    fn launch(root: &Path, bundle: &Path) -> io::Result<Self> {
        let mut firmware = Firmware::read(root)?;
        let path = firmware.mount_application(bundle)?;
        let executable = firmware.executable(&path)?;
        let args: &[&[u8]] = &[path.as_os_str().as_encoded_bytes(), b"-RegisterForSystemEvents", b"YES"];
        let guest = Process::load_from_firmware(firmware, &executable, args, &[])?;
        let entry = executable.entry.ok_or_else(|| io::Error::other("InputProbe has no Mach-O entry"))?;
        let mut probe = Self { guest, log: Vec::new() };
        probe.guest.start_ios6_window_server(entry, 120_000_000, &mut io::sink(), &mut probe.log, false)?;
        probe.guest.run_to_display_frame(600_000_000, Duration::from_secs(30), &mut io::sink(), &mut probe.log, false)?;
        if !probe.lines().iter().any(|line| line == "ready") {
            return Err(io::Error::other(format!("InputProbe did not start\n{}", String::from_utf8_lossy(&probe.log))));
        }
        probe.log.clear();
        Ok(probe)
    }

    /// Runs the guest until it has had time to handle what was queued, and returns its new lines.
    fn settle(&mut self) -> io::Result<Vec<String>> {
        for _ in 0..6 {
            match self.guest.run_to_display_frame(30_000_000, Duration::from_millis(150), &mut io::sink(), &mut self.log, false) {
                Err(error) if error.kind() != io::ErrorKind::TimedOut => return Err(error),
                _ => (),
            }
        }
        let lines = self.lines();
        self.log.clear();
        Ok(lines)
    }

    fn lines(&self) -> Vec<String> {
        String::from_utf8_lossy(&self.log)
            .lines()
            .filter_map(|line| line.split_once("probe: ").map(|(_, rest)| rest.to_string()))
            .collect()
    }
}
