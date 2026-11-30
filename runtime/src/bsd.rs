use crate::events::{self, EventWait};
use crate::file_lock::{Key as LockKey, Locks};
use crate::local_socket::Socket;
use crate::mach::Mach;
use crate::macho::word;
use crate::shared_memory::{self, SharedMemory};
use crate::vm::Vm;
use crate::Firmware;
use pqcpu::mem::{Memory, PAGE_SIZE};
use std::collections::HashMap;
use std::ffi::{CString, OsStr};
use std::fs::File;
use std::io::{self, Read, Seek, SeekFrom};
use std::mem::MaybeUninit;
use std::os::fd::AsRawFd;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{FileExt, MetadataExt};
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

pub(crate) const EBADF: u32 = 9;
pub(crate) const EFAULT: u32 = 14;
pub(crate) const EPERM: u32 = 1;
pub(crate) const EINVAL: u32 = 22;
pub(crate) const EIO: u32 = 5;
pub(crate) const EROFS: u32 = 30;
pub(crate) const ENOENT: u32 = 2;
pub(crate) const ENOMEM: u32 = 12;
pub(crate) const ENOTSUP: u32 = 45;
pub(crate) const ENOSYS: u32 = 78;
pub(crate) const ETIMEDOUT: u32 = 60;
pub(crate) const MAX_IO: u32 = 1024 * 1024;
const FD_LIMIT: u32 = 256;
const EMFILE: u32 = 24;
const ENOTDIR: u32 = 20;
const ENODEV: u32 = 19;
const ENOTSOCK: u32 = 38;
const ENOPROTOOPT: u32 = 42;
const O_CLOEXEC: u32 = 0x01000000;
const GUARD_CLOSE: u32 = 1;
const GUARD_DUP: u32 = 2;
const GUARD_ALL: u32 = 0xf;

type BsdResult = Result<u32, u32>;

#[derive(Default)]
pub(crate) struct Files {
    descriptors: HashMap<u32, Descriptor>,
    local_sockets: HashMap<u32, Socket>,
    queues: HashMap<u32, events::Queue>,
    shared_descriptors: HashMap<u32, shared_memory::Descriptor>,
    controls: HashMap<u32, DescriptorControl>,
    locks: Locks,
    pub(crate) shared: SharedMemory,
}

struct Descriptor {
    file: File,
    directory: Option<Directory>,
}

struct DescriptorControl {
    access: u32,
    close_on_exec: bool,
    guard: Option<(u64, u32)>,
}

impl DescriptorControl {
    fn from_flags(flags: u32) -> Self {
        Self {
            access: flags & 0xf,
            close_on_exec: flags & O_CLOEXEC != 0,
            guard: None,
        }
    }
}

struct Directory {
    path: PathBuf,
    parent: PathBuf,
    is_data: bool,
    mounts: Vec<DirectoryEntry>,
    entries: Option<Vec<DirectoryEntry>>,
    cursor: usize,
}

#[derive(Clone)]
struct DirectoryEntry {
    name: Vec<u8>,
    inode: u64,
    kind: u8,
}

impl Files {
    fn has_descriptor(&self, descriptor: u32) -> bool {
        descriptor < 3
            || self.descriptors.contains_key(&descriptor)
            || self.local_sockets.contains_key(&descriptor)
            || self.queues.contains_key(&descriptor)
            || self.shared_descriptors.contains_key(&descriptor)
    }

    pub(crate) fn ioctl(&self, descriptor: u32) -> BsdResult {
        if self.has_descriptor(descriptor) {
            return Err(25); // ENOTTY. None of these guest devices expose ioctl operations.
        }
        Err(EBADF)
    }

