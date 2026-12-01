//! AArch64 encoding for straight-line ARM and Thumb code. The generated functions only
//! access `State` and memory verified against the guest page table. They call no helpers,
//! preserve the host stack and use only AAPCS64 caller-saved registers, excluding x18.

use crate::cpu::State;
use crate::inst::{
    Inst, Op, DP_ADD, DP_AND, DP_BIC, DP_CMN, DP_CMP, DP_EOR, DP_MOV, DP_MVN, DP_ORN, DP_ORR,
    DP_RSB, DP_SUB, DP_TEQ, DP_TST, F_ADD, F_INDEX, F_REG, K_IMM, K_SHIFT_IMM, K_SHIFT_REG,
    LS_BYTE, LS_HALF, LS_SBYTE, LS_SHALF, LS_WORD, SH_ASR, SH_LSL, SH_LSR, SH_ROR, S_NO,
    S_OUTSIDE_IT,
};
use crate::mem::{FAST_R, FAST_W, PAGE_SHIFT};
use std::mem::offset_of;

const STATE: u32 = 0;
const TABLE: u32 = 1;
const LEFT: u32 = 2;
const RIGHT: u32 = 3;
const RESULT: u32 = 4;
const OFFSET: u32 = 5;
const ENTRY: u32 = 6;
const ADDRESS: u32 = 7;
const SHIFTED: u32 = 8;
const SHIFT_AMOUNT: u32 = 9;
const SHIFT_HIGH: u32 = 10;
const ZERO: u32 = 31;
const RET: u32 = 0xd65f_03c0;

const N: u8 = 1;
const Z: u8 = 2;
const C: u8 = 4;
const V: u8 = 8;
const NZ: u8 = N | Z;
const NZCV: u8 = NZ | C | V;
const FLAGS: [(u8, usize, u32); 4] = [
    (N, offset_of!(State, n), 4), // mi
    (Z, offset_of!(State, z), 0), // eq
    (C, offset_of!(State, c), 2), // hs
    (V, offset_of!(State, v), 6), // vs
];

/// Keep flag writes in host NZCV or in the emitter until the guest needs them or the block
/// exits. Memory guards preserve host NZCV, so their exit stubs can share the same state.
#[derive(Clone, Copy, Default)]
struct PendingFlags {
    native: u8,
    constants: u8,
    values: u8,
}

impl PendingFlags {
    fn set_constants(&mut self, mask: u8, values: u8) {
        self.native &= !mask;
        self.constants |= mask;
        self.values = (self.values & !mask) | values;
    }

    /// Before setting host NZCV, write any of its guest flags that the instruction preserves.
    fn replace_native(&mut self, code: &mut Vec<u32>, mask: u8) {
        store_native_flags(code, self.native & !mask);
        self.native = mask;
        self.constants &= !mask;
    }

    fn store(self, code: &mut Vec<u32>) {
        store_native_flags(code, self.native);
        let ones = self.constants & self.values;
        if ones != 0 {
            mov32(code, RIGHT, 1);
        }
        for (flag, offset, _) in FLAGS {
            if self.constants & flag != 0 {
                store_flag_register(code, offset, if ones & flag != 0 { RIGHT } else { ZERO });
            }
        }
    }
}

pub(super) fn supports(i: &Inst) -> bool {
    i.cond <= 14
        && match i.op {
            Op::Nop => true,
            Op::MovReg => i.rd < 15 && i.rm < 15,
            Op::MovImm | Op::MovImmFlags | Op::Movw => i.rd < 15,
            Op::Movt => i.rd < 15 && i.imm <= 0xffff,
            Op::AddReg => i.rd < 15 && i.rn < 15 && i.rm < 15,
            Op::AddImm
            | Op::SubImm
            | Op::AddImmFlags
            | Op::SubImmFlags
            | Op::LoadWord
            | Op::StoreWord => i.rd < 15 && i.rn < 15,
            Op::CmpImm => i.rn < 15,
            Op::CmpReg => i.rn < 15 && i.rm < 15,
            Op::Dp => supports_data_processing(i),
            Op::Load | Op::Store => memory_access(i).is_some(),
            _ => false,
        }
}

