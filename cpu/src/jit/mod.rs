//! A small AArch64 tier for hot, straight-line guest code.

mod emit;
#[cfg(test)]
mod tests;

use crate::cpu::{specialize, Cpu, State};
use crate::mem::{host_alloc, host_page, Memory, CODE, PAGE_MASK, PAGE_SHIFT, PROT_W, PROT_X};
use std::ffi::c_void;
use std::ptr::NonNull;

pub(crate) const HOT_VISITS: u32 = 32;
pub(crate) const FIRST_BLOCK: u32 = HOT_VISITS + 1;
const BLOCK_LIMIT: usize = 16;
const MIN_BLOCK: usize = 3;
const CODE_CAPACITY: usize = 8 * 1024 * 1024;
const MAX_BLOCKS: usize = 1 << 17;
const READ_WRITE: i32 = 1 | 2;
const READ_EXECUTE: i32 = 1 | 4;
const PROFILE: bool = option_env!("PQ_JIT_PROFILE").is_some();

type BlockCode = unsafe extern "C" fn(*mut State, *const usize) -> u64;

#[derive(Clone, Copy)]
struct Block {
    code: BlockCode,
    end: u32,
    instructions: u64,
}

#[derive(Default)]
pub(crate) struct Jit {
    blocks: Vec<Block>,
    arena: Option<CodeArena>,
    epoch: u64,
    disabled: bool,
    pub(crate) started: bool,
    profile: Profile,
}

#[derive(Default)]
struct Profile {
    probes: u64,
    compilations: u64,
    blocks: u64,
    compile_micros: u64,
    calls: u64,
    partial: u64,
    retired: u64,
    resets: u64,
    last_report: u64,
}

impl Jit {
    pub(crate) fn compile(
        &mut self,
        mem: &mut Memory,
        pc: u32,
        thumb: bool,
        epoch: u64,
        marks: Option<&[u64; 32]>,
    ) -> Option<u32> {
        let alignment = if thumb { 1 } else { 3 };
        if self.disabled || pc & alignment != 0 {
            return None;
        }
        if self.epoch != epoch {
            self.epoch = epoch;
            self.blocks.clear();
            if PROFILE {
                self.profile.resets += 1;
            }
            if let Some(arena) = &mut self.arena {
                arena.used = 0;
            }
        }
        if self.blocks.len() == MAX_BLOCKS {
            return None;
        }
        let start = PROFILE.then(std::time::Instant::now);
        let block = self.compile_block(mem, pc, thumb, marks);
        if let Some(start) = start {
            self.profile.compilations += 1;
            self.profile.blocks += u64::from(block.is_some());
            self.profile.compile_micros += start.elapsed().as_micros() as u64;
        }
        let block = block?;
        let handle = self.blocks.len() as u32;
        self.blocks.push(block);
        Some(FIRST_BLOCK + handle)
    }

    #[inline(always)]
    pub(crate) fn execute(
        &mut self,
        mem: &Memory,
        state: &mut State,
        until: u32,
        budget: u64,
        epoch: u64,
        handle: u32,
    ) -> Option<(u32, u64)> {
        if PROFILE {
            self.profile.probes += 1;
        }
        if self.epoch != epoch {
            return None;
        }
        let block = *self.blocks.get((handle - FIRST_BLOCK) as usize)?;
        if budget < block.instructions || (state.r[15]..block.end).contains(&until) {
            return None;
        }

        // The dispatch call owns the sole active CPU for this memory. The host code takes only
        // that CPU's state and page table and can access guest memory only through checked entries.
        let result = unsafe { (block.code)(state, mem.jit_table()) };
        let retired = u64::from(result as u32);
        if PROFILE {
            self.profile.calls += 1;
            self.profile.partial += u64::from(retired < block.instructions);
            self.profile.retired += retired;
        }
        if retired == 0 {
            return None;
        }
        if !self.started {
            self.started = true;
            log_status(c"Android JIT executed its first ARMv7 block");
        }
        Some(((result >> 32) as u32, retired))
    }

    fn compile_block(
        &mut self,
        mem: &mut Memory,
        start: u32,
        thumb: bool,
        marks: Option<&[u64; 32]>,
    ) -> Option<Block> {
        let page = start >> PAGE_SHIFT;
        if mem.entry(page as usize) & (PROT_X | PROT_W) != PROT_X {
            return None;
        }
        let mut pc = start;
        let mut ops = Vec::with_capacity(BLOCK_LIMIT);
        let mut word = 0;
        while ops.len() < BLOCK_LIMIT && pc >> PAGE_SHIFT == page && pc & PAGE_MASK <= PAGE_MASK - 3
        {
            let halfword = (pc & PAGE_MASK) as usize >> 1;
            if marks.is_some_and(|bits| bits[halfword >> 6] & (1 << (halfword & 63)) != 0) {
                break;
            }
            let Ok(inst) = Cpu::decode_at(mem, pc, thumb, &mut word) else {
                break;
            };
            let inst = specialize(inst);
            if !emit::supports(&inst) || (thumb && inst.cond != 14) {
                break;
            }
            let Some(next) = pc.checked_add(u32::from(inst.len)) else {
                break;
            };
            ops.push((pc, inst));
            pc = next;
        }
        if ops.len() < MIN_BLOCK {
            return None;
        }

        if self.arena.is_none() {
            self.arena = CodeArena::new();
            if self.arena.is_none() {
                self.disable();
                return None;
            }
        }
        let words = emit::emit(&ops, pc);
        let code = match self.arena.as_mut()?.publish(&words) {
            Ok(Some(code)) => code,
            Ok(None) => return None, // The fixed-size arena can be reused on the next code epoch.
            Err(()) => {
                self.disable();
                return None;
            }
        };
        mem.set_page_flag(start, u64::from(pc - start), CODE, true);
        Some(Block {
            code,
            end: pc,
            instructions: ops.len() as u64,
        })
    }

