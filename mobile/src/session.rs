use portquarry_runtime::{prepare_launch_services, DisplayFrame, Firmware, Process, TouchPhase};
use std::io;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};
use tempfile::TempDir;

const GUEST_BUDGET: u64 = 600_000_000;
const HOME_BUDGET: u64 = 4_000_000_000;
const SPRINGBOARD: &str = "/System/Library/CoreServices/SpringBoard.app/SpringBoard";

pub struct GuestSession {
    process: Process,
    foreground: Option<Foreground>,
    _bundles: Vec<TempDir>,
    frames: FrameSource,
    budget: u64,
    returning_home: Option<Instant>,
}

enum FrameSource {
    UIKit,
    Display,
    Application,
}

struct Foreground {
    process: Process,
    startup_deadline: Option<Instant>,
    snapshot: Option<DisplayFrame>,
}

pub struct ScreenFrame {
    pub width: u32,
    pub height: u32,
    pub argb: Vec<u32>,
}

impl GuestSession {
    pub fn open(firmware_root: &Path, executable: &Path, data: &Path) -> io::Result<Self> {
        Self::open_executable(firmware_root, executable, data, false)
    }

    pub fn open_executable(
        firmware_root: &Path,
        executable: &Path,
        data: &Path,
        network: bool,
    ) -> io::Result<Self> {
        let firmware = Self::mount_firmware(firmware_root, data, network)?;
        Self::launch(firmware, executable, Vec::new(), FrameSource::UIKit, false)
    }

    pub fn open_home(
        firmware_root: &Path,
        data: &Path,
        scratch: &Path,
        applications: &[PathBuf],
        network: bool,
    ) -> io::Result<Self> {
        let mut firmware = Self::mount_firmware(firmware_root, data, network)?;
        let mut bundles = Vec::new();
        for application in applications {
            match Self::mount_application(&mut firmware, application, scratch) {
                Ok((_, unpacked)) => bundles.extend(unpacked),
                Err(error) => eprintln!("{}: {error}", application.display()),
            }
        }
        Self::launch(
            firmware,
            Path::new(SPRINGBOARD),
            bundles,
            FrameSource::UIKit,
            false,
        )
    }

    pub fn open_system_app(
        firmware_root: &Path,
        data: &Path,
        identifier: &str,
        network: bool,
        url: Option<&str>,
    ) -> io::Result<Self> {
        let firmware = Self::mount_firmware(firmware_root, data, network)?;
        let executable = firmware.application_executable(identifier)?;
        let mut session = Self::launch(firmware, &executable, Vec::new(), FrameSource::UIKit, false)?;
        if let Some(url) = url {
            session.process.queue_open_url(url)?;
        }
        Ok(session)
    }

    pub fn open_ipa(
        firmware_root: &Path,
        archive: &Path,
        scratch: &Path,
        data: &Path,
        autoplay: bool,
    ) -> io::Result<Self> {
        Self::open_application(firmware_root, archive, scratch, data, false, autoplay)
    }

    pub fn open_application(
        firmware_root: &Path,
        application: &Path,
        scratch: &Path,
        data: &Path,
        network: bool,
        autoplay: bool,
    ) -> io::Result<Self> {
        let mut firmware = Self::mount_firmware(firmware_root, data, network)?;
        let (executable, unpacked) = Self::mount_application(&mut firmware, application, scratch)?;
        let frames = if executable.file_name().is_some_and(|name| name == "BuzzBee") {
            FrameSource::Display
        } else {
            FrameSource::Application
        };
        Self::launch(
            firmware,
            &executable,
            unpacked.into_iter().collect(),
            frames,
            autoplay,
        )
    }

    fn mount_application(
        firmware: &mut Firmware,
        application: &Path,
        scratch: &Path,
    ) -> io::Result<(PathBuf, Option<TempDir>)> {
        let (unpacked, bundle) = if application.is_dir() {
            (None, application.to_owned())
        } else {
            let (unpacked, bundle) = crate::bundle::unpack(application, scratch)?;
            (Some(unpacked), bundle)
        };
        let executable = firmware.mount_application(&bundle)?;
        Ok((executable, unpacked))
    }

    fn mount_firmware(firmware_root: &Path, data: &Path, network: bool) -> io::Result<Firmware> {
        let mut firmware = Firmware::read(firmware_root)?;
        firmware.mount_user_data(data)?;
        if network {
            firmware.enable_network();
        }
        Ok(firmware)
    }

