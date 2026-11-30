use portquarry_runtime::macho::{FileType, Image};
use portquarry_runtime::{Firmware, Process};
use std::io::{self, Write};
use std::path::Path;
use std::process::ExitCode;

#[derive(Clone, Copy)]
enum Startup {
    Normal,
    Entry(u32),
    WindowServer { entry: u32, stop: bool },
}

fn main() -> ExitCode {
    match command() {
        Ok(status) => ExitCode::from(status),
        Err(error) => {
            eprintln!("portquarry-runtime: {error}");
            ExitCode::FAILURE
        }
    }
}

fn command() -> io::Result<u8> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let [command, args @ ..] = args.as_slice() else {
        return Err(usage());
    };
    if command == "run-firmware" {
        let (startup, args) = match args {
            [flag, rest @ ..]
                if flag == "--stop-at-entry"
                    || flag == "--window-server"
                    || flag == "--stop-at-window-server" =>
            {
                (Some(flag), rest)
            }
            _ => (None, args),
        };
        let (image_path, args) = match args {
            [flag, image, rest @ ..] if flag == "--image" => (Some(Path::new(image)), rest),
            _ => (None, args),
        };
        let [path, guest_args @ ..] = args else {
            return Err(usage());
        };
        let [executable, ..] = guest_args else {
            return Err(usage());
        };
        let firmware = Firmware::read(Path::new(path))?;
        let image = match image_path {
            Some(image) => Image::read(image)?,
            None => firmware.executable(Path::new(executable))?,
        };
        let startup = match startup {
            Some(flag) => {
                let entry = image
                    .entry
                    .ok_or_else(|| io::Error::other("no ARM executable entry"))?;
                if flag == "--stop-at-entry" {
                    Startup::Entry(entry)
                } else {
                    Startup::WindowServer {
                        entry,
                        stop: flag == "--stop-at-window-server",
                    }
                }
            }
            None => Startup::Normal,
        };
        let argv: Vec<_> = guest_args
            .iter()
            .map(|value| value.as_encoded_bytes())
            .collect();
        return run(
            Process::load_from_firmware(firmware, &image, &argv, &[])?,
            startup,
        );
    }
    let [path, guest_args @ ..] = args else {
        return Err(usage());
    };
    if command != "run" && (command != "inspect" || !guest_args.is_empty()) {
        return Err(usage());
    }
    let path = Path::new(path);
    let image = Image::read(path)
        .map_err(|error| io::Error::other(format!("{}: {error}", path.display())))?;
    if command == "inspect" {
        let mut stdout = io::stdout().lock();
        let file_type = match image.file_type {
            FileType::Executable => "MH_EXECUTE",
            FileType::DynamicLinker => "MH_DYLINKER",
        };
        writeln!(stdout, "{} ({file_type})", path.display())?;
        if let Some(entry) = image.entry {
            writeln!(stdout, "  entry {entry:#010x}")?;
        }
        if let Some(dyld) = &image.interpreter {
            writeln!(stdout, "  interpreter {dyld}")?;
        }
        for segment in &image.segments {
            writeln!(
                stdout,
                "  {:<12} {:#010x} size={:#x} file={:#x} prot={}",
                segment.name,
                segment.address,
                segment.size,
                segment.file.len(),
                segment.protection
            )?;
        }
        return Ok(0);
    }
    let argv: Vec<_> = args.iter().map(|value| value.as_encoded_bytes()).collect();
    run(Process::load(&image, &argv, &[])?, Startup::Normal)
}

fn run(mut guest: Process, startup: Startup) -> io::Result<u8> {
    let mut stdout = io::stdout().lock();
    let mut stderr = io::stderr().lock();
    let trace = std::env::var_os("PQ_TRACE").is_some();
    if let Startup::WindowServer { entry, stop } = startup {
        guest.start_ios6_window_server(entry, 120_000_000, &mut stdout, &mut stderr, trace)?;
        if stop {
            stdout.flush()?;
            return Ok(0);
        }
    }
    let stop_at = match startup {
        Startup::Entry(entry) => Some(entry),
        _ => None,
    };
    let status = guest.run(120_000_000, &mut stdout, &mut stderr, trace, stop_at)?;
    stdout.flush()?;
    Ok(status)
}

fn usage() -> io::Error {
    io::Error::new(
        io::ErrorKind::InvalidInput,
        "usage: portquarry-runtime inspect MACH-O | run MACH-O [ARG ...] | run-firmware [--stop-at-entry | --window-server | --stop-at-window-server] [--image MACH-O] ROOT /EXECUTABLE [ARG ...]",
    )
}
