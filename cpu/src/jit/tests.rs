use crate::cpu::{Cpu, Stop};
use crate::mem::{ACCESS_FETCH, ACCESS_WRITE, PROT_R, PROT_W, PROT_X};

const CODE: u32 = 0x1_0000;
const DATA: u32 = 0x2_0000;
const PAGE: u64 = 0x1000;
const NO_STOP_ADDRESS: u32 = u32::MAX;
const WARM_RUNS: u32 = super::HOT_VISITS as u32 + 4;

fn arm(instructions: &[u32]) -> Vec<u8> {
    instructions
        .iter()
        .flat_map(|word| word.to_le_bytes())
        .collect()
}

fn thumb(instructions: &[u16]) -> Vec<u8> {
    instructions
        .iter()
        .flat_map(|half| half.to_le_bytes())
        .collect()
}

fn install(cpu: &mut Cpu, code: &[u8]) {
    assert!(cpu.mem.map(CODE, PAGE, (PROT_R | PROT_W | PROT_X) as u32));
    assert!(cpu.mem.write_raw(CODE, code));
    assert!(cpu.mem.protect(CODE, PAGE, (PROT_R | PROT_X) as u32));
}

fn machine(code: &[u8], thumb_mode: bool) -> Cpu {
    let mut cpu = Cpu::new();
    install(&mut cpu, code);
    cpu.st.thumb = thumb_mode;
    cpu
}

fn run_from_entry(cpu: &mut Cpu, budget: u64, until: u32) -> (Stop, u64) {
    cpu.st.r[15] = CODE;
    let before = cpu.executed;
    let stop = cpu.run(budget, until);
    (stop, cpu.executed - before)
}

fn warm(cpu: &mut Cpu, instructions: u64) {
    for _ in 0..WARM_RUNS {
        assert_eq!(
            run_from_entry(cpu, 64, NO_STOP_ADDRESS),
            (Stop::Svc, instructions)
        );
    }
    assert!(
        cpu.jit_started(),
        "the repeated block should have been compiled"
    );
}

#[test]
fn compiled_block_respects_interior_stops_and_new_breakpoints() {
    // mov r0,#1; add r0,r0,#2; add r0,r0,#4; add r0,r0,#8; svc 0
    let mut cpu = machine(
        &arm(&[
            0xe3a0_0001,
            0xe280_0002,
            0xe280_0004,
            0xe280_0008,
            0xef00_0000,
        ]),
        false,
    );
    warm(&mut cpu, 5);
    assert_eq!(cpu.st.r[0], 15);

    let middle = CODE + 8;
    assert_eq!(run_from_entry(&mut cpu, 64, middle), (Stop::Until, 2));
    assert_eq!((cpu.st.r[15], cpu.st.r[0]), (middle, 3));
    assert_eq!(
        run_from_entry(&mut cpu, 2, NO_STOP_ADDRESS),
        (Stop::Count, 2)
    );
    assert_eq!((cpu.st.r[15], cpu.st.r[0]), (middle, 3));

    cpu.breaks.insert(middle);
    cpu.mark(middle);
    assert_eq!(
        run_from_entry(&mut cpu, 64, NO_STOP_ADDRESS),
        (Stop::Break, 2)
    );
    assert_eq!((cpu.st.r[15], cpu.st.r[0]), (middle, 3));
    cpu.skip_break = true;
    let before = cpu.executed;
    assert_eq!(cpu.run(64, NO_STOP_ADDRESS), Stop::Svc);
    assert_eq!(cpu.executed - before, 3);
    assert_eq!(cpu.st.r[0], 15);
}

#[test]
fn aliased_decode_cache_indices_keep_distinct_compiled_pcs() {
    let other = CODE + (1 << 20);
    let mut cpu = machine(
        &arm(&[0xe3a0_0001, 0xe280_0002, 0xe280_0004, 0xef00_0000]),
        false,
    );
    assert!(cpu.mem.map(other, PAGE, (PROT_R | PROT_W | PROT_X) as u32));
    assert!(cpu.mem.write_raw(
        other,
        &arm(&[0xe3a0_0010, 0xe280_0002, 0xe280_0004, 0xef00_0000])
    ));
    assert!(cpu.mem.protect(other, PAGE, (PROT_R | PROT_X) as u32));

    warm(&mut cpu, 4);
    assert_eq!((cpu.st.r[15], cpu.st.r[0]), (CODE + 16, 7));
    for _ in 0..WARM_RUNS {
        cpu.st.r[15] = other;
        assert_eq!(cpu.run(64, NO_STOP_ADDRESS), Stop::Svc);
        assert_eq!((cpu.st.r[15], cpu.st.r[0]), (other + 16, 22));
    }
    assert_eq!(
        run_from_entry(&mut cpu, 64, NO_STOP_ADDRESS),
        (Stop::Svc, 4)
    );
    assert_eq!((cpu.st.r[15], cpu.st.r[0]), (CODE + 16, 7));
}

