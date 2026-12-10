//! Symbol names in a 32-bit ARM dyld shared cache.
//!
//! A device cache keeps each image's external symbols in its own symbol table and moves the
//! local (non-exported) ones to a separate area the header points at. Reading both names
//! nearly every function the runtime hooks, so an address in one iOS build can be found again
//! by name in another.

use std::collections::HashMap;
use std::io;

/// N_SECT: the symbol is defined in a section of its image.
const N_SECT: u8 = 0x0e;
const N_TYPE: u8 = 0x0e;
const N_STAB: u8 = 0xe0;
const N_EXT: u8 = 0x01;
const LC_SYMTAB: u32 = 2;

/// Where a guest address falls: the nearest symbol at or before it, in its image.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Location<'a> {
    pub image: &'a str,
    pub name: &'a str,
    /// Bytes past the symbol's start; 0 for the start of a function.
    pub offset: u32,
    /// The symbol is exported rather than local to its image.
    pub external: bool,
}

struct Symbol {
    address: u32,
    image: u32,
    name: String,
    external: bool,
}

pub struct CacheSymbols {
    images: Vec<String>,
    /// Sorted by address; at one address, exported names come before local ones.
    symbols: Vec<Symbol>,
    by_name: HashMap<(u32, String), u32>,
    by_bare_name: HashMap<String, Vec<u32>>,
}

impl CacheSymbols {
    pub fn read(cache: &[u8]) -> io::Result<Self> {
        if !cache.starts_with(b"dyld_v1 ") || !cache[..16].ends_with(b"\0") {
            return Err(invalid("not a dyld_v1 shared cache"));
        }
        let mappings = mappings(cache)?;
        let image_offset = u32_at(cache, 24)? as usize;
        let image_count = u32_at(cache, 28)? as usize;
        let mut images = Vec::with_capacity(image_count);
        let mut header_offsets = HashMap::new();
        let mut symbols = Vec::new();
        for index in 0..image_count {
            let entry = image_offset + index * 32;
            let address = u64_at(cache, entry)?;
            let path = c_string(cache, u32_at(cache, entry + 24)? as usize)?;
            let header = file_offset(&mappings, address).ok_or_else(|| invalid("image outside the mappings"))?;
            header_offsets.insert(header as u32, index as u32);
            images.push(path.to_owned());
            external_symbols(cache, header, index as u32, &mut symbols)?;
        }
        local_symbols(cache, &header_offsets, &mut symbols)?;

        symbols.sort_by(|a, b| a.address.cmp(&b.address).then(b.external.cmp(&a.external)));
        let mut by_name = HashMap::new();
        let mut by_bare_name: HashMap<String, Vec<u32>> = HashMap::new();
        for symbol in &symbols {
            by_name.entry((symbol.image, symbol.name.clone())).or_insert(symbol.address);
            let addresses = by_bare_name.entry(symbol.name.clone()).or_default();
            if !addresses.contains(&symbol.address) {
                addresses.push(symbol.address);
            }
        }
        Ok(Self { images, symbols, by_name, by_bare_name })
    }

    pub fn symbol_count(&self) -> usize {
        self.symbols.len()
    }

    /// The nearest symbol at or before `address` (Thumb bit ignored).
    pub fn locate(&self, address: u32) -> Option<Location<'_>> {
        let address = address & !1;
        let index = self.symbols.partition_point(|symbol| symbol.address <= address);
        let mut symbol = self.symbols.get(index.checked_sub(1)?)?;
        // Prefer the exported name, which sorts first among symbols at one address.
        let first = self.symbols[..index].partition_point(|other| other.address < symbol.address);
        symbol = &self.symbols[first];
        Some(Location {
            image: &self.images[symbol.image as usize],
            name: &symbol.name,
            offset: address - symbol.address,
            external: symbol.external,
        })
    }

    /// The address of `name` in the image at `image_path`, or, when no image has that path,
    /// in the only image that defines it.
    pub fn address_of(&self, image_path: &str, name: &str) -> Option<u32> {
        if let Some(image) = self.images.iter().position(|path| path == image_path) {
            if let Some(&address) = self.by_name.get(&(image as u32, name.to_owned())) {
                return Some(address);
            }
        }
        match self.by_bare_name.get(name)?.as_slice() {
            [address] => Some(*address),
            _ => None,
        }
    }
}

