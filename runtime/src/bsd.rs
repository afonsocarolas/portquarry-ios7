use crate::events::{self, EventWait};
use crate::Firmware;
use pqcpu::mem::{Memory, PAGE_SIZE};
use std::collections::HashMap;
use std::ffi::{CString, OsStr};
use std::fs::File;
use std::io::{self, Read};
use std::mem::MaybeUninit;
use std::os::fd::AsRawFd;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

pub(crate) const EBADF: u32 = 9;
pub(crate) const EFAULT: u32 = 14;
pub(crate) const EINVAL: u32 = 22;
pub(crate) const EIO: u32 = 5;
pub(crate) const ENOENT: u32 = 2;
pub(crate) const ENOMEM: u32 = 12;
pub(crate) const ENOTSUP: u32 = 45;
pub(crate) const ENOSYS: u32 = 78;
pub(crate) const ETIMEDOUT: u32 = 60;
pub(crate) const MAX_IO: u32 = 1024 * 1024;
const FD_LIMIT: u32 = 256;
const EMFILE: u32 = 24;
const ENOTDIR: u32 = 20;

type BsdResult = Result<u32, u32>;

#[derive(Default)]
pub(crate) struct Files {
    descriptors: HashMap<u32, Descriptor>,
    queues: HashMap<u32, events::Queue>,
}

struct Descriptor {
    file: File,
    directory: Option<Directory>,
}

struct Directory {
    path: PathBuf,
    parent: PathBuf,
    is_data: bool,
    entries: Option<Vec<DirectoryEntry>>,
    cursor: usize,
}

struct DirectoryEntry {
    name: Vec<u8>,
    inode: u64,
    kind: u8,
}

impl Files {
    pub(crate) fn count(&self) -> u32 {
        3 + self.descriptors.len() as u32 + self.queues.len() as u32
    }

    fn free_descriptor(&self) -> BsdResult {
        (3..FD_LIMIT)
            .find(|fd| !self.descriptors.contains_key(fd) && !self.queues.contains_key(fd))
            .ok_or(EMFILE)
    }

    pub(crate) fn kqueue(&mut self) -> BsdResult {
        let descriptor = self.free_descriptor()?;
        self.queues.insert(descriptor, events::Queue::default());
        Ok(descriptor)
    }

    pub(crate) fn kevent(
        &mut self,
        memory: &mut Memory,
        descriptor: u32,
        args: [u32; 5],
        wide: bool,
    ) -> Result<events::Outcome, u32> {
        self.queues
            .get_mut(&descriptor)
            .ok_or(EBADF)?
            .submit(descriptor, memory, args, wide)
    }

    pub(crate) fn poll_queue(&mut self, memory: &mut Memory, wait: &EventWait) -> BsdResult {
        self.queues
            .get_mut(&wait.descriptor)
            .ok_or(EBADF)?
            .poll(memory, wait.output, wait.count)
    }

    pub(crate) fn open(
        &mut self,
        memory: &Memory,
        firmware: Option<&Firmware>,
        pointer: u32,
        flags: u32,
    ) -> BsdResult {
        let name = guest_path(memory, pointer)?;
        let descriptor = self.free_descriptor()?;
        let path = match name.as_os_str().as_bytes() {
            b"/dev/random" | b"/dev/urandom" => PathBuf::from("/dev/urandom"),
            b"/dev/null" => name,
            _ => firmware.ok_or(ENOENT)?.resolve(&name).map_err(errno)?,
        };
        if flags & 0xe0b != 0 {
            return Err(30); // EROFS, until a guest writable data volume is attached.
        }
        let file = File::open(&path).map_err(errno)?;
        let info = file.metadata().map_err(errno)?;
        let directory = if info.is_dir() {
            let root = firmware.ok_or(ENOENT)?.root();
            let parent = path
                .parent()
                .filter(|parent| parent.starts_with(root))
                .unwrap_or(&path)
                .to_path_buf();
            let is_data = path
                .strip_prefix(root)
                .is_ok_and(|relative| relative.starts_with("private/var"));
            Some(Directory {
                path,
                parent,
                is_data,
                entries: None,
                cursor: 0,
            })
        } else {
            const O_DIRECTORY: u32 = 0x100000;
            if flags & O_DIRECTORY != 0 {
                return Err(ENOTDIR);
            }
            None
        };
        self.descriptors
            .insert(descriptor, Descriptor { file, directory });
        Ok(descriptor)
    }

    pub(crate) fn read(
        &mut self,
        memory: &mut Memory,
        descriptor: u32,
        pointer: u32,
        count: u32,
    ) -> BsdResult {
        let descriptor = self.descriptors.get_mut(&descriptor).ok_or(EBADF)?;
        if descriptor.directory.is_some() {
            return Err(21); // EISDIR.
        }
        let mut bytes = vec![0; count.min(MAX_IO) as usize];
        let count = descriptor.file.read(&mut bytes).map_err(errno)?;
        if !memory.write_raw(pointer, &bytes[..count]) {
            return Err(EFAULT);
        }
        Ok(count as u32)
    }