#[test]
fn compiled_code_does_not_survive_patches_protection_or_remapping() {
    // mov r0,#1; add r0,r0,#4; add r0,r0,#8; svc 0
    let mut cpu = machine(
        &arm(&[0xe3a0_0001, 0xe280_0004, 0xe280_0008, 0xef00_0000]),
        false,
    );
    warm(&mut cpu, 4);
    assert_eq!(cpu.st.r[0], 13);

    assert!(cpu.mem.write_raw(CODE, &0xe3a0_0002u32.to_le_bytes())); // mov r0,#2
    assert_eq!(
        run_from_entry(&mut cpu, 64, NO_STOP_ADDRESS),
        (Stop::Svc, 4)
    );
    assert_eq!(cpu.st.r[0], 14);
    warm(&mut cpu, 4);

    assert!(cpu.mem.protect(CODE, PAGE, PROT_R as u32));
    assert_eq!(
        run_from_entry(&mut cpu, 64, NO_STOP_ADDRESS),
        (Stop::Fault, 0)
    );
    assert_eq!(cpu.st.r[15], CODE);
    assert_eq!(
        (cpu.last_fault.address, cpu.last_fault.access),
        (CODE, ACCESS_FETCH)
    );
    assert!(cpu.last_fault.protection);

    assert!(cpu.mem.protect(CODE, PAGE, (PROT_R | PROT_X) as u32));
    warm(&mut cpu, 4);
    assert!(cpu.mem.unmap(CODE, PAGE));
    install(
        &mut cpu,
        &arm(&[0xe3a0_0003, 0xe280_0004, 0xe280_0008, 0xef00_0000]),
    );
    assert_eq!(
        run_from_entry(&mut cpu, 64, NO_STOP_ADDRESS),
        (Stop::Svc, 4)
    );
    assert_eq!(cpu.st.r[0], 15);
}

#[test]
fn memory_fallback_keeps_the_retired_prefix_and_fault_address() {
    // add r0,r0,#1; ldr r2,[r1]; add r2,r2,#1; str r2,[r1]; svc 0
    let mut cpu = machine(
        &arm(&[
            0xe280_0001,
            0xe591_2000,
            0xe282_2001,
            0xe581_2000,
            0xef00_0000,
        ]),
        false,
    );
    assert!(cpu.mem.map(DATA, 2 * PAGE, (PROT_R | PROT_W) as u32));
    cpu.st.r[1] = DATA;
    warm(&mut cpu, 5);
    assert_eq!(cpu.mem.read32(DATA).unwrap(), WARM_RUNS);

    let across_pages = DATA + PAGE as u32 - 2;
    cpu.mem.write32(across_pages, 0x12ff_ffff).unwrap();
    cpu.st.r[0] = 0;
    cpu.st.r[1] = across_pages;
    assert_eq!(
        run_from_entry(&mut cpu, 64, NO_STOP_ADDRESS),
        (Stop::Svc, 5)
    );
    assert_eq!(cpu.st.r[0], 1);
    assert_eq!(cpu.mem.read32(across_pages).unwrap(), 0x1300_0000);

    cpu.st.r[0] = 0;
    cpu.st.r[1] = DATA;
    assert!(cpu.mem.protect(DATA, PAGE, PROT_R as u32));
    assert_eq!(
        run_from_entry(&mut cpu, 64, NO_STOP_ADDRESS),
        (Stop::Fault, 3)
    );
    assert_eq!(
        (cpu.st.r[0], cpu.st.r[2], cpu.st.r[15]),
        (1, WARM_RUNS + 1, CODE + 12)
    );
    assert_eq!(cpu.mem.read32(DATA).unwrap(), WARM_RUNS);
    assert_eq!(
        (cpu.last_fault.address, cpu.last_fault.access),
        (DATA, ACCESS_WRITE)
    );
    assert!(cpu.last_fault.protection);
}

#[test]
fn arm_conditions_observe_flags_produced_by_native_code() {
    // adds r0,r0,#1; mov r3,#0x80000000; mov r4,r3; addvs r1,r1,#1;
    // addvc r1,r1,#2; addcs r2,r2,#4; svc 0
    let mut cpu = machine(
        &arm(&[
            0xe290_0001,
            0xe3a0_3102,
            0xe1a0_4003,
            0x6281_1001,
            0x7281_1002,
            0x2282_2004,
            0xef00_0000,
        ]),
        false,
    );
    warm(&mut cpu, 7);
    for (input, result, chosen, carry_add, flags) in [
        (0x7fff_ffff, 0x8000_0000, 1, 0, (true, false, false, true)),
        (0xffff_ffff, 0, 2, 4, (false, true, true, false)),
    ] {
        cpu.st.r[..3].copy_from_slice(&[input, 0, 0]);
        assert_eq!(
            run_from_entry(&mut cpu, 64, NO_STOP_ADDRESS),
            (Stop::Svc, 7)
        );
        assert_eq!(
            &cpu.st.r[..5],
            &[result, chosen, carry_add, 0x8000_0000, 0x8000_0000]
        );
        assert_eq!((cpu.st.n, cpu.st.z, cpu.st.c, cpu.st.v), flags);
    }
}

#[test]
fn thumb_it_arms_are_interpreted_using_compiled_compare_flags() {
    // adds r0,#1; mov r3,r0; cmp r0,#5; ite eq; moveq r1,#1; movne r1,#2;
    // adds r2,r1,#3; svc 0
    let mut cpu = machine(
        &thumb(&[
            0x3001, 0x4603, 0x2805, 0xbf0c, 0x2101, 0x2102, 0x1cca, 0xdf00,
        ]),
        true,
    );
    warm(&mut cpu, 8);
    for (input, chosen) in [(4, 1), (5, 2)] {
        cpu.st.r[0] = input;
        assert_eq!(
            run_from_entry(&mut cpu, 64, NO_STOP_ADDRESS),
            (Stop::Svc, 8)
        );
        assert_eq!(&cpu.st.r[..4], &[input + 1, chosen, chosen + 3, input + 1]);
        assert_eq!(cpu.st.r[15], CODE + 16);
        assert_eq!(cpu.st.it, 0);
        assert!(cpu.st.thumb);
    }
}
