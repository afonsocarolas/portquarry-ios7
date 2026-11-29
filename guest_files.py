"""Read the firmware and keep guest writes in a temporary data volume."""
import errno
import fcntl
import io
import json
import math
import os
import shutil
import stat
import struct
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from uuid import NAMESPACE_URL, uuid5
from weakref import WeakSet
from types import SimpleNamespace


USER_APPLICATIONS = '/var/mobile/Applications'
RECORD_LOCK_END = 1 << 63
RECORD_LOCK_EOF = 1 << 64


@dataclass(frozen=True)
class RecordLock:
    owner: object
    pid: int
    first: int
    end: int
    mode: int

    def overlaps(self, lock):
        return self.first < lock.end and lock.first < self.end


class GuestRecordLocks:
    """Per-virtual-process POSIX record locks for a cooperating data volume."""

    def __init__(self):
        self.files = {}

    def conflict(self, key, requested):
        return next((lock for lock in self.files.get(key, ())
                     if lock.owner is not requested.owner and requested.overlaps(lock)
                     and (lock.mode == 3 or requested.mode == 3)), None)

    def replace(self, key, requested):
        own, other = [], []
        for lock in self.files.get(key, ()):
            if lock.owner is not requested.owner:
                other.append(lock)
            elif not requested.overlaps(lock):
                own.append(lock)
            else:
                if lock.first < requested.first:
                    own.append(replace(lock, end=requested.first))
                if requested.end < lock.end:
                    own.append(replace(lock, first=requested.end))
        if requested.mode != 2:  # F_UNLCK
            own.append(requested)
        merged = []
        for lock in sorted(own, key=lambda note: note.first):
            if merged and merged[-1].end == lock.first and merged[-1].mode == lock.mode:
                merged[-1] = replace(merged[-1], end=lock.end)
            else:
                merged.append(lock)
        self.save(key, merged + other)

    def save(self, key, locks):
        if locks:
            self.files[key] = sorted(locks, key=lambda note: note.first)
        else:
            self.files.pop(key, None)

    def release(self, owner, key):
        self.save(key, [lock for lock in self.files.get(key, ()) if lock.owner is not owner])

    def release_owner(self, owner):
        for key in tuple(self.files):
            self.release(owner, key)


def app_paths(app):
    identifier = str(uuid5(NAMESPACE_URL, f'portquarry:{app.identifier}')).upper()
    container = f'{USER_APPLICATIONS}/{identifier}'
    return container, f'{container}/{app.path.name}'