/// x0 receives `State`, x1 the guest page table. The return value packs the next
/// guest PC in its upper half and the number of retired instructions in its lower half.
/// On a rejected memory access the interpreter resumes at that instruction, with all
/// preceding work committed. The caller keeps all covered code pages executable and
/// immutable for the duration of the block, excludes Thumb IT and Thumb predication,
/// and handles every control-flow instruction.
pub(super) fn emit(ops: &[(u32, Inst)], end_pc: u32) -> Vec<u32> {
    let mut code = Vec::with_capacity(1 + ops.len() * 6);
    let mut exits = Vec::new();
    // Every result is committed immediately for precise exits. A dependent instruction can
    // still reuse the most recent value in w4 instead of reading it back from State.
    let mut recent = None;
    let mut pending = PendingFlags::default();
    let final_flags = ops
        .iter()
        .rposition(|(_, i)| writes_flags(i) || i.cond != 14);
    code.push(0xd503_245f); // bti c (a hint on earlier processors)
    for (index, &(pc, i)) in ops.iter().enumerate() {
        debug_assert!(supports(&i));
        let conditional_flag_write = i.cond != 14 && writes_flags(&i);
        let skip = if i.cond == 14 {
            None
        } else {
            let needed = [Z, C, N, V, C | Z, N | V, N | V | Z][usize::from(i.cond >> 1)];
            let native = pending.native & needed == needed;
            if conditional_flag_write || !native {
                pending.store(&mut code);
                pending = PendingFlags::default();
            }
            Some(skip_predicated(&mut code, i.cond, native))
        };
        match i.op {
            Op::Nop => {}
            Op::MovReg => {
                operand(&mut code, RESULT, i.rm, recent);
                store_reg(&mut code, RESULT, i.rd);
                recent = Some(i.rd);
            }
            Op::MovImm | Op::MovImmFlags | Op::Movw => {
                mov32(&mut code, RESULT, i.imm);
                store_reg(&mut code, RESULT, i.rd);
                recent = Some(i.rd);
                if i.op == Op::MovImmFlags {
                    let values =
                        if i.imm >> 31 != 0 { N } else { 0 } | if i.imm == 0 { Z } else { 0 };
                    pending.set_constants(NZ, values);
                    if i.b != 0 {
                        pending.set_constants(C, if i.b != 1 { C } else { 0 });
                    }
                }
            }
            Op::Movt => {
                operand(&mut code, RESULT, i.rd, recent);
                code.push(0x72a0_0000 | i.imm << 5 | RESULT); // movk w4, imm, lsl #16
                store_reg(&mut code, RESULT, i.rd);
                recent = Some(i.rd);
            }
            Op::AddReg | Op::CmpReg => {
                let left = operand(&mut code, LEFT, i.rn, recent);
                let right = operand(&mut code, RIGHT, i.rm, recent);
                let (operation, destination) = match i.op {
                    Op::AddReg => (0x0b00_0000, RESULT), // add
                    _ => (0x6b00_0000, ZERO),            // subs wzr (cmp)
                };
                code.push(reg3(operation, destination, left, right));
                if i.op == Op::CmpReg {
                    pending.replace_native(&mut code, NZCV);
                } else {
                    store_reg(&mut code, RESULT, i.rd);
                    recent = Some(i.rd);
                }
            }
            Op::Dp => {
                if data_processing(&mut code, &i, recent, &mut pending) {
                    recent = Some(i.rd);
                }
            }
            Op::AddImm | Op::SubImm | Op::AddImmFlags | Op::SubImmFlags | Op::CmpImm => {
                let left = operand(&mut code, LEFT, i.rn, recent);
                let subtract = matches!(i.op, Op::SubImm | Op::SubImmFlags | Op::CmpImm);
                let flags = matches!(i.op, Op::AddImmFlags | Op::SubImmFlags | Op::CmpImm);
                let destination = if i.op == Op::CmpImm { ZERO } else { RESULT };
                arithmetic_imm(&mut code, destination, left, i.imm, subtract, flags);
                if i.op != Op::CmpImm {
                    store_reg(&mut code, RESULT, i.rd);
                    recent = Some(i.rd);
                }
                if flags {
                    pending.replace_native(&mut code, NZCV);
                }
            }
            Op::LoadWord | Op::StoreWord | Op::Load | Op::Store => {
                let (kind, size) = memory_access(&i).expect("validated memory instruction");
                let write = matches!(i.op, Op::StoreWord | Op::Store);
                let base = operand(&mut code, LEFT, i.rn, recent);
                let address = memory_address(&mut code, &i, base, recent);
                let (cross_page, slow_page) = memory_pointer(&mut code, address, size, write);
                if write {
                    let value = operand(&mut code, LEFT, i.rd, recent);
                    code.push(kind | ENTRY << 5 | value);
                } else {
                    code.push(kind | ENTRY << 5 | RESULT);
                    store_reg(&mut code, RESULT, i.rd);
                    recent = Some(i.rd);
                }
                exits.push((pc, index as u32, cross_page, slow_page, pending));
            }
            _ => unreachable!(),
        }
        if let Some(skip) = skip {
            if conditional_flag_write {
                pending.store(&mut code);
                pending = PendingFlags::default();
            }
            let next = code.len();
            fix_forward_branch(&mut code, skip, next);
            // The skipped path keeps the old value in w4, and the taken path may replace it.
            recent = None;
        }
        // Later guards cannot observe an intermediate flag state once the final flag write
        // has run. Store it here once instead of emitting it into each subsequent exit stub.
        if final_flags == Some(index) {
            pending.store(&mut code);
            pending = PendingFlags::default();
        }
    }
    pending.store(&mut code);
    return_to_host(&mut code, end_pc, ops.len() as u32);
    for (pc, count, cross_page, slow_page, pending) in exits {
        let exit = code.len();
        if let Some(cross_page) = cross_page {
            fix_forward_branch(&mut code, cross_page, exit);
        }
        fix_forward_branch(&mut code, slow_page, exit);
        pending.store(&mut code);
        return_to_host(&mut code, pc, count);
    }
    code
}

