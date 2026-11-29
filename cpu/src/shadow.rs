//! Checks the interpreter against another engine, one translated block at a time.
//!
//! The reference engine calls `pq_shadow_block` at the start of every block. The
//! interpreter then runs the same block from the reference state, reading the
//! reference memory and buffering its own writes. When the next block starts, the
//! reference registers and memory show what the previous block should have done.

use crate::cpu::{Cpu, State, Trap};
use crate::{state_reg_read, state_reg_write, REG_CPSR, REG_D0, REG_FPSCR, REG_TLS_RO, REG_TLS_RW};
use std::collections::HashMap;
use std::ffi::{c_char, c_void, CStr};
use std::fmt::Write;

type RegRead = unsafe extern "C" fn(uc: *mut c_void, id: i32, value: *mut c_void) -> i32;
type MemRead = unsafe extern "C" fn(uc: *mut c_void, address: u64, out: *mut c_void, size: u64) -> i32;

/// Register order of the id table handed to `pq_shadow_new`.
const CORE: usize = 17; // r0..r15, cpsr
const TOTAL: usize = 52; // + fpscr, tls_ro, tls_rw, d0..d31

fn slot_to_reg(slot: usize) -> u32 {
    match slot {
        0..=15 => slot as u32,
        16 => REG_CPSR,
        17 => REG_FPSCR,
        18 => REG_TLS_RO,
        19 => REG_TLS_RW,
        _ => REG_D0 + (slot as u32 - 20),
    }
}

struct Pending {
    address: u32,
    size: u32,
    before: State,
    after: State,
    writes: Vec<(u32, u8)>,
    used_fp: bool,
    code: Vec<u8>,
}

pub struct Shadow {
    cpu: Cpu,
    reg_read: RegRead,
    mem_read: MemRead,
    ids: [i32; TOTAL],
    uc: *mut c_void,
    pending: Option<Pending>,
    core_synced: bool,
    fp_synced: bool,
    blocks: u64,
    checked: u64,
    skipped: u64,
    mismatched: u64,
    unimplemented: HashMap<(bool, u32), u64>,
    faults: u64,
    reports: Vec<String>,
    report_keys: HashMap<(u32, u32), u32>,
}

unsafe fn shadow_read(user: *mut c_void, address: u32, out: *mut u8, size: u32) -> bool {
    let shadow = &*(user as *const Shadow);
    (shadow.mem_read)(shadow.uc, address as u64, out as *mut c_void, size as u64) == 0
}

impl Shadow {
    unsafe fn read_slot(&self, slot: usize) -> u64 {
        let mut value = 0u64;
        (self.reg_read)(self.uc, self.ids[slot], &mut value as *mut u64 as *mut c_void);
        if slot < 20 {
            value & 0xffff_ffff
        } else {
            value
        }
    }

    unsafe fn load(&mut self, first: usize, last: usize) {
        for slot in first..last {
            let value = self.read_slot(slot);
            state_reg_write(&mut self.cpu.st, slot_to_reg(slot), value);
        }
    }

    fn describe(&mut self, pending: &Pending, differences: &str) {
        let key = (pending.address, pending.size);
        let seen = self.report_keys.entry(key).or_insert(0);
        *seen += 1;
        if *seen > 1 || self.reports.len() >= 400 {
            return;
        }
        let mut text = String::new();
        let code: String = pending.code.iter().map(|byte| format!("{byte:02x}")).collect();
        let _ = write!(
            text,
            "{{\"address\":{},\"size\":{},\"thumb\":{},\"code\":\"{}\",\"before\":[",
            pending.address, pending.size, pending.before.thumb, code
        );
        for slot in 0..TOTAL {
            let _ = write!(text, "{}{}", if slot == 0 { "" } else { "," }, state_reg_read(&pending.before, slot_to_reg(slot)));
        }
        let _ = write!(text, "],\"diff\":[{}]}}", differences);
        self.reports.push(text);
    }

    unsafe fn verify(&mut self, pending: Pending) {
        let mut differences = String::new();
        let mut actual = pending.after;
        for slot in 0..CORE {
            let reg = slot_to_reg(slot);
            let mut real = self.read_slot(slot);
            let mut mine = state_reg_read(&pending.after, reg);
            if slot == 16 {
                // Compare the user-visible flags, execution state and IT bits only.
                real &= 0xff0f_fc20;
                mine &= 0xff0f_fc20;
            }
            state_reg_write(&mut actual, reg, self.read_slot(slot));
            if real != mine {
                let _ = write!(differences, "{}[{},{},{}]", if differences.is_empty() { "" } else { "," }, slot, real, mine);
            }
        }
        if pending.used_fp {
            for slot in (17..18).chain(20..TOTAL) {
                let reg = slot_to_reg(slot);
                let mut real = self.read_slot(slot);
                let mut mine = state_reg_read(&pending.after, reg);
                if slot == 17 {
                    // Cumulative exception flags are not modelled.
                    real &= 0xffff_ff60;
                    mine &= 0xffff_ff60;
                }
                state_reg_write(&mut actual, reg, self.read_slot(slot));
                if real != mine {
                    let _ = write!(differences, "{}[{},{},{}]", if differences.is_empty() { "" } else { "," }, slot, real, mine);
                }
            }
        }
        for (address, value) in &pending.writes {
            let mut real = 0u8;
            if (self.mem_read)(self.uc, *address as u64, &mut real as *mut u8 as *mut c_void, 1) != 0 || real != *value {
                let _ = write!(differences, "{}[\"m\",{},{},{}]", if differences.is_empty() { "" } else { "," }, address, real, value);
                break;
            }
        }
        self.checked += 1;
        if differences.is_empty() {
            return;
        }
        self.mismatched += 1;
        self.cpu.st = actual;
        self.describe(&pending, &differences);
    }

