use crate::bsd::{self, Files, EBADF, EFAULT, EINVAL, EIO, ENOENT, ENOSYS, ENOTSUP, MAX_IO};
use crate::events;
use crate::firmware::{Firmware, SharedCache, CAPABILITIES};
use crate::mach::{Mach, MessageResult};
use crate::macho::{word, FileType, Image};
use crate::process_info::ProcessInfo;
use crate::semaphore;
use crate::threads::{Action, Scheduler};
use crate::vm::Vm;
use pqcpu::cpu::{Cpu, Stop};
use pqcpu::mem::{Memory, PAGE_SIZE, PROT_R, PROT_W};
use pqcpu::{state_reg_write, REG_PC_INTERWORK};
use std::io::{self, Write};
use std::os::unix::ffi::OsStrExt;
use std::path::Path;
use std::time::Instant;

const STACK_TOP: u32 = 0x2fd00000;
const STACK_SIZE: u32 = 1024 * 1024;
const STACK_BASE: u32 = STACK_TOP - STACK_SIZE;
const MAX_SEGMENT_SIZE: u32 = 128 * 1024 * 1024;
const PID: u32 = 42;
const THREAD_QUANTUM: u64 = 250_000;
const UNMASKABLE_SIGNALS: u32 = (1 << (9 - 1)) | (1 << (17 - 1));
const WINDOW_SERVER: &[u8] = b"com.apple.CARenderServer";

enum Completion {
    Address,
    Exit(u8),
}

pub struct Process {
    cpu: Cpu,
    mach: Mach,
    files: Files,
    firmware: Option<Firmware>,
    cache: Option<(SharedCache, u32)>,
    scheduler: Scheduler,
    vm: Vm,
    info: ProcessInfo,
}

impl Process {
    pub fn load(image: &Image, args: &[&[u8]], environment: &[&[u8]]) -> io::Result<Self> {
        Self::prepare(image, None, args, environment)
    }

    pub fn load_from_firmware(
        firmware: Firmware,
        image: &Image,
        args: &[&[u8]],
        environment: &[&[u8]],
    ) -> io::Result<Self> {
        Self::prepare(image, Some(firmware), args, environment)
    }

    fn prepare(
        image: &Image,
        firmware: Option<Firmware>,
        args: &[&[u8]],
        environment: &[&[u8]],
    ) -> io::Result<Self> {
        if image.file_type != FileType::Executable {
            return Err(io::Error::new(
                io::ErrorKind::Unsupported,
                "expected an ARM executable",
            ));
        }
        let header = image.header_address()?;
        let mut cpu = Cpu::new();
        map_image(&mut cpu.mem, image)?;
        let (entry, stack_header) = if let Some(dyld_path) = &image.interpreter {
            let firmware = firmware
                .as_ref()
                .ok_or_else(|| io::Error::other("dynamic executable requires a firmware root"))?;
            let dyld = firmware.executable(Path::new(dyld_path))?;
            if dyld.file_type != FileType::DynamicLinker {
                return Err(io::Error::other("expected an ARM dynamic linker"));
            }
            map_commpage(&mut cpu.mem, firmware.commpage)?;
            map_image(&mut cpu.mem, &dyld)?;
            (dyld.entry, Some(header))
        } else {
            (image.entry, None)
        };
        let entry = entry.ok_or_else(|| io::Error::other("no ARM startup entry"))?;
        set_stack(&mut cpu, stack_header, args, environment)?;
        state_reg_write(&mut cpu.st, REG_PC_INTERWORK, u64::from(entry));
        let scheduler = Scheduler::new(cpu.st);
        let mut mach = Mach::new(
            firmware
                .as_ref()
                .is_some_and(|version| version.commpage == 0xffff1000),
        );
        let standalone = args
            .windows(2)
            .any(|pair| pair == [b"-RegisterForSystemEvents".as_slice(), b"YES"]);
        if let Some(firmware) = &firmware {
            let (mut services, prefix) = firmware.bootstrap(args[0]);
            if standalone {
                services.extend(
                    [
                        b"com.apple.CARenderServer".as_slice(),
                        b"com.apple.UIKit.statusbarserver",
                        b"PurpleSystemEventPort",
                    ]
                    .into_iter()
                    .map(<[u8]>::to_vec),
                );
            }
            mach.declare_services(services, prefix);
        }
        let mut files = Files::default();
        if let Some(firmware) = &firmware {
            if firmware.commpage == 0xffff1000
                && (args[0] == b"/System/Library/CoreServices/SpringBoard.app/SpringBoard"
                    || standalone)
            {
                files
                    .shared
                    .seed(CAPABILITIES, &firmware.board_capabilities()?)
                    .map_err(shared_error)?;
            }
        }
        Ok(Self {
            cpu,
            mach,
            files,
            firmware,
            cache: None,
            scheduler,
            vm: Vm::default(),
            info: ProcessInfo::new(PID, args[0]),
        })
    }

