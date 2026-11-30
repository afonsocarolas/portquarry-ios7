use crate::checkpoint::prepare_photo_device;
use crate::mach::ASSETSD;
use crate::{Firmware, Process};
use sha2::{Digest, Sha256};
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

const PHOTOS: &[u8] = b"/Applications/MobileSlideShow.app/MobileSlideShow";
const PHOTOS_SHA256: &str = "0f8ee34d952491514437b7463a9d3410f065ece26ad954a831fb7dc5fc53db2f";

pub(crate) fn supports(program: &[u8], image: &[u8]) -> bool {
    program == PHOTOS && format!("{:x}", Sha256::digest(image)) == PHOTOS_SHA256
}

pub fn start_photo_daemon(firmware: Firmware, trace: bool) -> io::Result<Process> {
    start_photo_daemon_as(firmware, crate::process::PID, trace)
}

pub(crate) fn start_photo_daemon_as(
    firmware: Firmware,
    pid: u32,
    trace: bool,
) -> io::Result<Process> {
    let firmware = prepare_photo_device(firmware, trace)?;
    let image = firmware.executable(Path::new(ASSETSD))?;
    let mut assetsd =
        Process::load_firmware_task(firmware, &image, &[ASSETSD.as_bytes()], &[], pid)?;
    assetsd.wait_for_services(SERVICES, Duration::from_secs(35), trace)?;
    Ok(assetsd)
}