    pub(crate) fn close(&mut self, descriptor: u32) -> BsdResult {
        if self.queues.remove(&descriptor).is_some() {
            return Ok(0);
        }
        self.descriptors.remove(&descriptor).map(|_| 0).ok_or(EBADF)
    }

    pub(crate) fn stat64(&self, memory: &mut Memory, descriptor: u32, address: u32) -> BsdResult {
        let info = if descriptor < 3 {
            Path::new("/dev/null").metadata()
        } else {
            self.descriptors
                .get(&descriptor)
                .ok_or(EBADF)?
                .file
                .metadata()
        }
        .map_err(errno)?;
        write_stat64(memory, address, &info)
    }

    pub(crate) fn statfs64(&self, memory: &mut Memory, descriptor: u32, address: u32) -> BsdResult {
        let descriptor = self.descriptors.get(&descriptor).ok_or(EBADF)?;
        let info = descriptor.file.metadata().map_err(errno)?;
        if !info.is_file() && !info.is_dir() {
            return Err(EBADF);
        }
        let is_data = descriptor
            .directory
            .as_ref()
            .is_some_and(|directory| directory.is_data);
        write_statfs64(memory, address, &descriptor.file, is_data)
    }

    pub(crate) fn getdirentries(
        &mut self,
        memory: &mut Memory,
        [descriptor, address, capacity, offset]: [u32; 4],
        wide: bool,
    ) -> BsdResult {
        let file = self.descriptors.get_mut(&descriptor).ok_or(EBADF)?;
        let directory = file.directory.as_mut().ok_or(ENOTDIR)?;
        directory.read(memory, address, capacity.min(MAX_IO) as usize, offset, wide)
    }
}

impl Directory {
    fn read(
        &mut self,
        memory: &mut Memory,
        address: u32,
        capacity: usize,
        offset: u32,
        wide: bool,
    ) -> BsdResult {
        if self.entries.is_none() {
            let entries = self.all_entries().map_err(errno)?;
            self.entries = Some(entries);
        }
        let entries = self.entries.as_ref().unwrap();
        let header_size = if wide { 21 } else { 8 };
        let mut cursor = self.cursor;
        let mut output = Vec::new();
        for entry in &entries[self.cursor..] {
            let size = (header_size + entry.name.len() + 1).next_multiple_of(4);
            if output.len() + size > capacity {
                if output.is_empty() {
                    return Err(EINVAL);
                }
                break;
            }
            if wide {
                output.extend(entry.inode.to_le_bytes());
                output.extend((cursor as u64 + 1).to_le_bytes());
                output.extend((size as u16).to_le_bytes());
                output.extend((entry.name.len() as u16).to_le_bytes());
                output.push(entry.kind);
            } else {
                output.extend((entry.inode as u32).to_le_bytes());
                output.extend((size as u16).to_le_bytes());
                output.extend([entry.kind, entry.name.len() as u8]);
            }
            output.extend(&entry.name);
            output.resize(output.len() + size - header_size - entry.name.len(), 0);
            cursor += 1;
        }
        let position = self.cursor as u64;
        if !memory.write_raw(address, &output)
            || !memory.write_raw(offset, &position.to_le_bytes()[..if wide { 8 } else { 4 }])
        {
            return Err(EFAULT);
        }
        self.cursor = cursor;
        Ok(output.len() as u32)
    }