class GuestDataVolume:
    """Copy-on-write state shared by cooperating guests on one firmware root."""

    def __init__(self, root, *, persistent_directory=None):
        self.root = root.resolve(strict=True) if root is not None else None
        self.overlay = None
        self.persistent_directory = None
        self.lock = None
        self.owners = {}
        self.attributes = {}  # extended attributes by host file identity, for this session
        self.removed = set()
        self.app_bundles = set()
        self.wifi_powered = True
        self.brightness = 1.0
        self.file_views = set()
        self.record_locks = GuestRecordLocks()
        self.closed = False
        if persistent_directory is not None:
            directory = Path(persistent_directory).expanduser().resolve()
            if self.root is None or directory.is_relative_to(self.root):
                raise ValueError('persistent guest data requires a separate firmware root and data directory')
            directory.mkdir(parents=True, exist_ok=True)
            self.lock = (directory / '.portquarry.lock').open('a+b')
            try:
                try:
                    fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as error:
                    raise OSError(errno.EBUSY, f'guest data directory is already in use: {directory}') from error
                self.persistent_directory = directory
                self.overlay = SimpleNamespace(name=str(directory))
                brightness_file = directory / '.portquarry-brightness'
                if brightness_file.exists():
                    brightness = float(brightness_file.read_text())
                    if not math.isfinite(brightness) or not 0 <= brightness <= 1:
                        raise ValueError('invalid saved guest brightness')
                    self.brightness = brightness
                state = directory / '.portquarry-state.json'
                if state.exists():
                    saved = json.loads(state.read_text())
                    if saved.get('version') != 1:
                        raise ValueError('unsupported persistent guest data version')
                    self.removed = {Path(item) for item in saved['removed']
                                    if Path(item).parts[:2] == ('private', 'var') and '..' not in Path(item).parts}
                    self.owners = {(dev, inode): (user, group)
                                   for dev, inode, user, group in saved['owners']}
                    self.app_bundles = {self.root / item for item in saved.get('app_bundles', ())
                                        if Path(item).parts[:2] == ('private', 'var')
                                        and '..' not in Path(item).parts}
                    if type(saved.get('wifi_powered', True)) is not bool:
                        raise ValueError('invalid saved guest Wi-Fi power state')
                    self.wifi_powered = saved.get('wifi_powered', True)
            except BaseException:
                self.lock.close()
                self.lock = None
                raise

    def writable_root(self):
        if self.closed:
            raise OSError(errno.EBADF, 'closed guest data volume')
        if self.overlay is None:
            self.overlay = TemporaryDirectory(prefix='portquarry-fs-')
        return Path(self.overlay.name)

    def set_brightness(self, brightness):
        if not math.isfinite(brightness) or not 0 <= brightness <= 1:
            raise ValueError('invalid guest brightness')
        if self.persistent_directory is not None:
            temporary = self.persistent_directory / '.portquarry-brightness.tmp'
            try:
                temporary.write_text(f'{brightness:.9g}\n')
                temporary.replace(self.persistent_directory / '.portquarry-brightness')
            except OSError:
                temporary.unlink(missing_ok=True)
                raise
        self.brightness = brightness

    def close(self):
        if self.file_views:
            raise RuntimeError('close guest file mappings before their data volume')
        try:
            if self.persistent_directory is not None:
                state = self.persistent_directory / '.portquarry-state.json'
                temporary = self.persistent_directory / '.portquarry-state.tmp'
                temporary.write_text(json.dumps({
                    'version': 1,
                    'removed': sorted(map(str, self.removed)),
                    'owners': [[*key, *owner] for key, owner in self.owners.items()],
                    'app_bundles': sorted(str(path.relative_to(self.root)) for path in self.app_bundles),
                    'wifi_powered': self.wifi_powered,
                }))
                temporary.replace(state)
            elif self.overlay is not None:
                self.overlay.cleanup()
        finally:
            self.overlay = None
            if self.lock is not None:
                self.lock.close()
                self.lock = None
        self.record_locks.files.clear()
        self.closed = True