    pub(crate) fn fcntl(&mut self, descriptor: u32, command: u32, value: u32) -> BsdResult {
        if !self.has_descriptor(descriptor) {
            return Err(EBADF);
        }
        let control = self.controls.entry(descriptor).or_insert_with(|| {
            DescriptorControl::from_flags(u32::from(matches!(descriptor, 1 | 2)))
        });
        match command {
            0 | 67 if control.guard.is_some() => Err(EPERM), // F_DUPFD / F_DUPFD_CLOEXEC
            1 => Ok(u32::from(control.close_on_exec)),
            2 => {
                if control.guard.is_some() && value & 1 == 0 {
                    return Err(EPERM);
                }
                control.close_on_exec = value & 1 != 0;
                Ok(0)
            }
            3 => Ok(control.access),
            4 => {
                let mutable = 0x4 | 0x8 | 0x40; // O_NONBLOCK, O_APPEND, O_ASYNC.
                control.access = (control.access & !mutable) | (value & mutable);
                Ok(0)
            }
            _ => Err(ENOTSUP),
        }
    }

    pub(crate) fn count(&self) -> u32 {
        3 + self.descriptors.len() as u32
            + self.local_sockets.len() as u32
            + self.queues.len() as u32
            + self.shared_descriptors.len() as u32
    }

    fn free_descriptor(&self) -> BsdResult {
        (3..FD_LIMIT)
            .find(|fd| {
                !self.descriptors.contains_key(fd)
                    && !self.local_sockets.contains_key(fd)
                    && !self.queues.contains_key(fd)
                    && !self.shared_descriptors.contains_key(fd)
            })
            .ok_or(EMFILE)
    }

    pub(crate) fn kqueue(&mut self) -> BsdResult {
        let descriptor = self.free_descriptor()?;
        self.queues.insert(descriptor, events::Queue::default());
        Ok(descriptor)
    }

    pub(crate) fn guarded_open(
        &mut self,
        memory: &Memory,
        firmware: Option<&Firmware>,
        args: [u32; 4],
    ) -> BsdResult {
        let [path, guard, policy, flags] = args;
        if flags & O_CLOEXEC == 0 || policy & GUARD_DUP == 0 || policy & !GUARD_ALL != 0 {
            return Err(EINVAL);
        }
        let token = guard_token(memory, guard)?;
        if token == 0 {
            return Err(EINVAL);
        }
        let descriptor = self.open(memory, firmware, path, flags)?;
        self.controls.get_mut(&descriptor).unwrap().guard = Some((token, policy));
        Ok(descriptor)
    }

    pub(crate) fn guarded_close(
        &mut self,
        memory: &Memory,
        descriptor: u32,
        guard: u32,
    ) -> BsdResult {
        let token = guard_token(memory, guard)?;
        if !self.has_descriptor(descriptor) {
            return Err(EBADF);
        }
        let control = self.controls.get_mut(&descriptor).ok_or(EINVAL)?;
        let (required, _) = control.guard.ok_or(EINVAL)?;
        if token != required {
            return Err(EPERM);
        }
        control.guard = None;
        self.close(descriptor)
    }

    pub(crate) fn socket(&mut self, family: u32, kind: u32, protocol: u32) -> BsdResult {
        let descriptor = self.free_descriptor()?;
        self.local_sockets
            .insert(descriptor, Socket::new(family, kind, protocol)?);
        self.controls
            .insert(descriptor, DescriptorControl::from_flags(2));
        Ok(descriptor)
    }

    fn local_socket(&mut self, descriptor: u32) -> Result<&mut Socket, u32> {
        let error = if self.has_descriptor(descriptor) {
            ENOTSOCK
        } else {
            EBADF
        };
        self.local_sockets.get_mut(&descriptor).ok_or(error)
    }

    pub(crate) fn has_local_socket(&self, descriptor: u32) -> bool {
        self.local_sockets.contains_key(&descriptor)
    }

    pub(crate) fn connect(
        &mut self,
        firmware: Option<&Firmware>,
        memory: &Memory,
        args: [u32; 3],
    ) -> BsdResult {
        let [descriptor, address, size] = args;
        let socket = self.local_socket(descriptor)?;
        if !(3..=255).contains(&size) {
            return Err(EINVAL);
        }
        let mut raw = [0; 106];
        let bytes = &mut raw[..(size as usize).min(106)];
        if !memory.read_raw(address, bytes) {
            return Err(EFAULT);
        }
        socket.connect(bytes, firmware).map(|()| 0)
    }

