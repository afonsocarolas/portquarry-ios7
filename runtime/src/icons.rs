use crate::Firmware;
use flate2::read::DeflateDecoder;
use plist::{Dictionary, Value};
use std::collections::HashMap;
use std::ffi::OsStr;
use std::fs::{self, File};
use std::io::{self, Read, Write};
use std::path::Path;

const CACHE: &str = "/var/mobile/Library/Caches/com.apple.IconsCache";
const SYSTEM_VERSION: &str = "/System/Library/CoreServices/SystemVersion.plist";
const WIDTH: usize = 118;
const HEIGHT: usize = 120;
const STRIDE: usize = 512;
const OFFSET: usize = 64;
const PIXEL_SIZE: usize = 4;
const ROW_BYTES: usize = WIDTH * PIXEL_SIZE;
const FORMAT: u32 = 0x2002; // 32-bit little-endian, premultiplied alpha first.
const MAX_IMAGE: u64 = 1024 * 1024;
const SIGNATURE: &[u8] = b"\x89PNG\r\n\x1a\n";

pub(crate) fn prepare(firmware: &Firmware) -> io::Result<()> {
    let cache = Path::new(CACHE);
    fs::create_dir_all(firmware.writable(cache, true)?)?;
    let version = fs::read(firmware.resolve(Path::new(SYSTEM_VERSION))?)?;
    write_missing(firmware, &cache.join("__system_version_info__"), &version)?;

    for (id, info) in firmware.application_inventory()? {
        if Path::new(&id).file_name() != Some(OsStr::new(&id)) || id.contains('\0') {
            continue;
        }
        let targets =
            [15, 25].map(|role| cache.join(format!("{id}_defaultRole-defaultIcon-{role}")));
        if targets
            .iter()
            .all(|path| firmware.resolve(path).is_ok_and(|file| file.is_file()))
        {
            continue;
        }
        let Some(info) = info.as_dictionary() else {
            continue;
        };
        if let Some(bitmap) = application_bitmap(firmware, info) {
            for target in &targets {
                write_missing(firmware, target, &bitmap)?;
            }
        }
    }
    Ok(())
}

fn application_bitmap(firmware: &Firmware, info: &Dictionary) -> Option<Vec<u8>> {
    let path = Path::new(info.get("Path")?.as_string()?);
    let assets: HashMap<_, _> = firmware
        .resolve(path)
        .ok()?
        .read_dir()
        .ok()?
        .flatten()
        .filter_map(|entry| {
            let name = entry.file_name().into_string().ok()?;
            Some((name.to_ascii_lowercase(), name))
        })
        .collect();
    let mut candidates = [
        "icon@2x~iphone.png",
        "icon@2x.png",
        "icon-57@2x.png",
        "icon-celsius@2x.png",
    ]
    .map(str::to_owned)
    .to_vec();
    if let Some(declared) = info
        .get("CFBundleIcons")
        .and_then(Value::as_dictionary)
        .and_then(|icons| icons.get("CFBundlePrimaryIcon"))
        .and_then(Value::as_dictionary)
        .and_then(|icon| icon.get("CFBundleIconFiles"))
        .and_then(Value::as_array)
    {
        for name in declared.iter().filter_map(Value::as_string) {
            let stem = name.to_ascii_lowercase();
            let stem = stem.strip_suffix(".png").unwrap_or(&stem);
            if stem.ends_with("@2x~iphone") && Path::new(stem).file_name() == Some(OsStr::new(stem))
            {
                candidates.push(format!("{stem}.png"));
            }
        }
    }
    candidates
        .iter()
        .filter_map(|name| assets.get(name))
        .find_map(|name| {
            let path = firmware.resolve(&path.join(name)).ok()?;
            let file = File::open(path).ok()?;
            let mut image = Vec::new();
            file.take(MAX_IMAGE + 1).read_to_end(&mut image).ok()?;
            if image.len() as u64 > MAX_IMAGE {
                return None;
            }
            bitmap(&image)
        })
}

