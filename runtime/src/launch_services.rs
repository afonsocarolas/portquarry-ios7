use crate::bsd::MAX_IO;
use crate::macho::word;
use crate::{Firmware, Process};
use std::fs::File;
use std::io::{self, Read, Write};
use std::path::Path;
use std::time::Duration;

const EXECUTABLE: &str = "/usr/libexec/lsd";
const CACHE: &str = "/var/mobile/Library/Caches/com.apple.LaunchServices-045.csstore";
const SERVICE: &[u8] = b"com.apple.lsd";
const GET_STORE: u32 = 14007;
const STORE_MAGIC: [u8; 4] = [0xd0, 0xfa, 0xd0, 0xda];

pub fn prepare_launch_services(firmware: Firmware, trace: bool) -> io::Result<Firmware> {
    let cache = Path::new(CACHE);
    if firmware
        .resolve(cache)
        .and_then(File::open)
        .is_ok_and(|mut file| {
            let mut header = [0; 4];
            file.read_exact(&mut header).is_ok() && header == STORE_MAGIC
        })
    {
        crate::icons::prepare(&firmware)?;
        return Ok(firmware);
    }
    let path = firmware.writable(cache, true)?;
    let image = firmware.executable(Path::new(EXECUTABLE))?;
    let mut service = Process::load_from_firmware(firmware, &image, &[EXECUTABLE.as_bytes()], &[])?;
    let reply = service.run_to_service_reply(
        SERVICE,
        GET_STORE,
        1_500_000_000,
        Duration::from_secs(45),
        trace,
    )?;
    let bad_store = || {
        io::Error::new(
            io::ErrorKind::InvalidData,
            "invalid original LaunchServices store",
        )
    };
    if reply.len() != 1336
        || word(&reply, 0) != 0x80001200
        || word(&reply, 4) != 1336
        || word(&reply, 20) != GET_STORE + 100
    {
        return Err(bad_store());
    }
    let body = &reply[24..];
    let size = word(body, 8);
    let name = body[280..1304].split(|&byte| byte == 0).next().unwrap();
    if word(body, 0) != 1
        || body[15] != 1
        || name != CACHE.as_bytes()
        || !(4..=MAX_IO).contains(&size)
        || size != word(body, 1304)
    {
        return Err(bad_store());
    }
    let mut bytes = vec![0; size as usize];
    if !service.read_service_memory(word(body, 4), &mut bytes) || bytes[..4] != STORE_MAGIC {
        return Err(bad_store());
    }
    let mut temporary = tempfile::NamedTempFile::new_in(path.parent().unwrap())?;
    temporary.write_all(&bytes)?;
    temporary.persist(path).map_err(|error| error.error)?;
    let firmware = service
        .into_firmware()
        .ok_or_else(|| io::Error::other("LaunchServices has no firmware"))?;
    // On a cold database build, lsd clears the icon cache itself.
    crate::icons::prepare(&firmware)?;
    Ok(firmware)
}
