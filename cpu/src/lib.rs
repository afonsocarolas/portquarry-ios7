//! ARMv7-A user-mode interpreter with a small C interface.

pub mod arm;
pub mod cpu;
pub mod inst;
pub mod mem;
pub mod native;
pub mod shadow;
pub mod simd;
pub mod thumb;

use cpu::{Cpu, State, Stop};
use std::ffi::c_void;

pub const REG_CPSR: u32 = 16;
pub const REG_FPSCR: u32 = 17;
pub const REG_FPEXC: u32 = 18;
pub const REG_TLS_RO: u32 = 19;
pub const REG_TLS_RW: u32 = 20;
pub const REG_CPACR: u32 = 21;
/// Writing this sets the PC and takes the Thumb state from bit 0, like a branch exchange.
pub const REG_PC_INTERWORK: u32 = 22;
pub const REG_D0: u32 = 32;

pub fn state_reg_read(st: &State, id: u32) -> u64 {
    match id {
        0..=15 => st.r[id as usize] as u64,
        REG_CPSR => st.cpsr() as u64,
        REG_FPSCR => st.fpscr as u64,
        REG_FPEXC => st.fpexc as u64,
        REG_TLS_RO => st.tls_ro as u64,
        REG_TLS_RW => st.tls_rw as u64,
        REG_CPACR => st.cpacr as u64,
        32..=63 => st.d[(id - 32) as usize],
        _ => 0,
    }
}

pub fn state_reg_write(st: &mut State, id: u32, value: u64) {
    match id {
        0..=15 => st.r[id as usize] = value as u32,
        REG_PC_INTERWORK => {
            st.thumb = value & 1 != 0;
            st.r[15] = value as u32 & !1;
        }
        REG_CPSR => st.set_cpsr(value as u32),
        REG_FPSCR => st.fpscr = value as u32,
        REG_FPEXC => st.fpexc = value as u32,
        REG_TLS_RO => st.tls_ro = value as u32,
        REG_TLS_RW => st.tls_rw = value as u32,
        REG_CPACR => st.cpacr = value as u32,
        32..=63 => st.d[(id - 32) as usize] = value,
        _ => {}
    }
}

#[no_mangle]
pub extern "C" fn pq_new() -> *mut Cpu {
    Box::into_raw(Box::new(Cpu::new()))
}

#[no_mangle]
pub unsafe extern "C" fn pq_free(cpu: *mut Cpu) {
    if !cpu.is_null() {
        drop(Box::from_raw(cpu));
    }
}

#[no_mangle]
pub unsafe extern "C" fn pq_mem_map(cpu: *mut Cpu, address: u32, size: u64, prot: u32) -> i32 {
    !(*cpu).mem.map(address, size, prot) as i32
}

#[no_mangle]
pub unsafe extern "C" fn pq_mem_map_ptr(cpu: *mut Cpu, address: u32, size: u64, prot: u32, pointer: *mut u8) -> i32 {
    !(*cpu).mem.map_ptr(address, size, prot, pointer) as i32
}

#[no_mangle]
pub unsafe extern "C" fn pq_mem_unmap(cpu: *mut Cpu, address: u32, size: u64) -> i32 {
    !(*cpu).mem.unmap(address, size) as i32
}

#[no_mangle]
pub unsafe extern "C" fn pq_mem_protect(cpu: *mut Cpu, address: u32, size: u64, prot: u32) -> i32 {
    !(*cpu).mem.protect(address, size, prot) as i32
}

#[no_mangle]
pub unsafe extern "C" fn pq_mem_read(cpu: *mut Cpu, address: u32, out: *mut u8, size: usize) -> i32 {
    !(*cpu).mem.read_raw(address, std::slice::from_raw_parts_mut(out, size)) as i32
}

#[no_mangle]
pub unsafe extern "C" fn pq_mem_write(cpu: *mut Cpu, address: u32, data: *const u8, size: usize) -> i32 {
    !(*cpu).mem.write_raw(address, std::slice::from_raw_parts(data, size)) as i32
}

/// Writes up to `capacity` `(first, last, protection)` triples and returns the region count.
#[no_mangle]
pub unsafe extern "C" fn pq_mem_regions(cpu: *mut Cpu, out: *mut u32, capacity: usize) -> usize {
    let regions = (*cpu).mem.regions();
    for (index, (first, last, prot)) in regions.iter().enumerate().take(capacity) {
        *out.add(index * 3) = *first;
        *out.add(index * 3 + 1) = *last;
        *out.add(index * 3 + 2) = *prot;
    }
    regions.len()
}

#[no_mangle]
pub unsafe extern "C" fn pq_reg_read(cpu: *mut Cpu, id: u32) -> u64 {
    state_reg_read(&(*cpu).st, id)
}

#[no_mangle]
pub unsafe extern "C" fn pq_reg_write(cpu: *mut Cpu, id: u32, value: u64) {
    state_reg_write(&mut (*cpu).st, id, value)
}

#[no_mangle]
pub extern "C" fn pq_context_size() -> usize {
    std::mem::size_of::<State>()
}

#[no_mangle]
pub unsafe extern "C" fn pq_context_save(cpu: *mut Cpu, out: *mut State) {
    *out = (*cpu).st;
}

