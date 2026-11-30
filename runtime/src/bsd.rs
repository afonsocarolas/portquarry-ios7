use crate::Firmware;
use pqcpu::mem::{Memory, PAGE_SIZE};
use std::collections::HashMap;
use std::ffi::OsStr;
use std::fs::File;
use std::io::{self, Read};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

pub(crate) const EBADF: u32 = 9;
pub(crate) const EFAULT: u32 = 14;
pub(crate) const EINVAL: u32 = 22;
pub(crate) const EIO: u32 = 5;
pub(crate) const ENOENT: u32 = 2;
pub(crate) const MAX_IO: u32 = 1024 * 1024;
const FD_LIMIT: u32 = 256;
const EMFILE: u32 = 24;

type BsdResult = Result<u32, u32>;

#[derive(Default)]
pub(crate) struct Files {
    descriptors: HashMap<u32, File>,
}

impl Files {
    pub(crate) fn open(
        &mut self,
        memory: &Memory,
        firmware: Option<&Firmware>,
        pointer: u32,
        flags: u32,
    ) -> BsdResult {
        let name = guest_path(memory, pointer)?;
        let descriptor = (3..FD_LIMIT)
            .find(|fd| !self.descriptors.contains_key(fd))
            .ok_or(EMFILE)?;
        let path = match name.as_os_str().as_bytes() {
            b"/dev/random" | b"/dev/urandom" => PathBuf::from("/dev/urandom"),
            b"/dev/null" => name,
            _ => firmware.ok_or(ENOENT)?.resolve(&name).map_err(errno)?,
        };
        if flags & 0xe0b != 0 {
            return Err(30); // EROFS, until a guest writable data volume is attached.
        }
        let file = File::open(path).map_err(errno)?;
        self.descriptors.insert(descriptor, file);
        Ok(descriptor)
    }

    pub(crate) fn read(
        &mut self,
        memory: &mut Memory,
        descriptor: u32,
        pointer: u32,
        count: u32,
    ) -> BsdResult {
        let file = self.descriptors.get_mut(&descriptor).ok_or(EBADF)?;
        let mut bytes = vec![0; count.min(MAX_IO) as usize];
        let count = file.read(&mut bytes).map_err(errno)?;
        if !memory.write_raw(pointer, &bytes[..count]) {
            return Err(EFAULT);
        }
        Ok(count as u32)
    }

    pub(crate) fn close(&mut self, descriptor: u32) -> BsdResult {
        self.descriptors.remove(&descriptor).map(|_| 0).ok_or(EBADF)
    }
}

pub(crate) fn guest_path(memory: &Memory, address: u32) -> Result<PathBuf, u32> {
    let mut bytes = Vec::new();
    for index in 0..1024 {
        let mut byte = [0];
        let pointer = address.checked_add(index).ok_or(EFAULT)?;
        if !memory.read_raw(pointer, &mut byte) {
            return Err(EFAULT);
        }
        if byte[0] == 0 {
            return Ok(PathBuf::from(Path::new(OsStr::from_bytes(&bytes))));
        }
        bytes.push(byte[0]);
    }
    Err(63) // ENAMETOOLONG
}

pub(crate) fn errno(error: io::Error) -> u32 {
    // Translate the host result to Darwin errno values at the syscall boundary.
    match error.kind() {
        io::ErrorKind::NotFound => ENOENT,
        io::ErrorKind::PermissionDenied => 13,
        io::ErrorKind::InvalidInput => EINVAL,
        io::ErrorKind::NotADirectory => 20,
        io::ErrorKind::IsADirectory => 21,
        io::ErrorKind::Interrupted => 4,
        io::ErrorKind::WouldBlock => 35,
        _ => EIO,
    }
}

