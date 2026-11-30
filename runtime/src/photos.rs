use crate::checkpoint::prepare_photo_device;
use crate::mach::ASSETSD;
use crate::{Firmware, Process};
use std::io;
use std::path::Path;
use std::time::Duration;

const SERVICES: &[&[u8]] = &[
    b"com.apple.PersistentURLTranslator.Gatekeeper",
    b"com.apple.assetsd.changehub",
    b"com.apple.assetsd.keepDaemonAlive",
    b"com.apple.assetsd.messagingServer",
    b"com.apple.assetsd.notificationServer",
];

pub fn start_photo_daemon(firmware: Firmware, trace: bool) -> io::Result<Process> {
    let firmware = prepare_photo_device(firmware, trace)?;
    let image = firmware.executable(Path::new(ASSETSD))?;
    let mut assetsd = Process::load_from_firmware(firmware, &image, &[ASSETSD.as_bytes()], &[])?;
    assetsd.wait_for_services(SERVICES, Duration::from_secs(35), trace)?;
    Ok(assetsd)
}