    pub fn seed_shared_memory(&mut self, name: &[u8], bytes: &[u8]) -> io::Result<()> {
        self.files.shared.seed(name, bytes).map_err(shared_error)
    }

    pub fn shared_memory_snapshot(&self, name: &[u8]) -> Option<Vec<u8>> {
        self.files.shared.snapshot(name)
    }

    pub fn run(
        &mut self,
        limit: u64,
        stdout: &mut dyn Write,
        stderr: &mut dyn Write,
        trace: bool,
        stop_at: Option<u32>,
    ) -> io::Result<u8> {
        match self.run_until(limit, stdout, stderr, trace, stop_at)? {
            Completion::Address => {
                writeln!(
                    stdout,
                    "reached executable entry {:#010x}",
                    self.cpu.st.r[15]
                )?;
                Ok(0)
            }
            Completion::Exit(status) => Ok(status),
        }
    }

    pub fn start_ios6_window_server(
        &mut self,
        entry: u32,
        limit: u64,
        stdout: &mut dyn Write,
        stderr: &mut dyn Write,
        trace: bool,
    ) -> io::Result<()> {
        let firmware = self
            .firmware
            .as_ref()
            .ok_or_else(|| io::Error::other("the window server requires firmware"))?;
        firmware.verify_ios6_window_server_cache()?;
        self.mach.declare_service(WINDOW_SERVER.to_vec());
        self.mach.declare_service(b"PurpleSystemAppPort".to_vec());
        self.mach
            .reserve_service_port(b"PurpleWorkspacePort")
            .ok_or_else(|| io::Error::other("cannot allocate a workspace port"))?;
        self.mach
            .reserve_service_port(b"com.apple.backboard.hid.services")
            .ok_or_else(|| io::Error::other("cannot allocate a HID port"))?;
        let start = self.cpu.executed;
        if !matches!(
            self.run_until(limit, stdout, stderr, trace, Some(entry))?,
            Completion::Address
        ) {
            return Err(io::Error::other(
                "guest exited before starting the window server",
            ));
        }
        if !matches!(self.cache, Some((_, 0x30000000))) {
            return Err(io::Error::other(
                "dyld did not map the iOS 6 window server at its expected address",
            ));
        }
        let address = self
            .vm
            .allocate(&mut self.cpu.mem, PAGE_SIZE, 3)
            .map_err(shared_error)?;
        // Run CARenderServerStart(), CARenderServerRegister(NULL), and [CAWindowServer server]
        // in the firmware. The addresses apply to the cache verified above.
        let instructions = [
            0x4b05u16, 0x4798, 0x2000, 0x4b05, 0x4798, 0x4805, 0x4905, 0x4b06, 0x4798,
        ];
        let mut trampoline: Vec<_> = instructions
            .into_iter()
            .chain([0xbf00; 3])
            .flat_map(u16::to_le_bytes)
            .collect();
        trampoline.extend(
            [
                0x3149d835u32,
                0x3149d841,
                0x397a1520,
                0x35201d04,
                0x351face4,
            ]
            .into_iter()
            .flat_map(u32::to_le_bytes),
        );
        if !self.cpu.mem.write_raw(address, &trampoline)
            || !self.cpu.mem.protect(address, u64::from(PAGE_SIZE), 5)
        {
            return Err(io::Error::other(
                "cannot install the iOS 6 window server entry stub",
            ));
        }
        let saved = self.cpu.st;
        state_reg_write(&mut self.cpu.st, REG_PC_INTERWORK, u64::from(address | 1));
        let end = address + instructions.len() as u32 * 2;
        let remaining = limit - (self.cpu.executed - start);
        if !matches!(
            self.run_until(remaining, stdout, stderr, trace, Some(end))?,
            Completion::Address
        ) || self.cpu.st.r[0] == 0
            || !self.mach.service_is_active(WINDOW_SERVER)
        {
            return Err(io::Error::other(
                "iOS 6 QuartzCore did not start its window server",
            ));
        }
        self.cpu.st = saved;
        state_reg_write(&mut self.cpu.st, REG_PC_INTERWORK, u64::from(entry));
        self.vm
            .deallocate(&mut self.cpu.mem, address, PAGE_SIZE)
            .map_err(shared_error)?;
        writeln!(
            stderr,
            "started the original iOS 6 QuartzCore window server"
        )
    }