    fn launch(
        firmware: Firmware,
        executable: &Path,
        bundles: Vec<TempDir>,
        frames: FrameSource,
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
            foreground: None,
            frames,
            _bundles: bundles,
            budget: if home { HOME_BUDGET } else { GUEST_BUDGET },
            returning_home: None,
        })
    }

    pub fn touch(&mut self, phase: TouchPhase, x: f32, y: f32) -> bool {
        self.foreground
            .as_mut()
            .map(|app| &mut app.process)
            .unwrap_or(&mut self.process)
            .queue_touch(phase, x, y)
    }

    pub fn return_home(&mut self) -> io::Result<bool> {
        let Some(app) = self.foreground.as_mut() else {
            return Ok(false);
        };
        if app.startup_deadline.is_some() {
            self.process
                .finish_workspace_launch(&mut app.process, false)?;
            self.foreground = None;
            return Ok(true);
        }
        if self.returning_home.is_none() {
            self.process.press_home_button(app.snapshot.take());
            self.returning_home = Some(Instant::now() + Duration::from_secs(10));
        }
        Ok(true)
    }

    pub fn render(&mut self, timeout: Duration) -> io::Result<Option<ScreenFrame>> {
        let rendering_app = self.foreground.is_some() && self.returning_home.is_none();
        let output = if let Some(deadline) = self.returning_home {
            let frame = self.process.run_to_uikit_frame(
                self.budget,
                timeout,
                &mut io::sink(),
                &mut io::sink(),
                false,
            );
            if !self.process.workspace_application_active() {
                self.foreground = None;
                self.returning_home = None;
            } else if Instant::now() >= deadline {
                self.process.close_workspace_application()?;
                self.foreground = None;
                self.returning_home = None;
            }
            frame
        } else if let Some(app) = self.foreground.as_mut() {
            if app.startup_deadline.is_none() {
                match self.process.run_to_uikit_frame(
                    HOME_BUDGET,
                    timeout.min(Duration::from_millis(2)),
                    &mut io::sink(),
                    &mut io::sink(),
                    false,
                ) {
                    Ok(_) => (),
                    Err(error) if error.kind() == io::ErrorKind::TimedOut => (),
                    Err(error) => return Err(error),
                }
            }
            let capture = if app.process.is_imported_application() {
                Process::run_to_application_frame
            } else {
                Process::run_to_uikit_frame
            };
            let frame = capture(
                &mut app.process,
                GUEST_BUDGET,
                timeout,
                &mut io::sink(),
                &mut io::sink(),
                false,
            );
            match &frame {
                Ok(_) => {
                    if app.startup_deadline.take().is_some() {
                        self.process
                            .finish_workspace_launch(&mut app.process, true)?;
                    }
                }
                Err(error)
                    if error.kind() == io::ErrorKind::TimedOut
                        && app
                            .startup_deadline
                            .is_none_or(|deadline| Instant::now() < deadline) =>
                {
                    ()
                }
                Err(error) => {
                    #[cfg(target_os = "android")]
                    crate::jni::log_guest_error(&format!("workspace application: {error}"));
                    #[cfg(not(target_os = "android"))]
                    eprintln!("workspace application: {error}");
                    self.return_home()?;
                    return Ok(None);
                }
            }
            frame
        } else {
            let capture = match self.frames {
                FrameSource::UIKit => Process::run_to_uikit_frame,
                FrameSource::Display => Process::run_to_display_frame,
                FrameSource::Application => Process::run_to_application_frame,
            };
            capture(
                &mut self.process,
                self.budget,
                timeout,
                &mut io::sink(),
                &mut io::sink(),
                false,
            )
        };
        if self.foreground.is_none() {
            self.foreground = self
                .process
                .open_workspace_application(&mut io::stderr())?
                .map(|process| Foreground {
                    process,
                    startup_deadline: Some(Instant::now() + Duration::from_secs(25)),
                    snapshot: None,
                });
        }
        match output {
            Ok(frame) => {
                let screen = ScreenFrame {
                    width: frame.width,
                    height: frame.height,
                    argb: frame
                        .rgb
                        .as_chunks::<3>()
                        .0
                        .iter()
                        .map(|&[red, green, blue]| u32::from_be_bytes([255, red, green, blue]))
                        .collect(),
                };
                if rendering_app {
                    self.foreground.as_mut().unwrap().snapshot = Some(frame);
                }
                Ok(Some(screen))
            }
            Err(error) if error.kind() == io::ErrorKind::TimedOut => Ok(None),
            Err(error) => Err(error),
        }
    }
}
