use portquarry_runtime::{Firmware, Process, TouchPhase};
use std::io;
use std::path::Path;
use std::time::Duration;

const GUEST_BUDGET: u64 = 600_000_000;

pub struct GuestSession {
    process: Process,
}

pub struct ScreenFrame {
    pub width: u32,
    pub height: u32,
    pub argb: Vec<u32>,
}

impl GuestSession {
    pub fn open(firmware_root: &Path, executable: &Path) -> io::Result<Self> {
        let firmware = Firmware::read(firmware_root)?;
        let image = firmware.executable(executable)?;
        let entry = image
            .entry
            .ok_or_else(|| io::Error::other("guest executable has no entry point"))?;
        let args: &[&[u8]] = &[
            executable.as_os_str().as_encoded_bytes(),
            b"-RegisterForSystemEvents",
            b"YES",
        ];
        let mut process = Process::load_from_firmware(firmware, &image, args, &[])?;
        process.start_ios6_window_server(
            entry,
            120_000_000,
            &mut io::sink(),
            &mut io::sink(),
            false,
        )?;
        Ok(Self { process })
    }

    pub fn touch(&mut self, phase: TouchPhase, x: f32, y: f32) -> bool {
        self.process.queue_touch(phase, x, y)
    }

    pub fn render(&mut self, timeout: Duration) -> io::Result<Option<ScreenFrame>> {
        match self.process.run_to_uikit_frame(
            GUEST_BUDGET,
            timeout,
            &mut io::sink(),
            &mut io::sink(),
            false,
        ) {
            Ok(frame) => Ok(Some(ScreenFrame {
                width: frame.width,
                height: frame.height,
                argb: frame
                    .rgb
                    .as_chunks::<3>()
                    .0
                    .iter()
                    .map(|&[red, green, blue]| u32::from_be_bytes([255, red, green, blue]))
                    .collect(),
            })),
            Err(error) if error.kind() == io::ErrorKind::TimedOut => Ok(None),
            Err(error) => Err(error),
        }
    }
}
