// Names every shared cache address written into the runtime's source with the symbols of the
// cache it was taken from (iPhone3,1 10A403), and finds the same symbol in another cache.
//
// usage: name-cache-addresses <old dyld cache> <new dyld cache> <runtime/src> > table.md
//
// Rows whose address is the start of a function carry over by name. Rows inside a function,
// data and constants that only look like addresses need a person to decide.
use portquarry_runtime::cache_symbols::CacheSymbols;
use std::collections::BTreeMap;
use std::io;
use std::path::{Path, PathBuf};

fn main() {
    if let Err(error) = run() {
        eprintln!("name-cache-addresses: {error}");
        std::process::exit(1);
    }
}

struct Use {
    file: String,
    line: usize,
}

fn run() -> io::Result<()> {
    let args: Vec<PathBuf> = std::env::args_os().skip(1).map(PathBuf::from).collect();
    let [old, new, source] = args.as_slice() else {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "usage: name-cache-addresses <old dyld cache> <new dyld cache> <runtime/src>",
        ));
    };
    let old = CacheSymbols::read(&std::fs::read(old)?)?;
    let new = CacheSymbols::read(&std::fs::read(new)?)?;
    eprintln!("symbols: {} old, {} new", old.symbol_count(), new.symbol_count());

    let mut uses: BTreeMap<u32, Vec<Use>> = BTreeMap::new();
    let mut files = Vec::new();
    collect_rust_files(source, &mut files)?;
    files.sort();
    for path in &files {
        let text = std::fs::read_to_string(path)?;
        let file = path.strip_prefix(source).unwrap_or(path).to_string_lossy().replace('\\', "/");
        for (index, line) in text.lines().enumerate() {
            if line.trim_start().starts_with("//") {
                continue;
            }
            for value in cache_literals(line) {
                uses.entry(value).or_default().push(Use { file: file.clone(), line: index + 1 });
            }
        }
    }

    let (mut carried, mut missing, mut inside) = (0, 0, 0);
    println!("| Old address | Symbol in 10A403 | New address | Used at |");
    println!("|---|---|---|---|");
    for (&value, places) in &uses {
        let used_at = places
            .iter()
            .map(|place| format!("{}:{}", place.file, place.line))
            .collect::<Vec<_>>()
            .join(", ");
        let Some(location) = old.locate(value) else {
            println!("| `{value:#010x}` | (before any symbol) | | {used_at} |");
            missing += 1;
            continue;
        };
        let image = location.image.rsplit('/').next().unwrap_or(location.image);
        let kind = if location.external { "" } else { " (local)" };
        let symbol = if location.offset == 0 {
            format!("{image}: `{}`{kind}", location.name)
        } else {
            format!("{image}: `{}`{kind} + {:#x}", location.name, location.offset)
        };
        let new_address = if location.offset != 0 {
            inside += 1;
            "inside a function: decide by hand".to_owned()
        } else if let Some(address) = new.address_of(location.image, location.name) {
            carried += 1;
            format!("`{:#010x}`", address | (value & 1))
        } else {
            missing += 1;
            "**not found**".to_owned()
        };
        println!("| `{value:#010x}` | {symbol} | {new_address} | {used_at} |");
    }
    eprintln!(
        "{} addresses: {carried} found by name, {missing} not found, {inside} inside a function or not code",
        uses.len()
    );
    Ok(())
}

fn collect_rust_files(directory: &Path, files: &mut Vec<PathBuf>) -> io::Result<()> {
    for entry in std::fs::read_dir(directory)? {
        let path = entry?.path();
        if path.is_dir() {
            collect_rust_files(&path, files)?;
        } else if path.extension().is_some_and(|extension| extension == "rs") {
            files.push(path);
        }
    }
    Ok(())
}

/// Hex literals between 0x30000000 and 0x3fffffff, with or without a `_` separator.
fn cache_literals(line: &str) -> Vec<u32> {
    let bytes = line.as_bytes();
    let mut found = Vec::new();
    let mut index = 0;
    while let Some(start) = line[index..].find("0x").map(|at| at + index) {
        index = start + 2;
        if start > 0 && (bytes[start - 1].is_ascii_alphanumeric() || bytes[start - 1] == b'_') {
            continue;
        }
        let digits: String = line[index..]
            .chars()
            .take_while(|c| c.is_ascii_hexdigit() || *c == '_')
            .filter(|c| *c != '_')
            .collect();
        if digits.len() == 8 && digits.starts_with('3') {
            if let Ok(value) = u32::from_str_radix(&digits, 16) {
                found.push(value);
            }
        }
    }
    found
}