    unsafe fn block(&mut self, uc: *mut c_void, address: u32, size: u32) {
        self.blocks += 1;
        self.uc = uc;
        if let Some(pending) = self.pending.take() {
            self.verify(pending);
        }
        if !self.core_synced {
            self.load(0, 20);
            self.core_synced = true;
        }
        if !self.fp_synced {
            self.load(20, TOTAL);
            self.fp_synced = true;
        }
        // The cumulative exception flags are not modelled, so FPSCR is always refreshed.
        self.load(17, 18);
        // The reference PC is authoritative; execution state comes from its CPSR.
        self.cpu.st.r[15] = address;
        let before = self.cpu.st;
        self.cpu.mem.shadow_writes.clear();
        let end = address.wrapping_add(size);
        let mut used_fp = false;
        let mut outcome = 0; // 0 completed, 1 system call, 2 abandoned
        let mut steps = 0;
        loop {
            let pc = self.cpu.st.r[15];
            if pc < address || pc >= end || steps > 4096 {
                break;
            }
            steps += 1;
            let inst = match self.cpu.fetch() {
                // The same specialised forms that the decode cache holds, so the comparison covers them.
                Ok(inst) => crate::cpu::specialize(inst),
                Err(_) => {
                    self.faults += 1;
                    outcome = 2;
                    break;
                }
            };
            if inst.op == crate::inst::Op::Simd {
                used_fp = true;
            }
            let next = pc.wrapping_add(inst.len as u32);
            match self.cpu.step(&inst) {
                Ok(()) => {
                    if self.cpu.st.r[15] != next {
                        break;
                    }
                }
                Err(Trap::Svc) => {
                    outcome = 1;
                    break;
                }
                Err(Trap::Fault(_)) => {
                    self.faults += 1;
                    outcome = 2;
                    break;
                }
                Err(_) => {
                    let key = (before.thumb, self.cpu.last_word);
                    if self.unimplemented.len() < 20000 || self.unimplemented.contains_key(&key) {
                        *self.unimplemented.entry(key).or_insert(0) += 1;
                    }
                    outcome = 2;
                    break;
                }
            }
        }
        if outcome == 0 {
            let mut code = vec![0u8; size.min(256) as usize];
            (self.mem_read)(uc, address as u64, code.as_mut_ptr() as *mut c_void, code.len() as u64);
            let mut writes: Vec<(u32, u8)> = self.cpu.mem.shadow_writes.iter().map(|(a, v)| (*a, *v)).collect();
            writes.sort_unstable();
            self.pending = Some(Pending { address, size, before, after: self.cpu.st, writes, used_fp, code });
        } else {
            // System calls and abandoned blocks leave the reference state unknown.
            self.skipped += 1;
            self.core_synced = false;
            self.fp_synced = false;
        }
    }
}

#[no_mangle]
pub unsafe extern "C" fn pq_shadow_new(reg_read: RegRead, mem_read: MemRead, ids: *const i32) -> *mut Shadow {
    let mut table = [0i32; TOTAL];
    table.copy_from_slice(std::slice::from_raw_parts(ids, TOTAL));
    let shadow = Box::into_raw(Box::new(Shadow {
        cpu: Cpu::new(),
        reg_read,
        mem_read,
        ids: table,
        uc: std::ptr::null_mut(),
        pending: None,
        core_synced: false,
        fp_synced: false,
        blocks: 0,
        checked: 0,
        skipped: 0,
        mismatched: 0,
        unimplemented: HashMap::new(),
        faults: 0,
        reports: Vec::new(),
        report_keys: HashMap::new(),
    }));
    (*shadow).cpu.mem.shadow_read = Some(shadow_read);
    (*shadow).cpu.mem.shadow_user = shadow as *mut c_void;
    shadow
}

/// Block hook for the reference engine: `(uc, address, size, user_data)`.
#[no_mangle]
pub unsafe extern "C" fn pq_shadow_block(uc: *mut c_void, address: u64, size: u32, user: *mut c_void) {
    (*(user as *mut Shadow)).block(uc, address as u32, size);
}

/// Forgets the pending comparison, for use whenever the reference state changes behind the hook.
#[no_mangle]
pub unsafe extern "C" fn pq_shadow_reset(shadow: *mut Shadow) {
    let shadow = &mut *shadow;
    shadow.pending = None;
    shadow.core_synced = false;
    shadow.fp_synced = false;
}

#[no_mangle]
pub unsafe extern "C" fn pq_shadow_report(shadow: *mut Shadow, path: *const c_char) {
    let shadow = &*shadow;
    let mut text = String::new();
    let _ = write!(
        text,
        "{{\"blocks\":{},\"checked\":{},\"skipped\":{},\"mismatched\":{},\"faults\":{},\"unimplemented\":[",
        shadow.blocks, shadow.checked, shadow.skipped, shadow.mismatched, shadow.faults
    );
    let mut entries: Vec<_> = shadow.unimplemented.iter().collect();
    entries.sort_by(|a, b| b.1.cmp(a.1));
    for (index, ((thumb, word), count)) in entries.iter().enumerate() {
        let _ = write!(text, "{}[{},{},{}]", if index == 0 { "" } else { "," }, thumb, word, count);
    }
    let _ = write!(text, "],\"reports\":[{}]}}", shadow.reports.join(","));
    if let Ok(path) = CStr::from_ptr(path).to_str() {
        let _ = std::fs::write(path, text);
    }
}