class GuestFiles:
    def __init__(self, root, *, data_volume=None):
        self.shared_volume = data_volume is not None
        self.data_volume = data_volume if self.shared_volume else GuestDataVolume(root)
        self.root = self.data_volume.root
        if self.shared_volume and (root is None or root.resolve(strict=True) != self.root or self.data_volume.closed):
            raise ValueError('shared guest data volume requires its original firmware root')
        self.cwd = '/'
        self.closed = False
        self.data_files = WeakSet()

    @property
    def overlay(self):
        return self.data_volume.overlay

    def close(self):
        if self.shared_volume:
            self.data_volume.record_locks.release_owner(self)
        else:
            self.data_volume.close()
        self.closed = True

    def base_path(self, name, *, follow_final):
        if self.closed or self.data_volume.closed:
            raise OSError(errno.EBADF, 'closed guest filesystem')
        if self.root is None:
            raise OSError(errno.ENOENT, 'no guest root')
        if not name.startswith('/'):
            name = f'{self.cwd}/{name}'
        path = self.root / name.lstrip('/')
        if follow_final or path == self.root or path.name == '..':
            path = path.resolve()
        else:
            path = path.parent.resolve() / path.name
        if not path.is_relative_to(self.root):
            raise OSError(errno.ENOENT, 'outside guest root')
        return path

    def path(self, name, *, follow_final=True):
        base = self.base_path(name, follow_final=follow_final)
        if self.overlay is not None:
            relative = base.relative_to(self.root)
            change = Path(self.overlay.name) / relative
            if os.path.lexists(change) or relative in self.data_volume.removed:
                target = change.resolve() if follow_final or not relative.parts else change.parent.resolve()
                if not target.is_relative_to(Path(self.overlay.name).resolve()):
                    raise OSError(errno.ENOENT, 'outside guest data volume')
                return change
        return base

    def absolute_name(self, name, *, follow_final=True):
        base = self.base_path(name, follow_final=follow_final)
        return '/' + '/'.join(base.relative_to(self.root).parts)

    def chdir(self, name):
        if not name:
            raise OSError(errno.ENOENT, 'empty guest directory name')
        directory = '/' if name.startswith('/') else self.cwd
        # Resolve each component before continuing, including before a parent step.
        # Collapsing a path first would accept a missing directory followed by "..".
        for component in name.split('/'):
            if component in ('', '.'):
                continue
            target = str(Path(directory).parent) if component == '..' else f'{directory.rstrip("/")}/{component}'
            if not stat.S_ISDIR(self.path(target).stat().st_mode):
                raise OSError(errno.ENOTDIR, 'guest path is not a directory')
            directory = self.absolute_name(target)
        if not stat.S_ISDIR(self.path(directory).stat().st_mode):
            raise OSError(errno.ENOTDIR, 'guest path is not a directory')
        self.cwd = directory

    def install_app(self, app):
        container, bundle = app_paths(app)
        base = self.base_path(bundle, follow_final=False)
        previous = base in self.data_volume.app_bundles
        self.data_volume.app_bundles.discard(base)
        try:
            if not self.path(container).is_dir():
                self.mkdir(container, 0o700)
            for name in ('Documents', 'Library', 'Library/Preferences', 'Library/Caches', 'tmp'):
                if not self.path(f'{container}/{name}').is_dir():
                    self.mkdir(f'{container}/{name}', 0o700)
            _, destination = self.writable_path(bundle)
            if destination.exists():
                shutil.rmtree(destination)
            shutil.copytree(app.path, destination, symlinks=True)
        except BaseException:
            if previous:
                self.data_volume.app_bundles.add(base)
            raise
        self.data_volume.app_bundles.add(base)
        return container, bundle

    def directory_entries(self, name):
        base = self.base_path(name, follow_final=True)
        visible = self.path(name)
        paths = {item.name: item for item in base.iterdir()
                 if item.relative_to(self.root) not in self.data_volume.removed} if base.is_dir() else {}
        if visible != base:
            paths.update((item.name, item) for item in visible.iterdir())
        parent = self.path(str(Path(self.absolute_name(name)).parent))
        return [('.', visible.stat()), ('..', parent.stat())] + [
            (name, item.lstat()) for name, item in sorted(paths.items())
        ]

    def _writable_relative_path(self, base):
        relative = base.relative_to(self.root)
        if len(relative.parts) <= 2 or relative.parts[:2] != ('private', 'var'):
            raise OSError(errno.EROFS, 'outside the guest data volume')
        if any(base.is_relative_to(bundle) or bundle.is_relative_to(base) for bundle in self.data_volume.app_bundles):
            raise OSError(errno.EROFS, 'application bundles are read-only')
        return relative

    def access(self, name, mode):
        if mode & ~(os.R_OK | os.W_OK | os.X_OK):
            raise OSError(errno.EINVAL, 'invalid guest access mode')
        if not name:
            raise OSError(errno.ENOENT, 'empty guest file name')
        path = self.path(name)
        info = path.stat()
        if mode & os.W_OK:
            base = self.base_path(name, follow_final=True)
            self._writable_relative_path(base)
            if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                raise OSError(errno.ENOTSUP, 'unsupported guest data volume file type')
            # The mounted firmware can supply writable data files through the overlay.
            default_owner = (info.st_uid, info.st_gid) if path == base else (501, 501)
            user, group = self.data_volume.owners.get((info.st_dev, info.st_ino), default_owner)
            shift = 6 if user == 501 else 3 if group == 501 else 0
            permitted = (info.st_mode >> shift) & 0o7
            if mode & ~permitted:
                raise OSError(errno.EACCES, 'guest data volume permissions deny access')
        elif not os.access(path, mode):
            raise OSError(errno.EACCES, 'guest file permissions deny access')

    def writable_path(self, name, *, follow_final=True):
        base = self.base_path(name, follow_final=follow_final)
        relative = self._writable_relative_path(base)
        if not self.path(str(Path(name).parent)).is_dir():
            raise OSError(errno.ENOENT, 'missing guest directory')
        overlay = self.data_volume.writable_root()
        change = overlay / relative
        target = change.resolve() if follow_final else change.parent.resolve()
        if not target.is_relative_to(overlay.resolve()):
            raise OSError(errno.ENOENT, 'outside guest data volume')
        change.parent.mkdir(parents=True, exist_ok=True)
        return base, change

    def mkdir(self, name, mode):
        if os.path.lexists(self.path(name, follow_final=False)):
            raise OSError(errno.EEXIST, 'guest directory already exists')
        base, change = self.writable_path(name)
        mode &= 0o777
        change.mkdir(mode=mode)
        change.chmod(mode)
        self.data_volume.removed.discard(base.relative_to(self.root))

    def unlink(self, name):
        path = self.path(name, follow_final=False)
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            raise OSError(errno.EPERM, 'unlink does not remove a directory')
        base, change = self.writable_path(name, follow_final=False)
        if path == change:
            change.unlink()
        if os.path.lexists(base):
            self.data_volume.removed.add(base.relative_to(self.root))

    def rmdir(self, name):
        path = self.path(name, follow_final=False)
        if not stat.S_ISDIR(path.lstat().st_mode):
            raise OSError(errno.ENOTDIR, 'guest path is not a directory')
        base, change = self.writable_path(name, follow_final=False)
        if len(self.directory_entries(name)) > 2:
            raise OSError(errno.ENOTEMPTY, 'guest directory is not empty')
        if path == change:
            change.rmdir()
        if base.is_dir():
            self.data_volume.removed.add(base.relative_to(self.root))

    def rename(self, old_name, new_name):
        source = self.path(old_name, follow_final=False)
        info = source.lstat()
        old_base, old_change = self.writable_path(old_name, follow_final=False)
        new_base, new_change = self.writable_path(new_name, follow_final=False)
        if old_change == new_change:
            return
        if source.is_symlink() or (source.is_dir() and old_base.is_dir()):
            raise OSError(errno.ENOTSUP, 'rename of this guest path is unsupported')
        destination = self.path(new_name, follow_final=False)
        if destination.exists() and destination.is_dir() != source.is_dir():
            raise OSError(errno.ENOTDIR if source.is_dir() else errno.EISDIR, 'mismatched guest file types')
        if source == old_base:
            shutil.copyfile(source, old_change)
            created = old_change.stat()
            self.data_volume.owners[created.st_dev, created.st_ino] = self.owner(info)
        os.replace(old_change, new_change)
        if old_base.exists():
            self.data_volume.removed.add(old_base.relative_to(self.root))
        self.data_volume.removed.discard(new_base.relative_to(self.root))

    def link(self, old_name, new_name):
        """A second name for a file; both names live in the data volume afterwards."""
        source = self.path(old_name)
        info = source.stat()
        if stat.S_ISDIR(info.st_mode):
            raise OSError(errno.EPERM, 'a guest directory cannot be linked')
        if os.path.lexists(self.path(new_name, follow_final=False)):
            raise OSError(errno.EEXIST, 'guest file already exists')
        old_base, old_change = self.writable_path(old_name)
        new_base, new_change = self.writable_path(new_name, follow_final=False)
        if not old_change.exists():
            shutil.copyfile(source, old_change)
            created = old_change.stat()
            self.data_volume.owners[created.st_dev, created.st_ino] = self.owner(info)
        os.link(old_change, new_change)
        self.data_volume.removed.discard(new_base.relative_to(self.root))

    def owner(self, info):
        return self.data_volume.owners.get((info.st_dev, info.st_ino), (info.st_uid, info.st_gid))

    def chown(self, name, user, group):
        base, change = self.writable_path(name)
        info = (change if change.exists() else base).stat()
        if user not in (501, 0xffffffff) or group not in (501, 0xffffffff):
            raise OSError(errno.EPERM, 'guest process only has mobile user credentials')
        old_user, old_group = self.owner(info)
        self.data_volume.owners[info.st_dev, info.st_ino] = (old_user if user == 0xffffffff else user,
                                                            old_group if group == 0xffffffff else group)

    def chmod(self, name, mode):
        source = self.path(name)
        info = source.stat()
        base, change = self.writable_path(name)
        if source == base:
            if stat.S_ISDIR(info.st_mode):
                change.mkdir()
            else:
                shutil.copyfile(source, change)
            created = change.stat()
            self.data_volume.owners[created.st_dev, created.st_ino] = self.owner(info)
        change.chmod(mode & 0o777)

    def utimes(self, name, times):
        source = self.path(name)
        info = source.stat()
        base, change = self.writable_path(name)
        if source == base:
            if stat.S_ISDIR(info.st_mode):
                change.mkdir()
                shutil.copymode(source, change)
            elif stat.S_ISREG(info.st_mode):
                shutil.copy(source, change)
            else:
                raise OSError(errno.ENOTSUP, 'utimes requires a guest file or directory')
            copied = change.stat()
            self.data_volume.owners[copied.st_dev, copied.st_ino] = self.owner(info)
        if times is None:
            os.utime(change)
        else:
            os.utime(change, ns=times)

    def open_readable(self, name, path):
        if self.shared_volume:
            # Give all descriptors for a mutable file the same inode, even if
            # a read-only guest opens the firmware copy before the first writer.
            if path.is_relative_to(self.root):
                try:
                    self._writable_relative_path(path)
                except OSError as error:
                    if error.errno != errno.EROFS:
                        raise
                else:
                    _, change = self.writable_path(name)
                    info = path.stat()
                    with NamedTemporaryFile(dir=change.parent, delete=False) as temporary:
                        staged = Path(temporary.name)
                    try:
                        shutil.copy2(path, staged)
                        staged.replace(change)
                    finally:
                        staged.unlink(missing_ok=True)
                    created = change.stat()
                    self.data_volume.owners[created.st_dev, created.st_ino] = self.owner(info)
                    path = change
        file = path.open('rb')
        if self.shared_volume and self.overlay is not None and path.is_relative_to(Path(self.overlay.name)):
            self.data_files.add(file)
        return file

    def open_writable(self, name, flags, mode):
        base, change = self.writable_path(name)
        relative = base.relative_to(self.root)
        has_base = relative not in self.data_volume.removed
        if (has_base and base.is_dir()) or change.is_dir():
            raise OSError(errno.EISDIR, 'guest path is a directory')
        if has_base and base.exists() and flags & os.O_CREAT and flags & os.O_EXCL:
            raise OSError(errno.EEXIST, 'guest file already exists')
        if has_base and base.is_file() and not change.exists():
            if flags & os.O_TRUNC:
                change.touch(mode=base.stat().st_mode & 0o777)
            else:
                shutil.copyfile(base, change)
        # Guest creation modes must not inherit the host process's umask.
        created = flags & os.O_CREAT and not change.exists()
        mode &= 0o777
        fd = os.open(change, flags, mode)
        if created:
            try:
                os.fchmod(fd, mode)
            except OSError:
                os.close(fd)
                raise
        self.data_volume.removed.discard(relative)
        access = flags & os.O_ACCMODE
        file = os.fdopen(fd, ('rb', 'wb', 'r+b')[access], buffering=0)
        if self.shared_volume:
            self.data_files.add(file)
        return file