pub(crate) fn stat64(
    memory: &mut Memory,
    firmware: Option<&Firmware>,
    path: u32,
    output: u32,
) -> BsdResult {
    let name = guest_path(memory, path)?;
    let path = firmware.ok_or(ENOENT)?.resolve(&name).map_err(errno)?;
    let info = path.metadata().map_err(errno)?;
    let mut bytes = [0; 108];
    bytes[0..4].copy_from_slice(&(info.dev() as u32).to_le_bytes());
    bytes[4..6].copy_from_slice(&(info.mode() as u16).to_le_bytes());
    bytes[6..8].copy_from_slice(&(info.nlink() as u16).to_le_bytes());
    bytes[8..16].copy_from_slice(&info.ino().to_le_bytes());
    bytes[16..20].copy_from_slice(&info.uid().to_le_bytes());
    bytes[20..24].copy_from_slice(&info.gid().to_le_bytes());
    bytes[24..28].copy_from_slice(&(info.rdev() as u32).to_le_bytes());
    let creation = info
        .created()
        .ok()
        .and_then(|time| time.duration_since(UNIX_EPOCH).ok())
        .map_or((0, 0), |time| {
            (time.as_secs() as i64, i64::from(time.subsec_nanos()))
        });
    let times = [
        (info.atime(), info.atime_nsec()),
        (info.mtime(), info.mtime_nsec()),
        (info.ctime(), info.ctime_nsec()),
        creation,
    ];
    for (slot, (sec, nanos)) in bytes[28..60].as_chunks_mut::<8>().0.iter_mut().zip(times) {
        slot[..4].copy_from_slice(&(sec as u32).to_le_bytes());
        slot[4..].copy_from_slice(&(nanos as u32).to_le_bytes());
    }
    bytes[60..68].copy_from_slice(&info.size().to_le_bytes());
    bytes[68..76].copy_from_slice(&info.blocks().to_le_bytes());
    bytes[76..80].copy_from_slice(&(info.blksize() as u32).to_le_bytes());
    // The read-only firmware view does not expose host file flags or inode generations.
    if !memory.write_raw(output, &bytes) {
        return Err(EFAULT);
    }
    Ok(0)
}

pub(crate) fn sysctl(
    memory: &mut Memory,
    firmware: Option<&Firmware>,
    stack_top: u32,
    [name, count, output, size, new, new_size]: [u32; 6],
) -> BsdResult {
    if !(1..=16).contains(&count) || size == 0 {
        return Err(EINVAL);
    }
    let mut mib = [0; 64];
    let mib = &mut mib[..count as usize * 4];
    if !memory.read_raw(name, mib) {
        return Err(EFAULT);
    }
    let fd_limit = FD_LIMIT.to_le_bytes();
    let stack_top = stack_top.to_le_bytes();
    let one = 1u32.to_le_bytes();
    let page = PAGE_SIZE.to_le_bytes();
    let memory_size = (512u64 * 1024 * 1024).to_le_bytes();
    let build = firmware.map_or(b"9A334\0".as_slice(), |firmware| firmware.build);
    let darwin = firmware.map_or(b"11.0.0\0".as_slice(), |firmware| firmware.darwin);
    let values: [(u32, u32, &[u8], &[u8]); 12] = [
        (1, 1, b"kern.ostype", b"Darwin\0"),
        (1, 2, b"kern.osrelease", darwin),
        (1, 10, b"kern.hostname", b"portquarry\0"),
        (1, 29, b"kern.maxfilesperproc", &fd_limit),
        (1, 35, b"kern.usrstack", &stack_top),
        (1, 65, b"kern.osversion", build),
        (6, 1, b"hw.machine", b"iPhone3,1\0"),
        (6, 2, b"hw.model", b"N90AP\0"),
        (6, 3, b"hw.ncpu", &one),
        (6, 7, b"hw.pagesize", &page),
        (6, 24, b"hw.memsize", &memory_size),
        (6, 25, b"hw.availcpu", &one),
    ];
    let mut oid = [0; 8];
    let value: &[u8] =
        if count == 2 && crate::macho::word(mib, 0) == 0 && crate::macho::word(mib, 4) == 3 {
            if new == 0 || !(1..=128).contains(&new_size) {
                return Err(EINVAL);
            }
            let mut bytes = [0; 128];
            let key = &mut bytes[..new_size as usize];
            if !memory.read_raw(new, key) {
                return Err(EFAULT);
            }
            let key = key.strip_suffix(&[0]).unwrap_or(key);
            let (group, number, _, _) = values
                .iter()
                .find(|(_, _, name, _)| *name == key)
                .ok_or(ENOENT)?;
            oid[..4].copy_from_slice(&group.to_le_bytes());
            oid[4..].copy_from_slice(&number.to_le_bytes());
            &oid
        } else {
            if new != 0 || new_size != 0 {
                return Err(1); // EPERM
            }
            if count != 2 {
                return Err(ENOENT);
            }
            let group = crate::macho::word(mib, 0);
            let number = crate::macho::word(mib, 4);
            values
                .iter()
                .find(|(a, b, _, _)| *a == group && *b == number)
                .ok_or(ENOENT)?
                .3
        };
    if output != 0 {
        let mut capacity = [0; 4];
        if !memory.read_raw(size, &mut capacity) {
            return Err(EFAULT);
        }
        if (u32::from_le_bytes(capacity) as usize) < value.len() {
            return Err(12); // ENOMEM
        }
        if !memory.write_raw(output, value) {
            return Err(EFAULT);
        }
    }
    if !memory.write_raw(size, &(value.len() as u32).to_le_bytes()) {
        return Err(EFAULT);
    }
    Ok(0)
}
