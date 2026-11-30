use portquarry_runtime::{prepare_launch_services, Firmware, Process, TouchPhase};
use std::io;
use std::path::Path;
use std::time::Duration;
use tempfile::TempDir;

const GUEST_BUDGET: u64 = 600_000_000;
const HOME_BUDGET: u64 = 4_000_000_000;
const SPRINGBOARD: &str = "/System/Library/CoreServices/SpringBoard.app/SpringBoard";

pub struct GuestSession {
    process: Process,
    _bundle: Option<TempDir>,
    uses_gl: bool,
    budget: u64,
}

pub struct ScreenFrame {
    pub width: u32,
    pub height: u32,
    pub argb: Vec<u32>,
}

impl GuestSession {
    pub fn open(firmware_root: &Path, executable: &Path, data: &Path) -> io::Result<Self> {
        let mut firmware = Firmware::read(firmware_root)?;
        firmware.mount_user_data(data)?;
        Self::launch(firmware, executable, None, false)
    }

    pub fn open_ipa(
        firmware_root: &Path,
        archive: &Path,
        scratch: &Path,
        data: &Path,
        autoplay: bool,
    ) -> io::Result<Self> {
        let mut firmware = Firmware::read(firmware_root)?;
        firmware.mount_user_data(data)?;
        let (unpacked, bundle) = crate::bundle::unpack(archive, scratch)?;
        let executable = firmware.mount_application(&bundle)?;
        Self::launch(firmware, &executable, Some(unpacked), autoplay)
    }

    fn launch(
        firmware: Firmware,
        executable: &Path,
        bundle: Option<TempDir>,
        autoplay: bool,
    ) -> io::Result<Self> {
        let home = executable == Path::new(SPRINGBOARD);
        let firmware = if home {
            prepare_launch_services(firmware, false)?
        } else {
            firmware
        };
        let image = firmware.executable(executable)?;
        let entry = image
            .entry
            .ok_or_else(|| io::Error::other("guest executable has no entry point"))?;
        let program = executable.as_os_str().as_encoded_bytes();
        let args: &[&[u8]] = if home {
            &[program]
        } else {
            &[program, b"-RegisterForSystemEvents", b"YES"]
        };
        let environment: &[&[u8]] = if autoplay {
            &[b"BUZZBEE_AUTOPLAY=1"]
        } else {
            &[]
        };
        let mut process = Process::load_from_firmware(firmware, &image, args, environment)?;
        process.start_ios6_window_server(
            entry,
            120_000_000,
            &mut io::sink(),
            &mut io::sink(),
            false,
        )?;
        Ok(Self {
            process,
            uses_gl: bundle.is_some(),
            _bundle: bundle,
            budget: if home { HOME_BUDGET } else { GUEST_BUDGET },
        })
    }

    pub fn touch(&mut self, phase: TouchPhase, x: f32, y: f32) -> bool {
        self.process.queue_touch(phase, x, y)
    }

    pub fn render(&mut self, timeout: Duration) -> io::Result<Option<ScreenFrame>> {
        let output = if self.uses_gl {
            self.process.run_to_display_frame(
                self.budget,
                timeout,
                &mut io::sink(),
                &mut io::sink(),
                false,
            )
        } else {
            self.process.run_to_uikit_frame(
                self.budget,
                timeout,
                &mut io::sink(),
                &mut io::sink(),
                false,
            )
        };
        match output {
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