#[no_mangle]
pub unsafe extern "C" fn pq_context_restore(cpu: *mut Cpu, saved: *const State) {
    (*cpu).st = *saved;
}

#[no_mangle]
pub unsafe extern "C" fn pq_context_reg_read(saved: *const State, id: u32) -> u64 {
    state_reg_read(&*saved, id)
}

#[no_mangle]
pub unsafe extern "C" fn pq_context_reg_write(saved: *mut State, id: u32, value: u64) {
    state_reg_write(&mut *saved, id, value)
}

/// Runs until the budget is spent or execution stops. Returns a `Stop` code.
#[no_mangle]
pub unsafe extern "C" fn pq_run(cpu: *mut Cpu, budget: u64, until: u32) -> i32 {
    match (*cpu).run(budget, until) {
        Stop::Count => 0,
        Stop::Svc => 1,
        Stop::Break => 2,
        Stop::Fault => 3,
        Stop::Undefined => 4,
        Stop::Unimplemented => 5,
        Stop::Bkpt => 6,
        Stop::Requested => 7,
        Stop::Until => 8,
    }
}

#[no_mangle]
pub unsafe extern "C" fn pq_stop(cpu: *mut Cpu) {
    (*cpu).stop_requested = true;
}

#[no_mangle]
pub unsafe extern "C" fn pq_skip_break(cpu: *mut Cpu) {
    (*cpu).skip_break = true;
}

#[no_mangle]
pub unsafe extern "C" fn pq_break_add(cpu: *mut Cpu, address: u32) {
    let cpu = &mut *cpu;
    cpu.breaks.insert(address & !1);
    cpu.mark(address);
}

/// Runs native routine `id` (see `native`) whenever Thumb code is entered at `address`.
/// Returns 0 when the routine is unknown.
#[no_mangle]
pub unsafe extern "C" fn pq_native_add(cpu: *mut Cpu, address: u32, id: u32) -> i32 {
    if !(native::SPAN_NEAREST..=native::LAST).contains(&id) {
        return 0;
    }
    let cpu = &mut *cpu;
    cpu.natives.insert(address & !1, id);
    cpu.mark(address);
    1
}

/// Turns on the comparison of every native routine with the guest code it stands for. Call it
/// before any memory is mapped: from then on all guest writes take the slow, recorded path.
#[no_mangle]
pub unsafe extern "C" fn pq_native_check(cpu: *mut Cpu) {
    mem::LOG_WRITES.store(true, std::sync::atomic::Ordering::Relaxed);
    (*cpu).check = Some(Box::default());
}

/// Writes `(routine, ran, declined, differed)` for up to `capacity` routines and returns their count.
#[no_mangle]
pub unsafe extern "C" fn pq_native_check_counts(cpu: *mut Cpu, out: *mut u64, capacity: usize) -> usize {
    let Some(check) = (*cpu).check.as_ref() else { return 0 };
    let mut rows: Vec<_> = check.counts.iter().collect();
    rows.sort();
    for (index, (id, counts)) in rows.iter().enumerate().take(capacity) {
        *out.add(index * 4) = **id as u64;
        for (offset, count) in counts.iter().enumerate() {
            *out.add(index * 4 + 1 + offset) = *count;
        }
    }
    rows.len()
}

#[no_mangle]
pub unsafe extern "C" fn pq_break_remove(cpu: *mut Cpu, address: u32) {
    (*cpu).breaks.remove(&(address & !1));
}

#[no_mangle]
pub unsafe extern "C" fn pq_fault(cpu: *mut Cpu, address: *mut u32, access: *mut u32, size: *mut u32) {
    let fault = (*cpu).last_fault;
    *address = fault.address;
    *access = fault.access | if fault.protection { 0x100 } else { 0 };
    *size = fault.size;
}

#[no_mangle]
pub unsafe extern "C" fn pq_last_word(cpu: *mut Cpu) -> u32 {
    (*cpu).last_word
}

#[no_mangle]
pub unsafe extern "C" fn pq_executed(cpu: *mut Cpu) -> u64 {
    (*cpu).executed
}

#[no_mangle]
pub unsafe extern "C" fn pq_set_read_hook(cpu: *mut Cpu, hook: Option<mem::ReadHook>, user: *mut c_void) {
    (*cpu).mem.read_hook = hook;
    (*cpu).mem.hook_user = user;
}

#[no_mangle]
pub unsafe extern "C" fn pq_watch(cpu: *mut Cpu, address: u32, size: u64, on: i32) {
    let last = (address as u64 + size.max(1) - 1).min(u32::MAX as u64) as u32;
    (*cpu).mem.watch(address, last, on != 0);
}

#[no_mangle]
pub unsafe extern "C" fn pq_invalidate(cpu: *mut Cpu, address: u32, size: u64) {
    (*cpu).mem.invalidate_range(address, size);
}

/// Reads an interpreter statistic: 0 decode cache misses, 1 code invalidations.
#[no_mangle]
pub unsafe extern "C" fn pq_statistic(cpu: *mut Cpu, which: u32) -> u64 {
    match which {
        0 => (*cpu).cache_misses,
        1 => (*cpu).mem.code_epoch,
        _ => 0,
    }
}