    fn run_until(
        &mut self,
        limit: u64,
        stdout: &mut dyn Write,
        stderr: &mut dyn Write,
        trace: bool,
        stop_at: Option<u32>,
    ) -> io::Result<Completion> {
        let start = self.cpu.executed;
        loop {
            self.resume_waiters();
            let remaining = limit - (self.cpu.executed - start);
            let quantum = if self.scheduler.has_runnable() || self.next_deadline().is_some() {
                remaining.min(THREAD_QUANTUM)
            } else {
                remaining
            };
            let stop = self
                .cpu
                .run(quantum, stop_at.map_or(u32::MAX, |entry| entry & !1));
            if stop == Stop::Until {
                return Ok(Completion::Address);
            }
            if stop == Stop::Count && quantum < remaining {
                self.resume_waiters();
                self.switch_thread(Action::Yield)?;
                continue;
            }
            if stop != Stop::Svc {
                let pc = self.cpu.st.r[15];
                return Err(match stop {
                    Stop::Count => {
                        io::Error::other(format!("instruction limit reached at {pc:#010x}"))
                    }
                    Stop::Fault => io::Error::other(format!(
                        "guest fault at {pc:#010x}: {:?}",
                        self.cpu.last_fault
                    )),
                    _ => io::Error::other(format!("unexpected CPU stop {stop:?} at {pc:#010x}")),
                });
            }
            self.check_svc()?;
            let registers = self.cpu.st.r;
            if trace {
                let pc = registers[15] - if self.cpu.st.thumb { 2 } else { 4 };
                writeln!(
                    stderr,
                    "[guest] {pc:#010x} svc {} args={:x?}",
                    registers[12] as i32,
                    &registers[..7]
                )?;
                if registers[12] as i32 == -31 && registers[1] & 1 != 0 && registers[2] >= 24 {
                    let mut header = [0; 24];
                    if self.cpu.mem.read_raw(registers[0], &mut header) {
                        writeln!(
                            stderr,
                            "[guest] Mach send id={} remote={:#x} local={:#x} bits={:#x}",
                            word(&header, 20),
                            word(&header, 8),
                            word(&header, 12),
                            word(&header, 0)
                        )?;
                    }
                }
            }
            if registers[12] == 0x80000000 {
                match registers[3] {
                    0 => {
                        let start = u64::from(registers[0]);
                        let length = u64::from(registers[1]);
                        if length != 0 && start + length <= 1 << 32 {
                            self.cpu.mem.invalidate_range(registers[0], length);
                        }
                    }
                    1 => {} // Guest and host memory are already coherent.
                    2 => self.cpu.st.tls_ro = registers[0],
                    operation => {
                        return Err(io::Error::other(format!(
                            "unimplemented ARM platform call {operation}"
                        )))
                    }
                }
                self.cpu.st.r[0] = 0;
                continue;
            }
            let number = registers[12] as i32;
            if number == -3 {
                let nanoseconds = self.mach.monotonic_ticks();
                self.cpu.st.r[0] = nanoseconds as u32;
                self.cpu.st.r[1] = (nanoseconds >> 32) as u32;
                continue;
            }
            if number < 0 {
                let (result, action) = if matches!(number, -60 | -59) {
                    if self.scheduler.has_runnable() {
                        (1, Action::Yield)
                    } else {
                        (0, Action::Continue)
                    }
                } else if (-39..=-33).contains(&number) {
                    semaphore::mach_call(
                        &mut self.mach,
                        &mut self.scheduler,
                        number,
                        registers[..4].try_into().unwrap(),
                    )
                } else if number == -31 {
                    match self.mach.message(
                        registers[..6].try_into().unwrap(),
                        &mut self.cpu.mem,
                        &mut self.vm,
                    ) {
                        MessageResult::Complete(status) => (status, Action::Continue),
                        MessageResult::Pending(wait) => (0, Action::WaitMach(wait)),
                    }
                } else {
                    let result = self
                        .mach
                        .trap(
                            number,
                            &registers,
                            &mut self.cpu.mem,
                            self.scheduler.current.port,
                            &mut self.vm,
                        )
                        .ok_or_else(|| {
                            io::Error::other(format!(
                                "unimplemented Mach trap {number} at {:#010x}",
                                registers[15]
                            ))
                        })?;
                    (result, Action::Continue)
                };
                self.cpu.st.r[0] = result;
                if trace {
                    writeln!(
                        stderr,
                        "[guest] Mach {number} result={:#x}",
                        self.cpu.st.r[0]
                    )?;
                }
                if action != Action::Continue && !self.switch_thread(action)? {
                    return Err(io::Error::other("no runnable guest thread after Mach trap"));
                }
                continue;
            }
            let (number, args) = if number == 0 {
                (registers[0], &registers[1..7])
            } else {
                (number as u32, &registers[..7])
            };
            let mut action = Action::Continue;
            let result = match number {
                1 if stop_at.is_some() => {
                    return Err(io::Error::other("guest exited before reaching its entry"))
                }
                1 => return Ok(Completion::Exit(args[0] as u8)),
                3 | 396 => self
                    .files
                    .read(&mut self.cpu.mem, args[0], args[1], args[2]),
                4 | 121 | 397 | 412 => {
                    self.write_console(args, matches!(number, 121 | 412), stdout, stderr)
                }
                5 | 398 => self
                    .files
                    .open(&self.cpu.mem, self.firmware.as_ref(), args[0], args[1]),
                6 | 399 => self.files.close(args[0]),
                20 => Ok(PID),
                24 | 25 | 43 | 47 => Ok(501), // Guest mobile user and group.
                33 => bsd::access(&self.cpu.mem, self.firmware.as_ref(), args[0], args[1]),
                48 | 329 => self.sigprocmask(args[0], args[1], args[2]),
                54 => self.files.ioctl(args[0]),
                58 => bsd::readlink(
                    &mut self.cpu.mem,
                    self.firmware.as_ref(),
                    args[0],
                    args[1],
                    args[2],
                ),
                73 => self.vm.deallocate(&mut self.cpu.mem, args[0], args[1]),
                74 => self
                    .vm
                    .protect(&mut self.cpu.mem, args[0], args[1], args[2]),
                75 => {
                    if matches!(args[2], 1 | 5) {
                        Ok(0)
                    } else {
                        Err(EINVAL)
                    }
                }
                116 => self.gettimeofday(args[0], args[1]),
                131 => self.files.flock(args[0], args[1]).map(|ticket| {
                    if let Some(ticket) = ticket {
                        action = Action::WaitLock(ticket);
                    }
                    0
                }),
                194 => bsd::getrlimit(&mut self.cpu.mem, args[0], args[1], STACK_SIZE),
                196 | 344 => self.files.getdirentries(
                    &mut self.cpu.mem,
                    args[..4].try_into().unwrap(),
                    number == 344,
                ),
                197 if matches!(args[3], 0x1001 | 0x1002 | 0x1012 | 0x1802) => {
                    self.vm.map_anonymous(
                        &mut self.cpu.mem,
                        args[0],
                        args[1],
                        args[2],
                        args[3] & 0x10 != 0,
                    )
                }
                197 => match args.try_into() {
                    Ok(args) => self.files.mmap_file(&mut self.cpu.mem, &mut self.vm, args),
                    Err(_) => Err(EINVAL),
                },
                199 => {
                    let offset = u64::from(args[1]) | (u64::from(args[2]) << 32);
                    self.files
                        .seek(args[0], offset as i64, args[3])
                        .map(|position| {
                            self.cpu.st.r[1] = (position >> 32) as u32;
                            position as u32
                        })
                }
                201 => self
                    .files
                    .ftruncate(args[0], u64::from(args[1]) | (u64::from(args[2]) << 32)),
                202 => bsd::sysctl(
                    &mut self.cpu.mem,
                    self.firmware.as_ref(),
                    STACK_TOP,
                    args[..6].try_into().unwrap(),
                ),
                220 => bsd::getattrlist(
                    &mut self.cpu.mem,
                    self.firmware.as_ref(),
                    args[..5].try_into().unwrap(),
                ),
                286 => Err(3), // ESRCH: this thread has no identity override.
                266 => self.files.shm_open(&self.cpu.mem, args[0], args[1]),
                267 => bsd::guest_path(&self.cpu.mem, args[0])
                    .and_then(|name| self.files.shared.unlink(name.as_os_str().as_bytes())),
                294 => self.shared_region(args[0])?,
                301 | 302 => self
                    .scheduler
                    .psynch_mutex(number == 301, args[0], args[1], args[2], args[5])
                    .map(|(result, next)| {
                        action = next;
                        result
                    }),
                303..=305 | 312 => match args.try_into() {
                    Ok(args) => self
                        .scheduler
                        .psynch_condition(number, args, &self.cpu.mem, registers[13])
                        .map(|(result, next)| {
                            action = next;
                            result
                        }),
                    Err(_) => Err(EINVAL),
                },
                327 => Ok(0), // Credential changes are not exposed to the guest.
                334 | 423 => match args.try_into() {
                    Ok(args) => {
                        semaphore::bsd_call(&mut self.mach, &mut self.scheduler, args).map(|next| {
                            action = next;
                            0
                        })
                    }
                    Err(_) => Err(EINVAL),
                },
                336 => match args.try_into() {
                    Ok(args) => self.info.call(
                        &mut self.cpu.mem,
                        &mut self.scheduler.current,
                        self.files.count(),
                        args,
                    ),
                    Err(_) => Err(EINVAL),
                },
                338 | 340 => bsd::stat64(
                    &mut self.cpu.mem,
                    self.firmware.as_ref(),
                    args[0],
                    args[1],
                    number == 338,
                ),
                339 => self.files.stat64(&mut self.cpu.mem, args[0], args[1]),
                345 => bsd::statfs64(&mut self.cpu.mem, self.firmware.as_ref(), args[0], args[1]),
                346 => self.files.statfs64(&mut self.cpu.mem, args[0], args[1]),
                357 => bsd::get_audit_address(&mut self.cpu.mem, args[0], args[1]),
                360 => self
                    .scheduler
                    .create_thread(
                        &mut self.cpu,
                        &mut self.vm,
                        &mut self.mach,
                        args[..5].try_into().unwrap(),
                    )
                    .inspect(|_| action = Action::Yield),
                361 => self
                    .terminate_thread(args[..4].try_into().unwrap())
                    .inspect(|_| action = Action::Terminate),
                362 => self.files.kqueue(),
                363 | 369 => {
                    let wide = number == 369;
                    let timeout_index = if wide { 6 } else { 5 };
                    let timeout = args.get(timeout_index).copied().ok_or(EINVAL);
                    timeout
                        .and_then(|timeout| {
                            self.files.kevent(
                                &mut self.cpu.mem,
                                &mut self.mach,
                                args[0],
                                [args[1], args[2], args[3], args[4], timeout],
                                wide,
                            )
                        })
                        .map(|result| match result {
                            events::Outcome::Ready(count) => count,
                            events::Outcome::Wait(wait) => {
                                action = Action::WaitEvents(wait);
                                0
                            }
                        })
                }
                366 => self.scheduler.register(args[0], args[1], args[2]),
                367 => self.scheduler.open_workqueue(),
                368 => self
                    .scheduler
                    .workqueue_operation(args[0], args[1], args[2], args[3])
                    .map(|next| {
                        action = next;
                        0
                    }),
                372 => {
                    self.cpu.st.r[1] = 0;
                    Ok(self.scheduler.current.id)
                }
                381 => bsd::guest_path(&self.cpu.mem, args[0]).and(Err(ENOSYS)),
                428 => Ok(0), // The guest has no audit session.
                _ => {
                    let pc = self.cpu.st.r[15];
                    return Err(io::Error::other(format!(
                        "unimplemented BSD syscall {number} at {pc:#010x}"
                    )));
                }
            };
            self.cpu.st.c = result.is_err();
            self.cpu.st.r[0] = result.unwrap_or_else(|error| error);
            if trace {
                writeln!(
                    stderr,
                    "[guest] BSD {number} result={:#x}, carry={}",
                    self.cpu.st.r[0], self.cpu.st.c
                )?;
            }
            if action != Action::Continue && !self.switch_thread(action)? {
                if action == Action::Terminate && !self.scheduler.has_waiters() && stop_at.is_none()
                {
                    return Ok(Completion::Exit(0));
                }
                return Err(io::Error::other("no runnable guest thread"));
            }
        }
    }

