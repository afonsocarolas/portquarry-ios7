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

/// N_ARM_THUMB_DEF in `n_desc`: the symbol is the entry of a Thumb function.
const N_ARM_THUMB_DEF: u16 = 0x0008;

/// A function or data symbol found by `find`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct CacheSymbol {
    /// The guest address, with bit 0 set for a Thumb function entry, as a call target needs.
    pub address: u32,
    pub external: bool,
}

/// Looks `name` up in the image at `image_path`, reading only that image's symbols, so a
/// guest session can resolve the few hundred names it uses without indexing the whole cache.
/// Exported symbols win over local ones of the same name.
pub fn find(cache: &[u8], image_path: &str, name: &str) -> io::Result<Option<CacheSymbol>> {
    if !cache.starts_with(b"dyld_v1 ") {
        return Err(invalid("not a dyld_v1 shared cache"));
    }
    let mappings = mappings(cache)?;
    let image_offset = u32_at(cache, 24)? as usize;
    let image_count = u32_at(cache, 28)? as usize;
    let mut header = None;
    for index in 0..image_count {
        let entry = image_offset + index * 32;
        if c_string(cache, u32_at(cache, entry + 24)? as usize)? == image_path {
            header = file_offset(&mappings, u64_at(cache, entry)?);
            break;
        }
    }
    let Some(header) = header else { return Ok(None) };
    let wanted = name.as_bytes();
    let found = |kind: u8, desc: u16, value: u32, external| CacheSymbol {
        address: (value & !1) | u32::from(desc & N_ARM_THUMB_DEF != 0 || value & 1 != 0),
        external: external || kind & N_EXT != 0,
    };

    // The image's own symbol table holds its exports.
    if u32_at(cache, header)? != 0xfeed_face {
        return Err(invalid("image is not a 32-bit Mach-O"));
    }
    let mut command = header + 28;
    for _ in 0..u32_at(cache, header + 16)? {
        let (kind, size) = (u32_at(cache, command)?, u32_at(cache, command + 4)? as usize);
        if size < 8 {
            return Err(invalid("truncated load command"));
        }
        if kind == LC_SYMTAB {
            let table = u32_at(cache, command + 8)? as usize;
            let strings = u32_at(cache, command + 16)? as usize;
            for index in 0..u32_at(cache, command + 12)? as usize {
                let entry = table + index * 12;
                let kind = byte_at(cache, entry + 4)?;
                if kind & N_STAB == 0
                    && kind & N_TYPE == N_SECT
                    && kind & N_EXT != 0
                    && c_bytes(cache, strings + u32_at(cache, entry)? as usize)? == wanted
                {
                    let desc = u16::from_le_bytes([byte_at(cache, entry + 6)?, byte_at(cache, entry + 7)?]);
                    return Ok(Some(found(kind, desc, u32_at(cache, entry + 8)?, true)));
                }
            }
        }
        command += size;
    }

    // Its local symbols live in the cache's local-symbols area.
    let offset = u64_at(cache, 0x48)? as usize;
    let size = u64_at(cache, 0x50)? as usize;
    if offset == 0 || size == 0 {
        return Ok(None);
    }
    let area = cache.get(offset..offset + size).ok_or_else(|| invalid("truncated local symbols"))?;
    let (nlist, strings) = (u32_at(area, 0)? as usize, u32_at(area, 8)? as usize);
    let (entries, entry_count) = (u32_at(area, 16)? as usize, u32_at(area, 20)? as usize);
    for index in 0..entry_count {
        let entry = entries + index * 12;
        if u32_at(area, entry)? as usize != header {
            continue;
        }
        let first = u32_at(area, entry + 4)? as usize;
        for symbol in first..first + u32_at(area, entry + 8)? as usize {
            let at = nlist + symbol * 12;
            let kind = byte_at(area, at + 4)?;
            if kind & N_STAB == 0
                && kind & N_TYPE == N_SECT
                && c_bytes(area, strings + u32_at(area, at)? as usize)? == wanted
            {
                let desc = u16::from_le_bytes([byte_at(area, at + 6)?, byte_at(area, at + 7)?]);
                return Ok(Some(found(kind, desc, u32_at(area, at + 8)?, false)));
            }
        }
        break;
    }
    Ok(None)
}