fn mappings(cache: &[u8]) -> io::Result<Vec<(u64, u64, u64)>> {
    let offset = u32_at(cache, 16)? as usize;
    let count = u32_at(cache, 20)? as usize;
    if count == 0 || count > 16 {
        return Err(invalid("implausible mapping count"));
    }
    (0..count)
        .map(|index| {
            let entry = offset + index * 32;
            Ok((u64_at(cache, entry)?, u64_at(cache, entry + 8)?, u64_at(cache, entry + 16)?))
        })
        .collect()
}

fn file_offset(mappings: &[(u64, u64, u64)], address: u64) -> Option<usize> {
    mappings
        .iter()
        .find(|&&(start, size, _)| address >= start && address - start < size)
        .map(|&(start, _, file)| (file + address - start) as usize)
}

/// Defined external symbols from the image's own LC_SYMTAB.
fn external_symbols(cache: &[u8], header: usize, image: u32, symbols: &mut Vec<Symbol>) -> io::Result<()> {
    if u32_at(cache, header)? != 0xfeed_face {
        return Err(invalid("image is not a 32-bit Mach-O"));
    }
    let count = u32_at(cache, header + 16)? as usize;
    let mut command = header + 28;
    for _ in 0..count {
        let (kind, size) = (u32_at(cache, command)?, u32_at(cache, command + 4)? as usize);
        if size < 8 {
            return Err(invalid("truncated load command"));
        }
        if kind == LC_SYMTAB {
            let table = u32_at(cache, command + 8)? as usize;
            let entries = u32_at(cache, command + 12)? as usize;
            let strings = u32_at(cache, command + 16)? as usize;
            for index in 0..entries {
                let entry = table + index * 12;
                let kind = byte_at(cache, entry + 4)?;
                if kind & N_STAB == 0 && kind & N_TYPE == N_SECT && kind & N_EXT != 0 {
                    let name = c_string(cache, strings + u32_at(cache, entry)? as usize)?;
                    let address = u32_at(cache, entry + 8)? & !1;
                    symbols.push(Symbol { address, image, name: name.to_owned(), external: true });
                }
            }
        }
        command += size;
    }
    Ok(())
}

/// Symbols moved to the cache's local-symbols area, attributed to their images.
fn local_symbols(cache: &[u8], images: &HashMap<u32, u32>, symbols: &mut Vec<Symbol>) -> io::Result<()> {
    let offset = u64_at(cache, 0x48)? as usize;
    let size = u64_at(cache, 0x50)? as usize;
    if offset == 0 || size == 0 {
        return Ok(());
    }
    let area = cache.get(offset..offset + size).ok_or_else(|| invalid("truncated local symbols"))?;
    let nlist = u32_at(area, 0)? as usize;
    let strings = u32_at(area, 8)? as usize;
    let entries = u32_at(area, 16)? as usize;
    let entry_count = u32_at(area, 20)? as usize;
    for index in 0..entry_count {
        let entry = entries + index * 12;
        let Some(&image) = images.get(&u32_at(area, entry)?) else { continue };
        let first = u32_at(area, entry + 4)? as usize;
        let count = u32_at(area, entry + 8)? as usize;
        for symbol in first..first + count {
            let at = nlist + symbol * 12;
            let kind = byte_at(area, at + 4)?;
            if kind & N_STAB == 0 && kind & N_TYPE == N_SECT {
                let name = c_string(area, strings + u32_at(area, at)? as usize)?;
                let address = u32_at(area, at + 8)? & !1;
                symbols.push(Symbol { address, image, name: name.to_owned(), external: false });
            }
        }
    }
    Ok(())
}

fn byte_at(bytes: &[u8], offset: usize) -> io::Result<u8> {
    bytes.get(offset).copied().ok_or_else(|| invalid("truncated shared cache"))
}

fn u32_at(bytes: &[u8], offset: usize) -> io::Result<u32> {
    let field = bytes.get(offset..offset + 4).ok_or_else(|| invalid("truncated shared cache"))?;
    Ok(u32::from_le_bytes(field.try_into().unwrap()))
}

fn u64_at(bytes: &[u8], offset: usize) -> io::Result<u64> {
    let field = bytes.get(offset..offset + 8).ok_or_else(|| invalid("truncated shared cache"))?;
    Ok(u64::from_le_bytes(field.try_into().unwrap()))
}

fn c_string(bytes: &[u8], offset: usize) -> io::Result<&str> {
    let tail = bytes.get(offset..).ok_or_else(|| invalid("string outside the shared cache"))?;
    let end = tail.iter().position(|&byte| byte == 0).ok_or_else(|| invalid("unterminated string"))?;
    std::str::from_utf8(&tail[..end]).map_err(|_| invalid("symbol name is not UTF-8"))
}

fn invalid(message: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message.to_owned())
}