    #[inline]
    pub(crate) fn report(&mut self, guest_instructions: u64) {
        if !PROFILE || guest_instructions.saturating_sub(self.profile.last_report) < (1 << 24) {
            return;
        }
        let p = &mut self.profile;
        p.last_report = guest_instructions;
        let message = format!(
            "JIT {:p} guest={} native={} probes={} calls={} partial={} compiled={}/{} compile_us={} resets={} code_bytes={}",
            p, guest_instructions, p.retired, p.probes, p.calls, p.partial, p.blocks,
            p.compilations, p.compile_micros, p.resets,
            self.arena.as_ref().map_or(0, |arena| arena.used),
        );
        if let Ok(message) = std::ffi::CString::new(message) {
            log_status(&message);
        }
    }

    fn disable(&mut self) {
        self.disabled = true;
        self.blocks.clear();
        self.arena = None;
        log_status(c"Android JIT could not allocate executable code. Using the interpreter.");
    }
}

struct CodeArena {
    base: NonNull<u8>,
    page_size: usize,
    used: usize,
}

impl CodeArena {
    fn new() -> Option<Self> {
        let page_size = host_page();
        if !page_size.is_power_of_two() || CODE_CAPACITY % page_size != 0 {
            return None;
        }
        let base = NonNull::new(unsafe { host_alloc(CODE_CAPACITY) })?;
        Some(Self {
            base,
            page_size,
            used: 0,
        })
    }

    fn publish(&mut self, words: &[u32]) -> Result<Option<BlockCode>, ()> {
        let start = self.used.next_multiple_of(16);
        let length = std::mem::size_of_val(words);
        let end = start + length;
        if end > CODE_CAPACITY {
            return Ok(None);
        }
        let first_page = start & !(self.page_size - 1);
        let mapped_size = end.next_multiple_of(self.page_size) - first_page;
        // This CPU cannot run another block while publishing. Reused pages are made writable
        // without execute permission and are switched back to RX before this function returns.
        unsafe {
            let page = self.base.as_ptr().add(first_page).cast();
            if mprotect(page, mapped_size, READ_WRITE) != 0 {
                return Err(());
            }
            let destination = self.base.as_ptr().add(start);
            std::ptr::copy_nonoverlapping(words.as_ptr().cast::<u8>(), destination, length);
            flush_icache(destination, length);
            if mprotect(page, mapped_size, READ_EXECUTE) != 0 {
                return Err(());
            }
            self.used = end;
            Ok(Some(std::mem::transmute::<*mut u8, BlockCode>(destination)))
        }
    }
}

impl Drop for CodeArena {
    fn drop(&mut self) {
        unsafe { munmap(self.base.as_ptr().cast(), CODE_CAPACITY) };
    }
}

extern "C" {
    fn mprotect(address: *mut c_void, size: usize, protection: i32) -> i32;
    fn munmap(address: *mut c_void, size: usize) -> i32;
}

#[cfg(target_os = "android")]
unsafe fn flush_icache(address: *mut u8, size: usize) {
    use std::arch::asm;

    let cache_type: usize;
    asm!("mrs {value}, ctr_el0", value = out(reg) cache_type, options(nostack, preserves_flags));
    let start = address as usize;
    let end = start + size;
    let data_line = 4 << ((cache_type >> 16) & 15);
    let instruction_line = 4 << (cache_type & 15);
    for line in ((start & !(data_line - 1))..end).step_by(data_line) {
        asm!("dc cvau, {line}", line = in(reg) line, options(nostack, preserves_flags));
    }
    asm!("dsb ish", options(nostack, preserves_flags));
    for line in ((start & !(instruction_line - 1))..end).step_by(instruction_line) {
        asm!("ic ivau, {line}", line = in(reg) line, options(nostack, preserves_flags));
    }
    asm!("dsb ish", "isb", options(nostack, preserves_flags));
}

#[cfg(target_os = "macos")]
unsafe fn flush_icache(address: *mut u8, size: usize) {
    extern "C" {
        fn sys_icache_invalidate(address: *mut c_void, size: usize);
    }
    sys_icache_invalidate(address.cast(), size);
}

#[cfg(target_os = "android")]
fn log_status(message: &std::ffi::CStr) {
    #[link(name = "log")]
    extern "C" {
        fn __android_log_write(
            priority: i32,
            tag: *const std::ffi::c_char,
            message: *const std::ffi::c_char,
        ) -> i32;
    }
    unsafe { __android_log_write(4, c"PortQuarryJit".as_ptr(), message.as_ptr()) };
}

#[cfg(target_os = "macos")]
fn log_status(_: &std::ffi::CStr) {}
