//! End-to-end checks of the interpreter on small hand-assembled programs.

use pqcpu::cpu::{Cpu, Stop};

const CODE: u32 = 0x1_0000;
const DATA: u32 = 0x2_0000;

fn machine(code: &[u8], thumb: bool) -> Cpu {
    let mut cpu = Cpu::new();
    assert!(cpu.mem.map(CODE, 0x1000, 5));
    assert!(cpu.mem.map(DATA, 0x1000, 3));
    assert!(cpu.mem.write_raw(CODE, code));
    cpu.st.r[15] = CODE;
    cpu.st.thumb = thumb;
    cpu
}

fn words(list: &[u32]) -> Vec<u8> {
    list.iter().flat_map(|word| word.to_le_bytes()).collect()
}

fn halves(list: &[u16]) -> Vec<u8> {
    list.iter().flat_map(|half| half.to_le_bytes()).collect()
}

#[test]
fn arm_loop_counts_down_through_memory() {
    // ldr r2,[r1]; add r2,#1; str r2,[r1]; subs r0,#1; bne loop; svc 0x80
    let code = words(&[0xe591_2000, 0xe282_2001, 0xe581_2000, 0xe250_0001, 0x1aff_fffa, 0xef00_0080]);
    let mut cpu = machine(&code, false);
    cpu.st.r[0] = 1000;
    cpu.st.r[1] = DATA;
    assert_eq!(cpu.run(u64::MAX, u32::MAX), Stop::Svc);
    assert_eq!(cpu.mem.read32(DATA).unwrap(), 1000);
    assert_eq!(cpu.st.r[0], 0);
    assert!(cpu.st.z && cpu.st.c);
    assert_eq!(cpu.st.r[15], CODE + 24);
    assert_eq!(cpu.executed, 5 * 1000 + 1);
}

#[test]
fn thumb_it_block_selects_one_arm() {
    // cmp r0,#5; ite eq; moveq r1,#1; movne r1,#2; adds r2,r1,#3; svc 0
    let code = halves(&[0x2805, 0xbf0c, 0x2101, 0x2102, 0x1cca, 0xdf00]);
    for (input, chosen) in [(5, 1), (6, 2)] {
        let mut cpu = machine(&code, true);
        cpu.st.r[0] = input;
        assert_eq!(cpu.run(u64::MAX, u32::MAX), Stop::Svc);
        assert_eq!(cpu.st.r[1], chosen);
        assert_eq!(cpu.st.r[2], chosen + 3);
        assert_eq!(cpu.st.it, 0);
    }
}

#[test]
fn interworking_call_returns_to_thumb() {
    // Thumb: blx arm_function; svc 0.  ARM function at +8: add r0,r0,#1; bx lr
    let mut code = halves(&[0xf000, 0xe802, 0xdf00, 0xbf00]);
    code.extend(words(&[0xe280_0001, 0xe12f_ff1e]));
    let mut cpu = machine(&code, true);
    cpu.st.r[0] = 41;
    assert_eq!(cpu.run(u64::MAX, u32::MAX), Stop::Svc);
    assert_eq!(cpu.st.r[0], 42);
    assert!(cpu.st.thumb);
    assert_eq!(cpu.st.r[14], (CODE + 4) | 1);
}

#[test]
fn vfp_and_neon_arithmetic() {
    // vadd.f64 d0,d1,d2; vmul.f32 s6,s8,s10; vadd.i32 q8,q9,q10; svc 0x80
    let code = words(&[0xee31_0b02, 0xee24_3a05, 0xf262_08e4, 0xef00_0080]);
    let mut cpu = machine(&code, false);
    cpu.st.d[1] = 1.5f64.to_bits();
    cpu.st.d[2] = 2.25f64.to_bits();
    cpu.st.d[4] = 3.0f32.to_bits() as u64;
    cpu.st.d[5] = 0.5f32.to_bits() as u64;
    cpu.st.d[18] = 0x0000_0002_0000_0001;
    cpu.st.d[19] = 0x0000_0004_0000_0003;
    cpu.st.d[20] = 0x0000_0020_0000_0010;
    cpu.st.d[21] = 0xffff_ffff_0000_0030;
    assert_eq!(cpu.run(u64::MAX, u32::MAX), Stop::Svc);
    assert_eq!(f64::from_bits(cpu.st.d[0]), 3.75);
    assert_eq!(f32::from_bits(cpu.st.d[3] as u32), 1.5);
    assert_eq!(cpu.st.d[16], 0x0000_0022_0000_0011);
    assert_eq!(cpu.st.d[17], 0x0000_0003_0000_0033);
}

#[test]
fn faults_report_the_address_and_leave_the_pc() {
    // ldr r0,[r1]
    let mut cpu = machine(&words(&[0xe591_0000]), false);
    cpu.st.r[1] = 0x4000_0004;
    assert_eq!(cpu.run(u64::MAX, u32::MAX), Stop::Fault);
    assert_eq!(cpu.last_fault.address, 0x4000_0004);
    assert_eq!(cpu.st.r[15], CODE);
}

#[test]
fn writes_to_code_invalidate_cached_instructions() {
    // mov r0,#1; svc 0x80, then patched to mov r0,#2
    let mut cpu = machine(&words(&[0xe3a0_0001, 0xef00_0080]), false);
    assert_eq!(cpu.run(u64::MAX, u32::MAX), Stop::Svc);
    assert_eq!(cpu.st.r[0], 1);
    assert!(cpu.mem.write_raw(CODE, &0xe3a0_0002u32.to_le_bytes()));
    cpu.st.r[15] = CODE;
    assert_eq!(cpu.run(u64::MAX, u32::MAX), Stop::Svc);
    assert_eq!(cpu.st.r[0], 2);
}

#[test]
fn breakpoints_stop_before_the_instruction_and_can_be_skipped() {
    let mut cpu = machine(&words(&[0xe3a0_0001, 0xe3a0_0002, 0xef00_0080]), false);
    cpu.breaks.insert(CODE + 4);
    cpu.break_pages[((CODE + 4) >> 18) as usize] |= 1 << ((CODE + 4) >> 12 & 63);
    assert_eq!(cpu.run(u64::MAX, u32::MAX), Stop::Break);
    assert_eq!((cpu.st.r[0], cpu.st.r[15]), (1, CODE + 4));
    cpu.skip_break = true;
    assert_eq!(cpu.run(u64::MAX, u32::MAX), Stop::Svc);
    assert_eq!(cpu.st.r[0], 2);
}

#[test]
fn budget_limits_the_instruction_count() {
    // b .
    let mut cpu = machine(&words(&[0xeaff_fffe]), false);
    assert_eq!(cpu.run(1000, u32::MAX), Stop::Count);
    assert_eq!(cpu.executed, 1000);
}