    fn switch_thread(&mut self, action: Action) -> io::Result<bool> {
        let error = |error| {
            io::Error::other(format!(
                "cannot schedule guest thread: Darwin errno {error}"
            ))
        };
        if self
            .scheduler
            .switch(action, &mut self.cpu, &mut self.vm, &mut self.mach)
            .map_err(error)?
        {
            return Ok(true);
        }
        loop {
            self.resume_waiters();
            if self
                .scheduler
                .dispatch(&mut self.cpu, &mut self.vm, &mut self.mach)
                .map_err(error)?
            {
                return Ok(true);
            }
            let Some(deadline) = self.next_deadline() else {
                return Ok(false);
            };
            std::thread::sleep(deadline.saturating_duration_since(Instant::now()));
        }
    }

    fn next_deadline(&self) -> Option<Instant> {
        self.scheduler
            .earliest_deadline()
            .into_iter()
            .chain(self.mach.timer_deadline())
            .min()
    }

    fn resume_waiters(&mut self) {
        self.mach.expire_timers();
        self.scheduler
            .resume_mach(&mut self.mach, &mut self.cpu.mem);
        self.scheduler.resume_semaphores(&self.mach);
        self.scheduler.resume_file_locks(&mut self.files);
        self.scheduler.resume_conditions();
        self.scheduler
            .resume_events(&mut self.files, &mut self.cpu.mem, &mut self.mach);
    }

