use portquarry_runtime::{DisplayFrame, Firmware, Process, TouchPhase};
use std::fs;
use std::io::{self, Write};
use std::path::Path;
use std::process::Command;
use std::time::{Duration, Instant};

const CAMERA: &str = "/Applications/Camera.app/Camera";
const PHOTOS: &str = "/Applications/MobileSlideShow.app/MobileSlideShow";
const BUDGET: u64 = 4_000_000_000;

fn main() -> io::Result<()> {
    let arguments: Vec<_> = std::env::args_os().skip(1).collect();
    let [root, output] = arguments.as_slice() else {
        return Err(io::Error::other("usage: camera-smoke FIRMWARE_ROOT OUTPUT"));
    };
    let (root, output) = (Path::new(root), Path::new(output));
    fs::create_dir_all(output)?;
    let scratch = tempfile::tempdir_in(output)?;
    let data = scratch.path().join("device");
    let mut camera = open(root, &data, CAMERA)?;
    let deadline = Instant::now() + Duration::from_secs(45);
    loop {
        if let Some(frame) = render(&mut camera)? {
            if shows_bars(&frame) {
                save_frame(output, "viewfinder", &frame)?;
                break;
            }
        }
        if Instant::now() >= deadline {
            return Err(io::Error::other(
                "the original Camera did not show the preview",
            ));
        }
    }
    println!("PASS: the original Camera opened its iris on the moving preview");
    camera.queue_touch(TouchPhase::Down, 160.0, 455.0);
    let hold = Instant::now() + Duration::from_millis(350);
    while Instant::now() < hold {
        render(&mut camera)?;
    }
    camera.queue_touch(TouchPhase::Up, 160.0, 455.0);

    let media = data.join("mobile/Media");
    let deadline = Instant::now() + Duration::from_secs(45);
    let (file, photo) = loop {
        if let Some(file) = indexed_photo(&media)? {
            let jpeg = fs::read(media.join("DCIM/100APPLE").join(&file))?;
            if jpeg.len() > 4_000
                && jpeg.starts_with(b"\xff\xd8\xff")
                && jpeg.ends_with(b"\xff\xd9")
            {
                break (file, jpeg);
            }
        }
        if Instant::now() >= deadline {
            return Err(io::Error::other("assetsd did not index a complete JPEG"));
        }
        render(&mut camera)?;
    };
    fs::write(output.join(&file), &photo)?;
    drop(camera);
    println!(
        "PASS: assetsd saved and indexed {file} ({} bytes)",
        photo.len(),
    );

    reopen_photos(root, output, &data)
}

fn reopen_photos(root: &Path, output: &Path, data: &Path) -> io::Result<()> {
    let mut photos = open(root, data, PHOTOS)?;
    let deadline = Instant::now() + Duration::from_secs(45);
    loop {
        if let Some(frame) = render(&mut photos)? {
            // Camera Roll is visible as a dark title and chevron on the first list row.
            let title = count_pixels(&frame, [18, 164, 224, 204], |p| p.iter().all(|&v| v < 60));
            let chevron =
                count_pixels(&frame, [600, 165, 622, 200], |p| p.iter().all(|&v| v < 155));
            if title > 700 && chevron > 75 {
                save_frame(output, "photos-camera-roll", &frame)?;
                break;
            }
        }
        if Instant::now() >= deadline {
            return Err(io::Error::other(
                "Photos did not show Camera Roll after restart",
            ));
        }
    }
    println!("PASS: a fresh Photos process listed Camera Roll");
    Ok(())
}

fn open(root: &Path, data: &Path, program: &str) -> io::Result<Process> {
    let mut firmware = Firmware::read(root)?;
    firmware.mount_user_data(data)?;
    let image = firmware.executable(Path::new(program))?;
    let entry = image
        .entry
        .ok_or_else(|| io::Error::other("no app entry"))?;
    let mut app = Process::load_from_firmware(
        firmware,
        &image,
        &[program.as_bytes(), b"-RegisterForSystemEvents", b"YES"],
        &[],
    )?;
    app.start_ios6_window_server(
        entry,
        120_000_000,
        &mut io::sink(),
        &mut io::stderr(),
        false,
    )?;
    Ok(app)
}

fn render(app: &mut Process) -> io::Result<Option<DisplayFrame>> {
    match app.run_to_uikit_frame(
        BUDGET,
        Duration::from_millis(400),
        &mut io::sink(),
        &mut io::stderr(),
        false,
    ) {
        Ok(frame) => Ok(Some(frame)),
        Err(error) if error.kind() == io::ErrorKind::TimedOut => Ok(None),
        Err(error) => Err(error),
    }
}

fn save_frame(output: &Path, name: &str, frame: &DisplayFrame) -> io::Result<()> {
    let mut file = fs::File::create(output.join(format!("{name}.ppm")))?;
    write!(file, "P6\n{} {}\n255\n", frame.width, frame.height)?;
    file.write_all(&frame.rgb)
}

fn shows_bars(frame: &DisplayFrame) -> bool {
    let dark = [20, 200, 440, 620]
        .into_iter()
        .filter(|&x| pixel(frame, x, 900).iter().all(|&v| v < 90))
        .count();
    dark >= 3 && count_color(frame, [20, 200, 620, 800]) > 200_000
}

fn count_color(frame: &DisplayFrame, region: [usize; 4]) -> usize {
    count_pixels(frame, region, |channels| {
        channels.iter().any(|&v| v > 200) && channels.iter().any(|&v| v < 60)
    })
}

fn count_pixels(frame: &DisplayFrame, region: [usize; 4], test: impl Fn(&[u8]) -> bool) -> usize {
    let [left, top, right, bottom] = region;
    (top..bottom)
        .map(|y| (left..right).filter(|&x| test(pixel(frame, x, y))).count())
        .sum()
}

fn pixel(frame: &DisplayFrame, x: usize, y: usize) -> &[u8] {
    let start = (y * frame.width as usize + x) * 3;
    &frame.rgb[start..start + 3]
}

fn indexed_photo(media: &Path) -> io::Result<Option<String>> {
    let db = media.join("PhotoData/Photos.sqlite");
    if !db.is_file() {
        return Ok(None);
    }
    let output = Command::new("sqlite3")
        .arg("-readonly")
        .arg(db)
        .arg("SELECT ZFILENAME FROM ZGENERICASSET WHERE ZDIRECTORY='DCIM/100APPLE' AND ZWIDTH=480 AND ZHEIGHT=640 AND ZCOMPLETE=1;")
        .output()?;
    let filename = String::from_utf8(output.stdout).map_err(io::Error::other)?;
    let filename = filename.trim();
    Ok((output.status.success()
        && filename.starts_with("IMG_")
        && filename.ends_with(".JPG")
        && !filename.contains(['/', '\n']))
    .then(|| filename.to_owned()))
}