fn c_bytes(bytes: &[u8], offset: usize) -> io::Result<&[u8]> {
    let tail = bytes.get(offset..).ok_or_else(|| invalid("string outside the shared cache"))?;
    let end = tail.iter().position(|&byte| byte == 0).ok_or_else(|| invalid("unterminated string"))?;
    Ok(&tail[..end])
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

#[cfg(test)]
mod tests {
    use super::*;

    const OBJC: &str = "/usr/lib/libobjc.A.dylib";
    const OPENGLES: &str = "/System/Library/Frameworks/OpenGLES.framework/OpenGLES";
    const CORE_FOUNDATION: &str = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation";
    const AUDIO_TOOLBOX: &str = "/System/Library/Frameworks/AudioToolbox.framework/AudioToolbox";

    /// A cache named by an environment variable; these tests skip without one, since the
    /// caches are Apple's and hundreds of megabytes.
    fn cache(variable: &str) -> Option<Vec<u8>> {
        let path = std::env::var_os(variable)?;
        Some(std::fs::read(path).expect("cannot read the shared cache"))
    }

    #[test]
    fn finds_the_ios6_addresses_the_runtime_uses() {
        let Some(cache) = cache("PQ_IOS6_CACHE") else { return };
        // Call targets are written into the runtime with bit 0 set for Thumb code, as
        // `find` returns them.
        for (image, name, address) in [
            (OBJC, "_objc_msgSend", 0x31a225a1),
            (CORE_FOUNDATION, "_CFPreferencesAppSynchronize", 0x321d1f0d),
        ] {
            let symbol = find(&cache, image, name).unwrap();
            assert_eq!(symbol.map(|symbol| symbol.address), Some(address), "{name}");
        }
        // Hook addresses are compared with the guest PC, which never has bit 0 set.
        for (image, name, address) in [
            (OPENGLES, "_glActiveTexture", 0x36a612e0),
            (OPENGLES, "-[EAGLContext initWithAPI:]", 0x36a63234),
            (OPENGLES, "-[EAGLContext presentRenderbuffer:]", 0x36a63d8c),
            (CORE_FOUNDATION, "_CFPreferencesSetAppValue", 0x321dd5d8),
            (AUDIO_TOOLBOX, "_AudioServicesPlaySystemSound", 0x37753464),
        ] {
            let symbol = find(&cache, image, name).unwrap();
            assert_eq!(symbol.map(|symbol| symbol.address & !1), Some(address), "{name}");
        }
        assert_eq!(find(&cache, OPENGLES, "_noSuchFunction").unwrap(), None);
        assert_eq!(find(&cache, "/no/such/image", "_objc_msgSend").unwrap(), None);
    }

    #[test]
    fn finds_the_same_names_in_ios7() {
        let Some(cache) = cache("PQ_IOS7_CACHE") else { return };
        let message = find(&cache, OBJC, "_objc_msgSend").unwrap().expect("objc_msgSend");
        assert_eq!(message.address & 1, 1, "objc_msgSend is Thumb code");
        for (image, name) in [
            (OPENGLES, "_glActiveTexture"),
            (OPENGLES, "-[EAGLContext initWithAPI:]"),
            (CORE_FOUNDATION, "_CFPreferencesAppSynchronize"),
            (AUDIO_TOOLBOX, "_AudioServicesPlaySystemSound"),
        ] {
            let symbol = find(&cache, image, name).unwrap();
            assert!(symbol.is_some_and(|symbol| symbol.address >= 0x2c00_0000), "{name}");
        }
    }

    #[test]
    fn the_full_index_and_the_single_image_lookup_agree() {
        let Some(cache) = cache("PQ_IOS6_CACHE") else { return };
        let index = CacheSymbols::read(&cache).unwrap();
        for address in [0x31a225a1, 0x36a63234, 0x321d1f0d] {
            let location = index.locate(address).unwrap();
            assert_eq!(location.offset, 0);
            let symbol = find(&cache, location.image, location.name).unwrap().unwrap();
            assert_eq!(symbol.address & !1, address & !1, "{}", location.name);
        }
    }
}