/// Conditions use the same encoding in ARM and AArch64. When some of the guest flags
/// are already in State, evaluate the condition using only the bytes it needs.
fn skip_predicated(code: &mut Vec<u32>, condition: u8, native: bool) -> usize {
    if native {
        let branch = code.len();
        code.push(0x5400_0000 | u32::from(condition ^ 1)); // b.<inverse condition>
        return branch;
    }

    let on_nonzero = match condition >> 1 {
        0..=3 => {
            let offset = FLAGS[[1, 2, 0, 3][usize::from(condition >> 1)]].1;
            load_flag_register(code, offset, RIGHT);
            true
        }
        4 => {
            load_flag_register(code, offset_of!(State, c), RIGHT);
            load_flag_register(code, offset_of!(State, z), LEFT);
            code.push(reg3(0x0a20_0000, RIGHT, RIGHT, LEFT)); // bic c, c, z
            true
        }
        5 | 6 => {
            load_flag_register(code, offset_of!(State, n), RIGHT);
            load_flag_register(code, offset_of!(State, v), LEFT);
            code.push(reg3(0x4a00_0000, RIGHT, RIGHT, LEFT)); // eor n, n, v
            if condition >> 1 == 6 {
                load_flag_register(code, offset_of!(State, z), LEFT);
                code.push(reg3(0x2a00_0000, RIGHT, RIGHT, LEFT)); // orr n, n, z
            }
            false
        }
        _ => unreachable!(),
    } ^ (condition & 1 != 0);
    let branch = code.len();
    // A false condition retires the instruction without applying its effects. The tested
    // value is a boolean, so there is no need to alter NZCV to branch on it.
    code.push((if on_nonzero { 0x3600_0000 } else { 0x3700_0000 }) | RIGHT);
    branch
}

fn writes_flags(i: &Inst) -> bool {
    matches!(
        i.op,
        Op::MovImmFlags | Op::CmpReg | Op::CmpImm | Op::AddImmFlags | Op::SubImmFlags
    ) || i.op == Op::Dp && i.s != S_NO
}

fn supports_data_processing(i: &Inst) -> bool {
    matches!(
        i.a,
        DP_ADD
            | DP_SUB
            | DP_RSB
            | DP_CMP
            | DP_CMN
            | DP_AND
            | DP_EOR
            | DP_ORR
            | DP_BIC
            | DP_ORN
            | DP_MOV
            | DP_MVN
            | DP_TST
            | DP_TEQ
    ) && i.rd < 15
        && i.rn < 15
        && i.s <= S_OUTSIDE_IT
        && supports_dp_operand(i)
}