class GuestDirectory(io.RawIOBase):
    def __init__(self, filesystem, name, path):
        super().__init__()
        self.filesystem = filesystem
        self.name = filesystem.absolute_name(name)
        self.path = path
        self.entries = None
        self.cursor = 0

    def read(self, size):
        raise OSError(errno.EISDIR, 'use getdirentries for guest directories')

    def read_entries(self, capacity, wide):
        if self.entries is None:
            self.entries = self.filesystem.directory_entries(self.name)
        position = self.cursor
        data = bytearray()
        header = struct.Struct('<QQHHB' if wide else '<IHBB')
        while self.cursor < len(self.entries):
            name, info = self.entries[self.cursor]
            encoded = os.fsencode(name)
            size = (header.size + len(encoded) + 1 + 3) & -4
            if len(data) + size > capacity:
                if not data:
                    raise OSError(errno.EINVAL, 'directory entry buffer too small')
                break
            kind = stat.S_IFMT(info.st_mode) >> 12
            if wide:
                data.extend(header.pack(info.st_ino, self.cursor + 1, size, len(encoded), kind))
            else:
                data.extend(header.pack(info.st_ino & 0xffffffff, size, kind, len(encoded)))
            data.extend(encoded)
            data.extend(bytes(size - header.size - len(encoded)))
            self.cursor += 1
        return data, position