    fn all_entries(&self) -> io::Result<Vec<DirectoryEntry>> {
        let entry = |name: Vec<u8>, metadata: std::fs::Metadata| DirectoryEntry {
            name,
            inode: metadata.ino(),
            kind: ((metadata.mode() >> 12) & 0xf) as u8,
        };
        let mut entries = vec![
            entry(b".".to_vec(), self.path.metadata()?),
            entry(b"..".to_vec(), self.parent.metadata()?),
        ];
        for item in self.path.read_dir()? {
            let item = item?;
            entries.push(entry(
                item.file_name().as_bytes().to_vec(),
                item.path().symlink_metadata()?,
            ));
        }
        entries[2..].sort_unstable_by(|left, right| left.name.cmp(&right.name));
        Ok(entries)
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

pub(crate) fn get_audit_address(memory: &mut Memory, address: u32, length: u32) -> BsdResult {
    let mut record = [0; 48];
    if (length as usize) < record.len() {
        return Err(EINVAL);
    }
    record[0..4].copy_from_slice(&u32::MAX.to_le_bytes()); // AU_DEFAUDITID.
    record[16..20].copy_from_slice(&4u32.to_le_bytes()); // AU_IPv4.
    if !memory.write_raw(address, &record) {
        return Err(EFAULT);
    }
    Ok(0)
}

pub(crate) fn getrlimit(
    memory: &mut Memory,
    resource: u32,
    address: u32,
    stack_size: u32,
) -> BsdResult {
    let limit = match resource & !0x1000 {
        3 => stack_size,
        8 => FD_LIMIT,
        _ => return Err(EINVAL),
    };
    let mut record = [0; 16];
    record[..8].copy_from_slice(&u64::from(limit).to_le_bytes());
    record[8..].copy_from_slice(&u64::from(limit).to_le_bytes());
    if !memory.write_raw(address, &record) {
        return Err(EFAULT);
    }
    Ok(0)
}

pub(crate) fn stat64(
    memory: &mut Memory,
    firmware: Option<&Firmware>,
    path: u32,
    output: u32,
    follow_final: bool,
) -> BsdResult {
    let name = guest_path(memory, path)?;
    let firmware = firmware.ok_or(ENOENT)?;
    let info = if follow_final {
        firmware.resolve(&name).and_then(std::fs::metadata)
    } else {
        firmware
            .resolve_link(&name)
            .and_then(std::fs::symlink_metadata)
    }
    .map_err(errno)?;
    write_stat64(memory, output, &info)
}

pub(crate) fn access(
    memory: &Memory,
    firmware: Option<&Firmware>,
    pointer: u32,
    mode: u32,
) -> BsdResult {
    if mode & !7 != 0 {
        return Err(EINVAL);
    }
    let name = guest_path(memory, pointer)?;
    if name.as_os_str().is_empty() {
        return Err(ENOENT);
    }
    let path = firmware.ok_or(ENOENT)?.resolve(&name).map_err(errno)?;
    if mode & 2 != 0 {
        return Err(30); // EROFS. Writes are confined to the data volume once attached.
    }
    let path = CString::new(path.as_os_str().as_bytes()).map_err(|_| EINVAL)?;
    if unsafe { libc::access(path.as_ptr(), mode as i32) } != 0 {
        return Err(errno(io::Error::last_os_error()));
    }
    Ok(0)
}

fn write_stat64(memory: &mut Memory, output: u32, info: &std::fs::Metadata) -> BsdResult {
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

pub(crate) fn statfs64(
    memory: &mut Memory,
    firmware: Option<&Firmware>,
    pointer: u32,
    address: u32,
) -> BsdResult {
    let name = guest_path(memory, pointer)?;
    let path = firmware.ok_or(ENOENT)?.resolve(&name).map_err(errno)?;
    let file = File::open(path).map_err(errno)?;
    write_statfs64(
        memory,
        address,
        &file,
        name.starts_with("/private/var") || name.starts_with("/var"),
    )
}

fn write_statfs64(memory: &mut Memory, address: u32, file: &File, is_data: bool) -> BsdResult {
    let mut stat = MaybeUninit::<libc::statvfs>::uninit();
    // The platform fills a native record; the guest receives the fixed ARM Darwin layout below.
    if unsafe { libc::fstatvfs(file.as_raw_fd(), stat.as_mut_ptr()) } != 0 {
        return Err(errno(io::Error::last_os_error()));
    }
    let stat = unsafe { stat.assume_init() };
    let mut bytes = [0; 2168];
    let block_size = if stat.f_frsize == 0 {
        stat.f_bsize
    } else {
        stat.f_frsize
    };
    bytes[0..4].copy_from_slice(&(block_size as u32).to_le_bytes());
    bytes[4..8].copy_from_slice(&(stat.f_bsize as u32).to_le_bytes());
    for (slot, value) in bytes[8..48].as_chunks_mut::<8>().0.iter_mut().zip([
        stat.f_blocks as u64,
        stat.f_bfree as u64,
        stat.f_bavail as u64,
        stat.f_files as u64,
        stat.f_ffree as u64,
    ]) {
        slot.copy_from_slice(&value.to_le_bytes());
    }
    let volume = if is_data { 2u32 } else { 1 };
    let flags = if is_data { 0x1000u32 } else { 0x1001 };
    for (slot, value) in bytes[48..72]
        .as_chunks_mut::<4>()
        .0
        .iter_mut()
        .zip([volume, 17, 0, 17, flags, 0])
    {
        slot.copy_from_slice(&value.to_le_bytes());
    }
    bytes[72..75].copy_from_slice(b"hfs");
    let mounted: &[u8] = if is_data { b"/private/var" } else { b"/" };
    bytes[88..88 + mounted.len()].copy_from_slice(mounted);
    let device = if is_data {
        b"/dev/disk0s2"
    } else {
        b"/dev/disk0s1"
    };
    bytes[1112..1112 + device.len()].copy_from_slice(device);
    if !memory.write_raw(address, &bytes) {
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