fn arithmetic_dp(op: u8) -> bool {
    matches!(op, DP_ADD | DP_CMN | DP_SUB | DP_CMP | DP_RSB)
}

fn supports_dp_operand(i: &Inst) -> bool {
    if i.k == K_IMM {
        return true;
    }
    if i.rm >= 15 {
        return false;
    }
    if i.k == K_SHIFT_IMM && i.rs == SH_LSL && i.b == 0 {
        return true;
    }
    // Arithmetic sets C from the eventual sum or difference. Flag-setting logical
    // operations with a shift need the shifter's carry and still use the interpreter.
    if i.s != S_NO && !arithmetic_dp(i.a) {
        return false;
    }
    match i.k {
        K_SHIFT_IMM => match i.rs {
            SH_LSL | SH_ROR => i.b < 32,
            SH_LSR | SH_ASR => i.b <= 32,
            _ => false,
        },
        K_SHIFT_REG => i.rs < 15 && matches!(i.b, SH_LSL | SH_LSR | SH_ASR | SH_ROR),
        _ => false,
    }
}

/// `IT` has already been excluded, so a flag set marked S_OUTSIDE_IT is unconditional here.
fn data_processing(
    code: &mut Vec<u32>,
    i: &Inst,
    recent: Option<u8>,
    pending: &mut PendingFlags,
) -> bool {
    let flags = i.s != S_NO;
    let compare = matches!(i.a, DP_CMP | DP_CMN | DP_TST | DP_TEQ);
    let left = if matches!(i.a, DP_MOV | DP_MVN) {
        ZERO
    } else {
        operand(code, LEFT, i.rn, recent)
    };
    let right = dp_operand(code, i, recent);
    if arithmetic_dp(i.a) {
        let add = matches!(i.a, DP_ADD | DP_CMN);
        let (left, right) = if i.a == DP_RSB {
            (right, left)
        } else {
            (left, right)
        };
        let operation = (if add { 0x0b00_0000 } else { 0x4b00_0000 }) | u32::from(flags) << 29;
        code.push(reg3(
            operation,
            if compare { ZERO } else { RESULT },
            left,
            right,
        ));
        if flags {
            pending.replace_native(code, NZCV);
        }
    } else {
        let operation = match i.a {
            DP_AND | DP_TST => 0x0a00_0000,
            DP_EOR | DP_TEQ => 0x4a00_0000,
            DP_ORR | DP_MOV => 0x2a00_0000,
            DP_BIC => 0x0a20_0000,
            DP_ORN | DP_MVN => 0x2a20_0000,
            _ => unreachable!(),
        };
        let destination = if compare { ADDRESS } else { RESULT };
        code.push(reg3(operation, destination, left, right));
        if flags {
            if i.k == K_IMM && i.b != 0 {
                pending.set_constants(C, if i.b != 1 { C } else { 0 });
            }
            pending.replace_native(code, NZ);
            arithmetic_imm(code, ZERO, destination, 0, true, true); // cmp wD, #0
        }
    }
    if !compare {
        store_reg(code, RESULT, i.rd);
    }
    !compare
}

fn dp_operand(code: &mut Vec<u32>, i: &Inst, recent: Option<u8>) -> u32 {
    if i.k == K_IMM {
        mov32(code, RIGHT, i.imm);
        return RIGHT;
    }
    let value = operand(code, RIGHT, i.rm, recent);
    if i.k == K_SHIFT_IMM {
        if i.b == 0 {
            return value;
        }
        shift_immediate(code, value, i.rs, u32::from(i.b));
    } else {
        let kind = i.b;
        let amount = operand(code, SHIFT_AMOUNT, i.rs, recent);
        code.push(reg3(
            0x1ac0_2000 | u32::from(kind) << 10,
            SHIFTED,
            value,
            amount,
        ));
        if kind != SH_ROR {
            // ARM considers the amount's low byte. AArch64 considers only its low five
            // bits, so amounts 32–255 need saturation for the non-rotating shifts.
            code.push(0x5300_0000 | 5 << 16 | 7 << 10 | amount << 5 | SHIFT_HIGH); // ubfx #5, #3
            let branch = code.len();
            code.push(0x3400_0000 | SHIFT_HIGH); // cbz w10, done
            if kind == SH_ASR {
                shift_immediate(code, value, SH_ASR, 31);
            } else {
                mov32(code, SHIFTED, 0);
            }
            let next = code.len();
            fix_forward_branch(code, branch, next);
        }
    }
    SHIFTED
}