    fn terminate_thread(
        &mut self,
        [address, length, port, semaphore]: [u32; 4],
    ) -> Result<u32, u32> {
        if address != 0 && length != 0 {
            self.vm.deallocate(&mut self.cpu.mem, address, length)?;
        }
        if semaphore != 0 {
            semaphore::signal(&mut self.mach, &mut self.scheduler, semaphore, None, false);
        }
        if port != 0 {
            self.mach.release_thread_send(port);
        }
        Ok(0)
    }

    fn gettimeofday(&mut self, timeval: u32, timezone: u32) -> Result<u32, u32> {
        if timezone != 0 && !self.cpu.mem.write_raw(timezone, &[0; 8]) {
            return Err(EFAULT);
        }
        if timeval == 0 {
            return Ok(0);
        }
        let time = semaphore::wall_time();
        self.cpu.st.r[1] = time.subsec_micros();
        Ok(time.as_secs() as u32)
    }

    fn shared_region(&mut self, output: u32) -> io::Result<Result<u32, u32>> {
        let Some(firmware) = &self.firmware else {
            return Ok(Err(ENOENT));
        };
        if self.cache.is_none() {
            let mut cache = firmware.shared_cache()?;
            let base = cache.map(&mut self.cpu.mem)?;
            self.cache = Some((cache, base));
        }
        let (_, base) = self.cache.as_ref().unwrap();
        Ok(
            if self
                .cpu
                .mem
                .write_raw(output, &u64::from(*base).to_le_bytes())
            {
                Ok(0)
            } else {
                Err(EFAULT)
            },
        )
    }