    pub(crate) fn socket_option(
        &mut self,
        memory: &mut Memory,
        args: [u32; 5],
        read: bool,
    ) -> BsdResult {
        let [descriptor, level, option, address, size] = args;
        let socket = self.local_socket(descriptor)?;
        if (level, option) != (0xffff, 0x1022) {
            // SOL_SOCKET, SO_NOSIGPIPE
            return Err(ENOPROTOOPT);
        }
        let mut value = [0; 4];
        if read {
            if !memory.read_raw(size, &mut value) {
                return Err(EFAULT);
            }
            if u32::from_le_bytes(value) < 4 {
                return Err(EINVAL);
            }
            if !memory.write_raw(address, &u32::from(socket.no_sigpipe).to_le_bytes())
                || !memory.write_raw(size, &4u32.to_le_bytes())
            {
                return Err(EFAULT);
            }
        } else {
            if size != 4 {
                return Err(EINVAL);
            }
            if !memory.read_raw(address, &mut value) {
                return Err(EFAULT);
            }
            socket.no_sigpipe = u32::from_le_bytes(value) != 0;
        }
        Ok(0)
    }

    pub(crate) fn socket_transfer(
        &mut self,
        memory: &mut Memory,
        args: [u32; 5],
        receive: bool,
    ) -> BsdResult {
        let [descriptor, pointer, count, flags, peer] = args;
        let socket = self.local_socket(descriptor)?;
        if flags & !0x80 != 0 || peer != 0 {
            return Err(ENOTSUP);
        }
        if count > MAX_IO {
            return Err(EINVAL);
        }
        if receive {
            return receive_local(socket, memory, pointer, count);
        }
        let mut bytes = vec![0; count as usize];
        if !memory.read_raw(pointer, &mut bytes) {
            return Err(EFAULT);
        }
        socket.write(&bytes)
    }

    pub(crate) fn write_local(&mut self, descriptor: u32, bytes: &[u8]) -> BsdResult {
        self.local_socket(descriptor)?.write(bytes)
    }

    pub(crate) fn socket_shutdown(&mut self, descriptor: u32, how: u32) -> BsdResult {
        self.local_socket(descriptor)?.shutdown(how)
    }

    pub(crate) fn kevent(
        &mut self,
        memory: &mut Memory,
        mach: &mut Mach,
        descriptor: u32,
        args: [u32; 5],
        wide: bool,
    ) -> Result<events::Outcome, u32> {
        self.queues
            .get_mut(&descriptor)
            .ok_or(EBADF)?
            .submit(descriptor, memory, mach, args, wide)
    }

