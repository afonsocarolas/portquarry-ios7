use std::cell::Cell;
use std::fs::OpenOptions;
use std::io::{self, Read, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};

#[derive(Default)]
pub(crate) struct WifiState {
    path: Option<PathBuf>,
    powered: Cell<Option<bool>>,
}

impl WifiState {
    pub(crate) fn mount(volume: &Path) -> io::Result<Self> {
        let path = volume.join(".portquarry-wifi");
        let powered = match OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(&path)
        {
            Ok(file) if file.metadata()?.is_file() => {
                let mut saved = Vec::with_capacity(5);
                file.take(5).read_to_end(&mut saved)?;
                match saved.as_slice() {
                    b"on\n" => Some(true),
                    b"off\n" => Some(false),
                    _ => None,
                }
            }
            Ok(_) => None,
            Err(error)
                if error.kind() == io::ErrorKind::NotFound
                    || error.raw_os_error() == Some(libc::ELOOP) =>
            {
                None
            }
            Err(error) => return Err(error),
        };
        Ok(Self {
            path: Some(path),
            powered: Cell::new(powered),
        })
    }

    pub(crate) fn powered(&self, default: bool) -> bool {
        self.powered.get().unwrap_or(default)
    }

    pub(crate) fn set_power(&self, powered: bool) -> io::Result<()> {
        if self.powered.get() == Some(powered) {
            return Ok(());
        }
        if let Some(path) = &self.path {
            let mut staged = tempfile::NamedTempFile::new_in(path.parent().unwrap())?;
            staged.write_all(if powered { b"on\n" } else { b"off\n" })?;
            staged.persist(path)?;
        }
        self.powered.set(Some(powered));
        Ok(())
    }
}