    fn sigprocmask(&mut self, operation: u32, input: u32, output: u32) -> Result<u32, u32> {
        if output != 0
            && !self
                .cpu
                .mem
                .write_raw(output, &self.scheduler.current.signal_mask.to_le_bytes())
        {
            return Err(EFAULT);
        }
        if input != 0 {
            let mut bytes = [0; 4];
            if !self.cpu.mem.read_raw(input, &mut bytes) {
                return Err(EFAULT);
            }
            let mask = u32::from_le_bytes(bytes);
            let saved = &mut self.scheduler.current.signal_mask;
            *saved = match operation {
                1 => *saved | mask,
                2 => *saved & !mask,
                3 => mask,
                _ => return Err(EINVAL),
            } & !UNMASKABLE_SIGNALS;
        }
        Ok(0)
    }

    fn check_svc(&self) -> io::Result<()> {
        let instruction: &[u8] = if self.cpu.st.thumb {
            &[0x80, 0xdf]
        } else {
            &[0x80, 0, 0, 0xef]
        };
        let pc = self.cpu.st.r[15].wrapping_sub(instruction.len() as u32);
        let mut actual = [0; 4];
        let received = &mut actual[..instruction.len()];
        if !self.cpu.mem.read_raw(pc, received) || received != instruction {
            return Err(io::Error::other(format!(
                "unsupported supervisor call at {pc:#010x}"
            )));
        }
        Ok(())
    }