fn shift_immediate(code: &mut Vec<u32>, value: u32, kind: u8, amount: u32) {
    let op = match kind {
        SH_LSL => 0x5300_0000 | (32 - amount) << 16 | (31 - amount) << 10,
        SH_LSR if amount == 32 => {
            mov32(code, SHIFTED, 0);
            return;
        }
        SH_LSR => 0x5300_0000 | amount << 16 | 31 << 10,
        SH_ASR => 0x1300_0000 | amount.min(31) << 16 | 31 << 10,
        SH_ROR => 0x1380_0000 | value << 16 | amount << 10,
        _ => unreachable!(),
    };
    code.push(op | value << 5 | SHIFTED);
}

/// An unsigned AArch64 immediate-offset memory opcode and its size in bytes.
/// The address has already been computed, so the native transfer uses offset zero.
fn memory_access(i: &Inst) -> Option<(u32, u32)> {
    match i.op {
        Op::LoadWord => return Some((0xb940_0000, 4)),
        Op::StoreWord => return Some((0xb900_0000, 4)),
        _ => {}
    }
    if i.rd >= 15 || i.rn >= 15 || i.f & !(F_ADD | F_REG) != F_INDEX {
        return None;
    }
    if i.f & F_REG != 0 && (i.rm >= 15 || i.rs != SH_LSL || i.b > 3) {
        return None;
    }
    match (i.op, i.a) {
        (Op::Load, LS_WORD) => Some((0xb940_0000, 4)),
        (Op::Load, LS_HALF) => Some((0x7940_0000, 2)),
        (Op::Load, LS_BYTE) => Some((0x3940_0000, 1)),
        (Op::Load, LS_SHALF) => Some((0x79c0_0000, 2)),
        (Op::Load, LS_SBYTE) => Some((0x39c0_0000, 1)),
        (Op::Store, LS_WORD) => Some((0xb900_0000, 4)),
        (Op::Store, LS_HALF) => Some((0x7900_0000, 2)),
        (Op::Store, LS_BYTE) => Some((0x3900_0000, 1)),
        _ => None,
    }
}

fn memory_address(code: &mut Vec<u32>, i: &Inst, base: u32, recent: Option<u8>) -> u32 {
    let specialized = matches!(i.op, Op::LoadWord | Op::StoreWord);
    let subtract = !specialized && i.f & F_ADD == 0;
    if !specialized && i.f & F_REG != 0 {
        let offset = operand(code, RIGHT, i.rm, recent);
        let operation = 0x0b00_0000 | u32::from(subtract) << 30 | u32::from(i.b) << 10;
        code.push(reg3(operation, ADDRESS, base, offset));
    } else if i.imm == 0 {
        return base;
    } else {
        arithmetic_imm(code, ADDRESS, base, i.imm, subtract, false);
    }
    ADDRESS
}

fn reg3(op: u32, destination: u32, left: u32, right: u32) -> u32 {
    op | right << 16 | left << 5 | destination
}

fn memory_word(op: u32, register: u32, base: u32, byte_offset: usize) -> u32 {
    debug_assert!(byte_offset.is_multiple_of(4) && byte_offset / 4 < 4096);
    op | (byte_offset as u32 / 4) << 10 | base << 5 | register
}

fn operand(code: &mut Vec<u32>, host: u32, guest: u8, recent: Option<u8>) -> u32 {
    if recent == Some(guest) {
        return RESULT;
    }
    code.push(memory_word(
        0xb940_0000,
        host,
        STATE,
        offset_of!(State, r) + 4 * usize::from(guest),
    ));
    host
}

fn store_reg(code: &mut Vec<u32>, host: u32, guest: u8) {
    code.push(memory_word(
        0xb900_0000,
        host,
        STATE,
        offset_of!(State, r) + 4 * usize::from(guest),
    ));
}

