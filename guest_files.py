"""Read the firmware and keep guest writes in a temporary data volume."""
import errno
import io
import os
import shutil
import stat
import struct
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import NAMESPACE_URL, uuid5


USER_APPLICATIONS = '/var/mobile/Applications'


def app_paths(app):
    identifier = str(uuid5(NAMESPACE_URL, f'portquarry:{app.identifier}')).upper()
    container = f'{USER_APPLICATIONS}/{identifier}'
    return container, f'{container}/{app.path.name}'


class GuestFiles:
    def __init__(self, root):
        self.root = root.resolve(strict=True) if root is not None else None
        self.cwd = '/'
        self.overlay = None
        self.owners = {}
        self.removed = set()
        self.app_bundles = set()

    def close(self):
        if self.overlay is not None:
            self.overlay.cleanup()

    def base_path(self, name, *, follow_final):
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
            if os.path.lexists(change) or relative in self.removed:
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
        self.mkdir(container, 0o700)
        for name in ('Documents', 'Library', 'Library/Preferences', 'Library/Caches', 'tmp'):
            self.mkdir(f'{container}/{name}', 0o700)
        base, destination = self.writable_path(bundle)
        shutil.copytree(app.path, destination, symlinks=True)
        self.app_bundles.add(base)
        return container, bundle

    def directory_entries(self, name):
        base = self.base_path(name, follow_final=True)
        visible = self.path(name)
        paths = {item.name: item for item in base.iterdir()
                 if item.relative_to(self.root) not in self.removed} if base.is_dir() else {}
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
        if any(base.is_relative_to(bundle) or bundle.is_relative_to(base) for bundle in self.app_bundles):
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
            user, group = self.owners.get((info.st_dev, info.st_ino), default_owner)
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
        if self.overlay is None:
            self.overlay = TemporaryDirectory(prefix='portquarry-fs-')
        change = Path(self.overlay.name) / relative
        change.parent.mkdir(parents=True, exist_ok=True)
        return base, change

    def mkdir(self, name, mode):
        if os.path.lexists(self.path(name, follow_final=False)):
            raise OSError(errno.EEXIST, 'guest directory already exists')
        base, change = self.writable_path(name)
        mode &= 0o777
        change.mkdir(mode=mode)
        change.chmod(mode)
        self.removed.discard(base.relative_to(self.root))

    def unlink(self, name):
        path = self.path(name, follow_final=False)
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            raise OSError(errno.EPERM, 'unlink does not remove a directory')
        base, change = self.writable_path(name, follow_final=False)
        if path == change:
            change.unlink()
        if os.path.lexists(base):
            self.removed.add(base.relative_to(self.root))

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
            self.removed.add(base.relative_to(self.root))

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
            self.owners[old_change.stat().st_dev, old_change.stat().st_ino] = self.owner(info)
        os.replace(old_change, new_change)
        if old_base.exists():
            self.removed.add(old_base.relative_to(self.root))
        self.removed.discard(new_base.relative_to(self.root))

    def owner(self, info):
        return self.owners.get((info.st_dev, info.st_ino), (info.st_uid, info.st_gid))

    def chown(self, name, user, group):
        base, change = self.writable_path(name)
        info = (change if change.exists() else base).stat()
        if user not in (501, 0xffffffff) or group not in (501, 0xffffffff):
            raise OSError(errno.EPERM, 'guest process only has mobile user credentials')
        old_user, old_group = self.owner(info)
        self.owners[info.st_dev, info.st_ino] = (old_user if user == 0xffffffff else user,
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
            self.owners[created.st_dev, created.st_ino] = self.owner(info)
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
            self.owners[copied.st_dev, copied.st_ino] = self.owner(info)
        if times is None:
            os.utime(change)
        else:
            os.utime(change, ns=times)

    def open_writable(self, name, flags, mode):
        base, change = self.writable_path(name)
        relative = base.relative_to(self.root)
        has_base = relative not in self.removed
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
        self.removed.discard(relative)
        access = flags & os.O_ACCMODE
        return os.fdopen(fd, ('rb', 'wb', 'r+b')[access], buffering=0)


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
