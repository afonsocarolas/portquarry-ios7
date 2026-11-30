use portquarry_runtime::{prepare_photo_device, Firmware};
use std::io;
use std::path::Path;

fn main() -> io::Result<()> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let [root, data] = args.as_slice() else {
        return Err(io::Error::other(
            "usage: photo-device-smoke FIRMWARE_ROOT DATA_DIRECTORY",
        ));
    };
    let mut firmware = Firmware::read(Path::new(root))?;
    firmware.mount_user_data(Path::new(data))?;
    prepare_photo_device(firmware, std::env::var_os("PQ_TRACE").is_some())?;
    println!("PASS: original checkpointd verified the photo device cache");
    Ok(())
}