fn write_missing(firmware: &Firmware, path: &Path, bytes: &[u8]) -> io::Result<()> {
    let target = firmware.writable(path, false)?;
    if target.symlink_metadata().is_ok() {
        return Ok(());
    }
    let mut temporary = tempfile::NamedTempFile::new_in(target.parent().unwrap())?;
    temporary.write_all(bytes)?;
    match temporary.persist_noclobber(target) {
        Ok(_) => Ok(()),
        Err(failure) if failure.error.kind() == io::ErrorKind::AlreadyExists => Ok(()),
        Err(failure) => Err(failure.error),
    }
}

fn bitmap(image: &[u8]) -> Option<Vec<u8>> {
    let mut chunks = image.strip_prefix(SIGNATURE)?;
    let mut cgbi = false;
    let mut rgba8 = false;
    let mut end = false;
    let mut compressed = Vec::new();
    while chunks.len() >= 12 {
        let length = u32::from_be_bytes(chunks[..4].try_into().ok()?) as usize;
        let (chunk, rest) = chunks.split_at_checked(12usize.checked_add(length)?)?;
        let data = &chunk[8..8 + length];
        match &chunk[4..8] {
            b"CgBI" => cgbi = true,
            b"IHDR" => {
                let dimensions = [WIDTH as u32, HEIGHT as u32].map(u32::to_be_bytes);
                rgba8 = data.len() == 13
                    && data[..4] == dimensions[0]
                    && data[4..8] == dimensions[1]
                    && data[8..] == [8, 6, 0, 0, 0];
            }
            b"IDAT" => compressed.extend_from_slice(data),
            b"IEND" => {
                end = true;
                break;
            }
            _ => (),
        }
        chunks = rest;
    }
    if !cgbi || !rgba8 || !end {
        return None;
    }
    let mut source = DeflateDecoder::new(compressed.as_slice());
    let mut pixels = vec![0; OFFSET + STRIDE * HEIGHT];
    let words = [
        OFFSET as u32,
        WIDTH as u32,
        HEIGHT as u32,
        STRIDE as u32,
        8,
        32,
        FORMAT,
    ];
    for (word, position) in words.into_iter().zip(pixels.chunks_exact_mut(4)) {
        position.copy_from_slice(&word.to_le_bytes());
    }
    let mut previous = [0; ROW_BYTES];
    let mut input = [0; ROW_BYTES + 1];
    for row in pixels[OFFSET..].chunks_exact_mut(STRIDE) {
        source.read_exact(&mut input).ok()?;
        unfilter(&mut input, &previous)?;
        previous.copy_from_slice(&input[1..]);
        row[..ROW_BYTES].copy_from_slice(&previous);
    }
    if source.read(&mut [0]).ok()? == 0 {
        Some(pixels)
    } else {
        None
    }
}

fn unfilter(input: &mut [u8; ROW_BYTES + 1], previous: &[u8; ROW_BYTES]) -> Option<()> {
    let (filter, row) = input.split_first_mut()?;
    if *filter > 4 {
        return None;
    }
    for index in 0..row.len() {
        let left = index
            .checked_sub(PIXEL_SIZE)
            .map_or(0, |column| row[column]);
        let above = previous[index];
        let add = match *filter {
            0 => 0,
            1 => left,
            2 => above,
            3 => ((u16::from(left) + u16::from(above)) / 2) as u8,
            4 => {
                let corner = index
                    .checked_sub(PIXEL_SIZE)
                    .map_or(0, |column| previous[column]);
                paeth(left, above, corner)
            }
            _ => unreachable!(),
        };
        row[index] = row[index].wrapping_add(add);
    }
    Some(())
}

fn paeth(left: u8, above: u8, corner: u8) -> u8 {
    let (a, b, c) = (i16::from(left), i16::from(above), i16::from(corner));
    let prediction = a + b - c;
    let (a_distance, b_distance, c_distance) = (
        (prediction - a).abs(),
        (prediction - b).abs(),
        (prediction - c).abs(),
    );
    if a_distance <= b_distance && a_distance <= c_distance {
        left
    } else if b_distance <= c_distance {
        above
    } else {
        corner
    }
}
