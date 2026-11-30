use crate::bsd::{self, Files, EBADF, EFAULT, EINVAL, EIO, ENOENT, MAX_IO};
use crate::firmware::{Firmware, SharedCache};
use crate::mach::Mach;
use crate::macho::{FileType, Image};
use pqcpu::cpu::{Cpu, Stop};
use pqcpu::mem::{Memory, PAGE_SIZE, PROT_R, PROT_W};
use pqcpu::{state_reg_write, REG_PC_INTERWORK};
use std::io::{self, Write};
use std::path::Path;
use std::time::Instant;

const STACK_TOP: u32 = 0x2fd00000;
const STACK_SIZE: u32 = 1024 * 1024;
const STACK_BASE: u32 = STACK_TOP - STACK_SIZE;
const MAX_SEGMENT_SIZE: u32 = 128 * 1024 * 1024;
const PID: u32 = 42;
const UNMASKABLE_SIGNALS: u32 = (1 << (9 - 1)) | (1 << (17 - 1));

pub struct Process {
    cpu: Cpu,
    mach: Mach,
    files: Files,
    started: Instant,
    firmware: Option<Firmware>,
    cache: Option<(SharedCache, u32)>,
    signal_mask: u32,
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
        Ok(Self {
            cpu,
            mach: Mach::new(),
            files: Files::default(),
            started: Instant::now(),
            firmware,
            cache: None,
            signal_mask: 0,
        })
    }

    pub fn run(
        &mut self,
        limit: u64,
        stdout: &mut dyn Write,
        stderr: &mut dyn Write,
        trace: bool,
    ) -> io::Result<u8> {
        let start = self.cpu.executed;
        loop {
            let remaining = limit - (self.cpu.executed - start);
            let stop = self.cpu.run(remaining, u32::MAX);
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
                let nanoseconds = self.started.elapsed().as_nanos() as u64;
                self.cpu.st.r[0] = nanoseconds as u32;
                self.cpu.st.r[1] = (nanoseconds >> 32) as u32;
                continue;
            }
            if number < 0 {
                self.cpu.st.r[0] = self
                    .mach
                    .trap(number, &registers, &mut self.cpu.mem)
                    .ok_or_else(|| {
                        io::Error::other(format!(
                            "unimplemented Mach trap {number} at {:#010x}",
                            registers[15]
                        ))
                    })?;
                if trace {
                    writeln!(
                        stderr,
                        "[guest] Mach {number} result={:#x}",
                        self.cpu.st.r[0]
                    )?;
                }
                continue;
            }
            let (number, args) = if number == 0 {
                (registers[0], &registers[1..7])
            } else {
                (number as u32, &registers[..7])
            };
            let result = match number {
                1 => return Ok(args[0] as u8),
                3 | 396 => self
                    .files
                    .read(&mut self.cpu.mem, args[0], args[1], args[2]),
                4 | 397 => self.write_console(args, stdout, stderr),
                5 | 398 => self
                    .files
                    .open(&self.cpu.mem, self.firmware.as_ref(), args[0], args[1]),
                6 | 399 => self.files.close(args[0]),
                20 => Ok(PID),
                24 | 25 | 43 | 47 => Ok(501), // Guest mobile user and group.
                48 | 329 => self.sigprocmask(args[0], args[1], args[2]),
                202 => bsd::sysctl(
                    &mut self.cpu.mem,
                    self.firmware.as_ref(),
                    STACK_TOP,
                    args[..6].try_into().unwrap(),
                ),
                294 => self.shared_region(args[0])?,
                327 => Ok(0), // Credential changes are not exposed to the guest.
                338 => bsd::stat64(&mut self.cpu.mem, self.firmware.as_ref(), args[0], args[1]),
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
        }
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
                .write_raw(output, &self.signal_mask.to_le_bytes())
        {
            return Err(EFAULT);
        }
        if input != 0 {
            let mut bytes = [0; 4];
            if !self.cpu.mem.read_raw(input, &mut bytes) {
                return Err(EFAULT);
            }
            let mask = u32::from_le_bytes(bytes);
            self.signal_mask = match operation {
                1 => self.signal_mask | mask,
                2 => self.signal_mask & !mask,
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
        stdout: &mut dyn Write,
        stderr: &mut dyn Write,
    ) -> Result<u32, u32> {
        let descriptor = args[0];
        if !matches!(descriptor, 1 | 2) {
            return Err(EBADF);
        }
        let count = args[2];
        if count == 0 {
            return Ok(0);
        }
        if count > MAX_IO {
            return Err(EINVAL);
        }
        let mut bytes = vec![0; count as usize];
        if !self.cpu.mem.read_raw(args[1], &mut bytes) {
            return Err(EFAULT);
        }
        let written = if descriptor == 1 {
            stdout.write(&bytes)
        } else {
            stderr.write(&bytes)
        };
        written.map(|written| written as u32).map_err(|_| EIO)
    }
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