    fn write_console(
        &self,
        args: &[u32],
        vectored: bool,
        stdout: &mut dyn Write,
        stderr: &mut dyn Write,
    ) -> Result<u32, u32> {
        let descriptor = args[0];
        if !matches!(descriptor, 1 | 2) {
            return Err(if self.files.is_shared(descriptor) {
                ENOTSUP
            } else {
                EBADF
            });
        }
        let (pointer, count) = (args[1], args[2]);
        let mut bytes = Vec::new();
        if vectored {
            if !(1..=1024).contains(&count) {
                return Err(EINVAL);
            }
            let mut vectors = vec![0; count as usize * 8];
            if !self.cpu.mem.read_raw(pointer, &mut vectors) {
                return Err(EFAULT);
            }
            for vector in vectors.as_chunks::<8>().0 {
                let start = bytes.len();
                let total = start + word(vector, 4) as usize;
                if total > MAX_IO as usize {
                    return Err(EINVAL);
                }
                bytes.resize(total, 0);
                if !self.cpu.mem.read_raw(word(vector, 0), &mut bytes[start..]) {
                    return Err(EFAULT);
                }
            }
        } else {
            if count > MAX_IO {
                return Err(EINVAL);
            }
            bytes.resize(count as usize, 0);
            if !self.cpu.mem.read_raw(pointer, &mut bytes) {
                return Err(EFAULT);
            }
        }
        let written = if descriptor == 1 {
            stdout.write(&bytes)
        } else {
            stderr.write(&bytes)
        };
        written.map(|written| written as u32).map_err(|_| EIO)
    }
}

