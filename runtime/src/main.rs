use portquarry_runtime::macho::{FileType, Image};
use portquarry_runtime::{Firmware, Process};
use std::io::{self, Write};
use std::path::Path;
use std::process::ExitCode;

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
    let [command, path, guest_args @ ..] = args.as_slice() else {
        return Err(usage());
    };
    if command == "run-firmware" {
        let [executable, ..] = guest_args else {
            return Err(usage());
        };
        let firmware = Firmware::read(Path::new(path))?;
        let image = firmware.executable(Path::new(executable))?;
        let argv: Vec<_> = guest_args
            .iter()
            .map(|value| value.as_encoded_bytes())
            .collect();
        return run(Process::load_from_firmware(firmware, &image, &argv, &[])?);
    }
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
    let argv: Vec<_> = args[1..]
        .iter()
        .map(|value| value.as_encoded_bytes())
        .collect();
    run(Process::load(&image, &argv, &[])?)
}

fn run(mut guest: Process) -> io::Result<u8> {
    let mut stdout = io::stdout().lock();
    let trace = std::env::var_os("PQ_TRACE").is_some();
    let status = guest.run(120_000_000, &mut stdout, &mut io::stderr().lock(), trace)?;
    stdout.flush()?;
    Ok(status)
}

fn usage() -> io::Error {
    io::Error::new(
        io::ErrorKind::InvalidInput,
        "usage: portquarry-runtime inspect MACH-O | run MACH-O [ARG ...] | run-firmware ROOT /EXECUTABLE [ARG ...]",
    )
}