fn mov32(code: &mut Vec<u32>, register: u32, value: u32) {
    code.push(0x5280_0000 | (value & 0xffff) << 5 | register); // movz
    if value >> 16 != 0 {
        code.push(0x72a0_0000 | (value >> 16) << 5 | register); // movk, lsl #16
    }
}

fn arithmetic_imm(
    code: &mut Vec<u32>,
    destination: u32,
    input: u32,
    value: u32,
    subtract: bool,
    flags: bool,
) {
    let modifiers = (u32::from(subtract) << 30) | (u32::from(flags) << 29);
    if value < 4096 {
        code.push(0x1100_0000 | modifiers | value << 10 | input << 5 | destination);
    } else if value & 0xfff == 0 && value >> 12 < 4096 {
        code.push(0x1140_0000 | modifiers | (value >> 12) << 10 | input << 5 | destination);
    } else {
        mov32(code, RIGHT, value);
        code.push(reg3(0x0b00_0000 | modifiers, destination, input, RIGHT));
    }
}

fn store_flag_register(code: &mut Vec<u32>, offset: usize, register: u32) {
    debug_assert!(offset < 4096);
    code.push(0x3900_0000 | (offset as u32) << 10 | STATE << 5 | register); // strb
}

fn load_flag_register(code: &mut Vec<u32>, offset: usize, register: u32) {
    debug_assert!(offset < 4096);
    code.push(0x3940_0000 | (offset as u32) << 10 | STATE << 5 | register); // ldrb
}

fn store_native_flags(code: &mut Vec<u32>, mask: u8) {
    for (flag, offset, condition) in FLAGS {
        if mask & flag != 0 {
            // CSET w3, condition is CSINC w3, wzr, wzr, invert(condition).
            code.push(reg3(0x1a80_0400 | (condition ^ 1) << 12, RIGHT, ZERO, ZERO));
            store_flag_register(code, offset, RIGHT);
        }
    }
}

fn memory_pointer(
    code: &mut Vec<u32>,
    address: u32,
    size: u32,
    write: bool,
) -> (Option<usize>, usize) {
    code.push(0x5300_0000 | (PAGE_SHIFT - 1) << 10 | address << 5 | OFFSET); // ubfx offset, address, #0, #12
    let cross_page = if size > 1 {
        // The offset has only PAGE_SHIFT bits. A carry into the next bit means
        // the load crosses a page, and checking it leaves host NZCV intact.
        arithmetic_imm(code, ENTRY, OFFSET, size - 1, false, false);
        let branch = code.len();
        code.push(0x3700_0000 | PAGE_SHIFT << 19 | ENTRY); // tbnz w6, PAGE_SHIFT, slow
        Some(branch)
    } else {
        None
    };
    code.push(0x5300_0000 | PAGE_SHIFT << 16 | 31 << 10 | address << 5 | ENTRY); // lsr w6, address, #12
    code.push(reg3(0xf860_7800, ENTRY, TABLE, ENTRY)); // ldr x6, [x1, x6, lsl #3]
    let slow_page = code.len();
    let bit = (if write { FAST_W } else { FAST_R }).trailing_zeros();
    code.push(0x3600_0000 | bit << 19 | ENTRY); // tbz w6, FAST_RW_BIT, slow
    code.push(0xd340_0000 | PAGE_SHIFT << 16 | 63 << 10 | ENTRY << 5 | ENTRY); // lsr x6, x6, #12
    code.push(reg3(0x8b00_0000 | PAGE_SHIFT << 10, ENTRY, OFFSET, ENTRY)); // add x6, x5, x6, lsl #12
    (cross_page, slow_page)
}

fn fix_forward_branch(code: &mut [u32], branch: usize, target: usize) {
    let distance = target - branch; // AArch64 offsets are measured from the branch itself.
    assert!(distance < 1 << 13); // TBZ/TBNZ are the shortest branches we emit.
    code[branch] |= (distance as u32) << 5;
}

fn return_to_host(code: &mut Vec<u32>, pc: u32, retired: u32) {
    mov32(code, STATE, retired);
    code.push(0xf2c0_0000 | (pc & 0xffff) << 5); // movk x0, pc[15:0], lsl #32
    code.push(0xf2e0_0000 | (pc >> 16) << 5); // movk x0, pc[31:16], lsl #48
    code.push(RET);
}