fn shared_error(errno: u32) -> io::Error {
    io::Error::other(format!(
        "guest shared memory failed with Darwin errno {errno}"
    ))
}

fn map_image(memory: &mut Memory, image: &Image) -> io::Result<()> {
    for segment in &image.segments {
        if !segment.address.is_multiple_of(PAGE_SIZE) || segment.size > MAX_SEGMENT_SIZE {
            return Err(io::Error::other(format!(
                "unsupported segment layout for {}",
                segment.name
            )));
        }
        let size = u64::from(segment.size.next_multiple_of(PAGE_SIZE));
        if !memory.map(segment.address, size, segment.protection & 7)
            || !memory.write_raw(segment.address, image.segment_bytes(segment))
        {
            return Err(io::Error::other(format!(
                "cannot map segment {} at {:#010x}",
                segment.name, segment.address
            )));
        }
    }
    Ok(())
}

fn map_commpage(memory: &mut Memory, address: u32) -> io::Result<()> {
    if !memory.map(address, u64::from(PAGE_SIZE), PROT_R as u32) {
        return Err(io::Error::other("cannot map guest commpage"));
    }
    if address == 0xffff1000 {
        let cpu_capabilities = (1u32 << 16) | (1 << 15);
        memory.write_raw(address + 0x20, &cpu_capabilities.to_le_bytes());
        memory.write_raw(address + 0x34, &[1, 1, 1]);
    }
    Ok(())
}

fn set_stack(
    cpu: &mut Cpu,
    header: Option<u32>,
    args: &[&[u8]],
    environment: &[&[u8]],
) -> io::Result<()> {
    if args.is_empty() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "guest argv needs the executable path",
        ));
    }
    if !cpu
        .mem
        .map(STACK_BASE, u64::from(STACK_SIZE), (PROT_R | PROT_W) as u32)
    {
        return Err(io::Error::other("cannot map guest stack"));
    }
    let mut cursor = STACK_TOP;
    let arg_pointers = stack_strings(cpu, &mut cursor, args)?;
    let env_pointers = stack_strings(cpu, &mut cursor, environment)?;
    let mut vector = Vec::new();
    // After envp comes the Darwin apple vector, whose first entry denotes the executable path.
    for word in header
        .into_iter()
        .chain([arg_pointers.len() as u32])
        .chain(arg_pointers.iter().copied())
        .chain([0])
        .chain(env_pointers)
        .chain([0, arg_pointers[0], 0])
    {
        vector.extend(word.to_le_bytes());
    }
    cursor = (cursor - vector.len() as u32) & !15;
    if cursor < STACK_BASE || !cpu.mem.write_raw(cursor, &vector) {
        return Err(io::Error::other(
            "initial vectors do not fit the guest stack",
        ));
    }
    cpu.st.r[13] = cursor;
    Ok(())
}

fn stack_strings(cpu: &mut Cpu, cursor: &mut u32, values: &[&[u8]]) -> io::Result<Vec<u32>> {
    let mut pointers = Vec::new();
    for value in values {
        if value.contains(&0) || value.len() >= (*cursor - STACK_BASE) as usize {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "invalid guest stack string",
            ));
        }
        *cursor -= value.len() as u32 + 1;
        // Fresh stack pages are zero-filled, including the terminator after every string.
        if !cpu.mem.write_raw(*cursor, value) {
            return Err(io::Error::other("cannot write guest stack string"));
        }
        pointers.push(*cursor);
    }
    Ok(pointers)
}