    pub(crate) fn poll_queue(
        &mut self,
        memory: &mut Memory,
        mach: &mut Mach,
        wait: &EventWait,
    ) -> BsdResult {
        self.queues.get_mut(&wait.descriptor).ok_or(EBADF)?.poll(
            memory,
            mach,
            wait.output,
            wait.count,
        )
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
            return Err(EROFS);
        }
        let file = File::open(&path).map_err(errno)?;
        let info = file.metadata().map_err(errno)?;
        let directory = if info.is_dir() {
            let firmware = firmware.ok_or(ENOENT)?;
            let guest = firmware.guest_path_for(&path).map_err(errno)?;
            let parent = firmware
                .resolve(guest.parent().unwrap_or(&guest))
                .map_err(errno)?;
            let is_data = guest.starts_with("/private/var");
            let mut mounts = Vec::new();
            if guest == Path::new("/Applications") {
                for (name, bundle) in firmware.applications() {
                    let metadata = bundle.metadata().map_err(errno)?;
                    mounts.push(DirectoryEntry {
                        name: name.as_bytes().to_vec(),
                        inode: metadata.ino(),
                        kind: 4,
                    });
                }
            }
            Some(Directory {
                path,
                parent,
                is_data,
                mounts,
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
        self.controls
            .insert(descriptor, DescriptorControl::from_flags(flags));
        Ok(descriptor)
    }

    pub(crate) fn read(
        &mut self,
        memory: &mut Memory,
        descriptor: u32,
        pointer: u32,
        count: u32,
    ) -> BsdResult {
        if self.shared_descriptors.contains_key(&descriptor) {
            return Err(ENOTSUP); // Shared-memory objects are accessed through a mapping.
        }
        if let Some(socket) = self.local_sockets.get_mut(&descriptor) {
            return receive_local(socket, memory, pointer, count.min(MAX_IO));
        }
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

    pub(crate) fn pread(&self, memory: &mut Memory, args: [u32; 5]) -> BsdResult {
        let [descriptor, pointer, size, low, high] = args;
        let file = self.descriptors.get(&descriptor).ok_or(EBADF)?;
        if file.directory.is_some() {
            return Err(21); // EISDIR
        }
        let offset = u64::from(low) | (u64::from(high) << 32);
        if offset > i64::MAX as u64 - u64::from(size)
            || u64::from(pointer) + u64::from(size) > 1 << 32
        {
            return Err(EINVAL);
        }
        let mut buffer = vec![0; size.min(MAX_IO) as usize];
        let mut total = 0;
        while total < size {
            let wanted = (size - total).min(MAX_IO) as usize;
            let part = file
                .file
                .read_at(&mut buffer[..wanted], offset + u64::from(total))
                .map_err(errno)
                .and_then(|length| {
                    memory
                        .write_raw(pointer + total, &buffer[..length])
                        .then_some(length)
                        .ok_or(EFAULT)
                });
            let length = match part {
                Ok(length) => length,
                Err(_) if total != 0 => break,
                Err(error) => return Err(error),
            };
            total += length as u32;
            if length < wanted {
                break;
            }
        }
        Ok(total)
    }

    pub(crate) fn close(&mut self, descriptor: u32) -> BsdResult {
        if self
            .controls
            .get(&descriptor)
            .and_then(|control| control.guard)
            .is_some_and(|(_, policy)| policy & GUARD_CLOSE != 0)
        {
            return Err(EPERM);
        }
        self.controls.remove(&descriptor);
        self.locks.close(descriptor);
        if self.queues.remove(&descriptor).is_some()
            || self.shared_descriptors.remove(&descriptor).is_some()
            || self.local_sockets.remove(&descriptor).is_some()
        {
            return Ok(0);
        }
        self.descriptors.remove(&descriptor).map(|_| 0).ok_or(EBADF)
    }

    pub(crate) fn seek(&mut self, descriptor: u32, offset: i64, whence: u32) -> Result<u64, u32> {
        if descriptor < 3
            || self.shared_descriptors.contains_key(&descriptor)
            || self.queues.contains_key(&descriptor)
            || self.local_sockets.contains_key(&descriptor)
        {
            return Err(29); // ESPIPE.
        }
        let open = self.descriptors.get_mut(&descriptor).ok_or(EBADF)?;
        if open.directory.is_some() {
            return Err(29);
        }
        let from = match whence {
            0 if offset >= 0 => SeekFrom::Start(offset as u64),
            1 => SeekFrom::Current(offset),
            2 => SeekFrom::End(offset),
            _ => return Err(EINVAL),
        };
        open.file.seek(from).map_err(errno)
    }

    pub(crate) fn flock(&mut self, descriptor: u32, operation: u32) -> Result<Option<u64>, u32> {
        let key = if let Some(shared) = self.shared_descriptors.get(&descriptor) {
            LockKey::Shared(shared.identity())
        } else if let Some(open) = self.descriptors.get(&descriptor) {
            let info = open.file.metadata().map_err(errno)?;
            if !info.is_file() && !info.is_dir() {
                return Err(ENOTSUP);
            }
            LockKey::File {
                device: info.dev(),
                inode: info.ino(),
            }
        } else if descriptor < 3 || self.queues.contains_key(&descriptor) {
            return Err(ENOTSUP);
        } else {
            return Err(EBADF);
        };
        self.locks.flock(descriptor, key, operation)
    }

    pub(crate) fn lock_result(&mut self, ticket: u64) -> Option<BsdResult> {
        self.locks.result(ticket)
    }

    pub(crate) fn stat64(&self, memory: &mut Memory, descriptor: u32, address: u32) -> BsdResult {
        if let Some(shared) = self.shared_descriptors.get(&descriptor) {
            let mut stat = [0; 108];
            stat[4..6].copy_from_slice(&0o100600u16.to_le_bytes());
            stat[6..8].copy_from_slice(&1u16.to_le_bytes());
            stat[16..20].copy_from_slice(&501u32.to_le_bytes());
            stat[20..24].copy_from_slice(&501u32.to_le_bytes());
            stat[60..68].copy_from_slice(&u64::from(shared.length()).to_le_bytes());
            stat[76..80].copy_from_slice(&PAGE_SIZE.to_le_bytes());
            return if memory.write_raw(address, &stat) {
                Ok(0)
            } else {
                Err(EFAULT)
            };
        }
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

    pub(crate) fn shm_open(&mut self, memory: &Memory, name: u32, flags: u32) -> BsdResult {
        let path = guest_path(memory, name)?;
        let descriptor = self.free_descriptor()?;
        let object = self
            .shared
            .open(path.into_os_string().into_encoded_bytes(), flags)?;
        self.shared_descriptors.insert(descriptor, object);
        self.controls
            .insert(descriptor, DescriptorControl::from_flags(flags));
        Ok(descriptor)
    }

    pub(crate) fn ftruncate(&self, descriptor: u32, length: u64) -> BsdResult {
        if let Some(object) = self.shared_descriptors.get(&descriptor) {
            return object.truncate(length);
        }
        if self.descriptors.contains_key(&descriptor)
            || descriptor < 3
            || self.queues.contains_key(&descriptor)
        {
            return Err(EINVAL);
        }
        Err(EBADF)
    }

    pub(crate) fn mmap_file(
        &self,
        memory: &mut Memory,
        vm: &mut Vm,
        [address, size, protection, flags, descriptor, low, high]: [u32; 7],
    ) -> BsdResult {
        let offset = u64::from(low) | (u64::from(high) << 32);
        if !matches!(flags, 1 | 2 | 0x12)
            || size == 0
            || protection & !7 != 0
            || offset > i64::MAX as u64
            || !offset.is_multiple_of(u64::from(PAGE_SIZE))
        {
            return Err(EINVAL);
        }
        if let Some(shared) = self.shared_descriptors.get(&descriptor) {
            if flags != 1 {
                return Err(EINVAL);
            }
            let maximum = if shared.writable { 7 } else { 5 };
            return vm.map_shared(memory, shared.backing()?, offset, size, protection, maximum);
        }
        let file = &self.descriptors.get(&descriptor).ok_or(EBADF)?.file;
        if !file.metadata().map_err(errno)?.is_file() {
            return Err(ENODEV);
        }
        if flags == 1 && protection & 2 != 0 {
            return Err(13); // EACCES. Files from the firmware volume are read-only.
        }
        let mapped = vm.map_anonymous(memory, address, size, protection, flags == 0x12)?;
        if let Err(error) = copy_file_contents(memory, file, mapped, size, offset) {
            let _ = vm.deallocate(memory, mapped, size);
            return Err(error);
        }
        if flags == 1 {
            vm.restrict_mapping(mapped, size, 5);
        }
        Ok(mapped)
    }

    pub(crate) fn is_shared(&self, descriptor: u32) -> bool {
        self.shared_descriptors.contains_key(&descriptor)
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

fn receive_local(socket: &mut Socket, memory: &mut Memory, address: u32, size: u32) -> BsdResult {
    let bytes = socket.available(size as usize)?;
    if !memory.write_raw(address, bytes) {
        return Err(EFAULT);
    }
    let count = bytes.len();
    socket.consume(count);
    Ok(count as u32)
}

fn guard_token(memory: &Memory, address: u32) -> Result<u64, u32> {
    let mut bytes = [0; 8];
    if !memory.read_raw(address, &mut bytes) {
        return Err(EFAULT);
    }
    Ok(u64::from_le_bytes(bytes))
}

fn copy_file_contents(
    memory: &mut Memory,
    file: &File,
    address: u32,
    size: u32,
    offset: u64,
) -> Result<(), u32> {
    let mut buffer = vec![0; size.min(MAX_IO) as usize];
    let mut cursor = 0;
    while cursor < size {
        let count = ((size - cursor) as usize).min(buffer.len());
        let received = match file.read_at(&mut buffer[..count], offset + u64::from(cursor)) {
            Ok(received) => received,
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            Err(error) => return Err(errno(error)),
        };
        if !memory.write_raw(address + cursor, &buffer[..received]) {
            return Err(EFAULT);
        }
        if received < count {
            break;
        }
        cursor += received as u32;
    }
    Ok(())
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
        entries.extend_from_slice(&self.mounts);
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
        io::ErrorKind::NotSeekable => 29,
        io::ErrorKind::OutOfMemory => ENOMEM,
        _ => EIO,
    }
}

pub(crate) fn unlink(memory: &Memory, firmware: Option<&Firmware>, pointer: u32) -> BsdResult {
    let path = guest_path(memory, pointer)?;
    let host = firmware.ok_or(ENOENT)?.resolve_link(&path).map_err(errno)?;
    host.symlink_metadata().map_err(errno)?;
    Err(EROFS)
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

pub(crate) fn readlink(
    memory: &mut Memory,
    firmware: Option<&Firmware>,
    pointer: u32,
    output: u32,
    capacity: u32,
) -> BsdResult {
    if capacity == 0 {
        return Err(EINVAL);
    }
    let name = guest_path(memory, pointer)?;
    let path = firmware.ok_or(ENOENT)?.resolve_link(&name).map_err(errno)?;
    let target = path.read_link().map_err(errno)?;
    let bytes = target.as_os_str().as_bytes();
    let bytes = &bytes[..bytes.len().min(capacity as usize)];
    if !memory.write_raw(output, bytes) {
        return Err(EFAULT);
    }
    Ok(bytes.len() as u32)
}

pub(crate) fn getattrlist(
    memory: &mut Memory,
    firmware: Option<&Firmware>,
    [pointer, attributes, output, capacity, options]: [u32; 5],
) -> BsdResult {
    const RETURNED: u32 = 0x80000000;
    const COMMON: u32 = 0x8803ceab | 0x8627de2f;
    let mut bytes = [0; 24];
    if !memory.read_raw(attributes, &mut bytes) {
        return Err(EFAULT);
    }
    if word(&bytes, 0) as u16 != 5 || capacity < 4 {
        return Err(EINVAL);
    }
    let (common, volume, directory, file, fork) = (
        word(&bytes, 4),
        word(&bytes, 8),
        word(&bytes, 12),
        word(&bytes, 16),
        word(&bytes, 20),
    );
    if options & !13 != 0
        || options & 8 != 0 && common & RETURNED == 0
        || common & !COMMON != 0
        || directory & !5 != 0
        || file & !0x3601 != 0
        || volume != 0
        || fork != 0
    {
        return Err(ENOTSUP);
    }
    let firmware = firmware.ok_or(ENOENT)?;
    let guest = guest_path(memory, pointer)?;
    let host = if options & 1 != 0 {
        firmware.resolve_link(&guest)
    } else {
        firmware.resolve(&guest)
    }
    .map_err(errno)?;
    let info = host.symlink_metadata().map_err(errno)?;
    let name = firmware.guest_path_for(&host).map_err(errno)?;
    let is_directory = info.is_dir();
    let parent = if common & 0x04000080 != 0 {
        firmware
            .resolve(name.parent().unwrap_or(&name))
            .map_err(errno)?
            .metadata()
            .map_err(errno)?
            .ino()
    } else {
        0
    };
    let vnode = match info.mode() >> 12 {
        8 => 1,
        4 => 2,
        6 => 3,
        2 => 4,
        10 => 5,
        12 => 6,
        1 => 7,
        _ => 0,
    };
    let mut record = vec![0; 4];
    let mut references = Vec::new();
    if common & RETURNED != 0 {
        for value in [
            common,
            0,
            if is_directory { directory } else { 0 },
            if is_directory { 0 } else { file },
            0,
        ] {
            record.extend(value.to_le_bytes());
        }
    }
    if common & 1 != 0 {
        references.push((
            record.len(),
            name.file_name().unwrap_or(OsStr::new("/")).as_bytes(),
        ));
        record.extend([0; 8]);
    }
    if common & 2 != 0 {
        record.extend((info.dev() as u32).to_le_bytes());
    }
    if common & 4 != 0 {
        record.extend(info.dev().to_le_bytes());
    }
    if common & 8 != 0 {
        record.extend((vnode as u32).to_le_bytes());
    }
    for (flag, value) in [(0x20, info.ino()), (0x80, parent)] {
        if common & flag != 0 {
            record.extend((value as u32).to_le_bytes());
            record.extend([0; 4]); // The guest does not expose inode generations.
        }
    }
    for (flag, (seconds, nanos)) in [
        (0x200, creation_time(&info)),
        (0x400, (info.mtime(), info.mtime_nsec())),
        (0x800, (info.ctime(), info.ctime_nsec())),
        (0x1000, (info.atime(), info.atime_nsec())),
    ] {
        if common & flag != 0 {
            record.extend((seconds as u32).to_le_bytes());
            record.extend((nanos as u32).to_le_bytes());
        }
    }
    if common & 0x4000 != 0 {
        record.extend([0; 32]);
    }
    for (flag, value) in [
        (0x8000, info.uid()),
        (0x10000, info.gid()),
        (0x20000, info.mode()),
        (0x40000, 0),
        (0x200000, 5),
    ] {
        if common & flag != 0 {
            record.extend(value.to_le_bytes());
        }
    }
    if common & 0x02000000 != 0 {
        record.extend(info.ino().to_le_bytes());
    }
    if common & 0x04000000 != 0 {
        record.extend(parent.to_le_bytes());
    }
    if common & 0x08000000 != 0 {
        references.push((record.len(), name.as_os_str().as_bytes()));
        record.extend([0; 8]);
    }
    if (if is_directory { directory } else { file }) & 1 != 0 {
        record.extend((info.nlink() as u32).to_le_bytes());
    }
    if is_directory {
        if directory & 4 != 0 {
            record.extend(
                u32::from(name == Path::new("/") || name == Path::new("/private/var"))
                    .to_le_bytes(),
            );
        }
    } else {
        for (flag, value) in [
            (0x200, info.size()),
            (0x400, info.blocks() * 512),
            (0x1000, 0),
            (0x2000, 0),
        ] {
            if file & flag != 0 {
                record.extend(value.to_le_bytes());
            }
        }
    }
    for (offset, value) in references {
        let distance = (record.len() - offset) as u32;
        let size = (value.len() + 1) as u32;
        record[offset..offset + 4].copy_from_slice(&distance.to_le_bytes());
        record[offset + 4..offset + 8].copy_from_slice(&size.to_le_bytes());
        record.extend(value);
        record.resize((record.len() + 1).next_multiple_of(4), 0);
    }
    let size = record.len() as u32;
    let returned = size.min(capacity);
    let reported = if options & 4 != 0 { size } else { returned };
    record[..4].copy_from_slice(&reported.to_le_bytes());
    if !memory.write_raw(output, &record[..returned as usize]) {
        return Err(EFAULT);
    }
    Ok(0)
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
    let times = [
        (info.atime(), info.atime_nsec()),
        (info.mtime(), info.mtime_nsec()),
        (info.ctime(), info.ctime_nsec()),
        creation_time(info),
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

fn creation_time(info: &std::fs::Metadata) -> (i64, i64) {
    info.created()
        .ok()
        .and_then(|time| time.duration_since(UNIX_EPOCH).ok())
        .map_or((0, 0), |time| {
            (time.as_secs() as i64, i64::from(time.subsec_nanos()))
        })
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
