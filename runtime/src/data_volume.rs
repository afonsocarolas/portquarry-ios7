use plist::{Dictionary, Value};
use std::fs::{self, File};
use std::io;
use std::os::unix::fs::{symlink, PermissionsExt};
use std::path::{Path, PathBuf};

pub(crate) fn initialize(source: Option<&Path>, destination: &Path) -> io::Result<()> {
    let staging = tempfile::Builder::new()
        .prefix(".portquarry-data-")
        .tempdir_in(destination.parent().unwrap())?;
    let mut links = Vec::new();
    if let Some(source) = source {
        copy_directory(source, staging.path(), &mut links)?;
    }
    for directory in [
        "mobile/Library/Preferences",
        "mobile/Library/Notes",
        "mobile/Library/SpringBoard",
        "run",
        "tmp",
    ] {
        fs::create_dir_all(staging.path().join(directory))?;
    }
    initialize_preferences(&staging.path().join("mobile/Library/Preferences"))?;
    // Preserve links after creating the default directories so no initialization write follows one.
    for (target, path) in links {
        symlink(target, path)?;
    }
    match fs::rename(staging.path(), destination) {
        // A concurrent first launch may already have installed its nonempty volume here.
        Err(error)
            if matches!(
                error.kind(),
                io::ErrorKind::AlreadyExists | io::ErrorKind::DirectoryNotEmpty
            ) && destination
                .symlink_metadata()
                .is_ok_and(|entry| entry.is_dir()) =>
        {
            Ok(())
        }
        result => result,
    }
}

fn copy_directory(
    source: &Path,
    destination: &Path,
    links: &mut Vec<(PathBuf, PathBuf)>,
) -> io::Result<()> {
    // Read directory entries from the immutable firmware. Links are copied without traversing them.
    for entry in fs::read_dir(source)? {
        let entry = entry?;
        let from = entry.path();
        let to = destination.join(entry.file_name());
        let kind = entry.file_type()?;
        if kind.is_dir() {
            fs::create_dir(&to)?;
            copy_directory(&from, &to, links)?;
        } else if kind.is_file() {
            fs::copy(&from, &to)?;
            let permissions = entry.metadata()?.permissions().mode();
            fs::set_permissions(
                to,
                fs::Permissions::from_mode((permissions & 0o777) | 0o600),
            )?;
        } else if kind.is_symlink() {
            links.push((fs::read_link(&from)?, to));
        }
    }
    Ok(())
}

fn initialize_preferences(preferences: &Path) -> io::Result<()> {
    let springboard: Dictionary = [
        "SBDisableCABlanking",
        "SBDisableIdleSleep",
        "SBDisableMailAutoLaunch",
        "SBDisablePhoneAutoLaunch",
        "SBDisablePhoneRelaunch",
    ]
    .into_iter()
    .map(|key| (key.to_owned(), Value::Boolean(true)))
    .collect();
    let setup: Dictionary = [
        ("SetupDone".to_owned(), Value::Boolean(true)),
        ("SetupVersion".to_owned(), Value::Integer(2.into())),
        ("SetupFinishedAllSteps".to_owned(), Value::Boolean(true)),
    ]
    .into_iter()
    .collect();
    for (filename, defaults) in [
        ("com.apple.purplebuddy.plist", setup),
        ("com.apple.springboard.plist", springboard),
    ] {
        let path = preferences.join(filename);
        // Preserve preferences in firmware exports that already include their own settings.
        match File::create_new(path) {
            Ok(file) => Value::Dictionary(defaults)
                .to_writer_xml(file)
                .map_err(io::Error::other)?,
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => (),
            Err(error) => return Err(error),
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use crate::Firmware;
    use std::fs;
    use std::io::ErrorKind;
    use std::os::unix::fs::symlink;
    use std::path::Path;

    #[test]
    fn seeds_a_volume_once_and_keeps_firmware_unchanged() {
        let workspace = tempfile::tempdir().unwrap();
        let root = workspace.path().join("firmware");
        let data = workspace.path().join("data");
        let version = root.join("System/Library/CoreServices");
        let prefs = root.join("private/var/mobile/Library/Preferences");
        fs::create_dir_all(&version).unwrap();
        fs::create_dir_all(&prefs).unwrap();
        fs::write(
            version.join("SystemVersion.plist"),
            "<plist><dict><key>ProductVersion</key><string>6.0</string><key>ProductBuildVersion</key><string>10A403</string></dict></plist>",
        )
        .unwrap();
        fs::write(prefs.join("example"), b"system default").unwrap();
        symlink("example", prefs.join("alias")).unwrap();
        let mut firmware = Firmware::read(&root).unwrap();
        let mut second = Firmware::read(&root).unwrap();
        firmware.mount_user_data(&data).unwrap();
        assert_eq!(
            second.mount_user_data(&data).unwrap_err().kind(),
            ErrorKind::WouldBlock
        );

        let preference = Path::new("/var/mobile/Library/Preferences/alias");
        let writable = firmware.writable(preference, true).unwrap();
        assert_eq!(fs::read(&writable).unwrap(), b"system default");
        fs::write(writable, b"device preference").unwrap();
        let setup = data.join("mobile/Library/Preferences/com.apple.purplebuddy.plist");
        let setup = plist::Value::from_file(setup).unwrap();
        assert_eq!(
            setup.as_dictionary().unwrap()["SetupDone"].as_boolean(),
            Some(true)
        );
        assert_eq!(fs::read(prefs.join("example")).unwrap(), b"system default");

        drop(firmware);
        second.mount_user_data(&data).unwrap();
        assert_eq!(
            fs::read(second.resolve(preference).unwrap()).unwrap(),
            b"device preference"
        );
    }
}
