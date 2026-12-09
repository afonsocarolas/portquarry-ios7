//! Native equivalents of QuartzCore's region (`CA::Shape`) set operations in the iPhone3,1 10A403
//! shared cache. A shape is a list of rows, each `[y, length, x...]` with `length` counting its
//! own two words, ended by `0x7fffffff`; a row's x values alternate between entering and leaving
//! the shape, and a row holds until the next one. The operations append their rows to a
//! `ShapeHandle`: the buffer at [0] (its capacity in words at [4]), the next free word at [4],
//! the row being written at [8], and the row before it at [0xc].
use std::collections::HashMap;

use crate::cpu::Cpu;
use crate::mem::Fault;
use crate::native::{Next, PRESERVED};

const END: u32 = 0x7fff_ffff;
/// `CA::ShapeHandle::finish(const int*)`, to which the operations pass the rows left over.
const FINISH: u32 = 0x3144_90d8;

/// Guest memory as an operation sees it: its writes are held back until it has run to the end
/// without needing a larger buffer, so that the guest can do it over when it does.
struct Pending<'a> {
    cpu: &'a mut Cpu,
    writes: HashMap<u32, u32>,
    steps: u32,
}

impl Pending<'_> {
    fn read(&mut self, address: u32) -> Result<u32, Fault> {
        self.steps += 1;
        if self.steps > 1 << 20 {
            return Err(Fault { address, access: 0, size: 4, protection: false });
        }
        match self.writes.get(&address) {
            Some(value) => Ok(*value),
            None => self.cpu.mem.read32(address),
        }
    }

    fn write(&mut self, address: u32, value: u32) {
        self.writes.insert(address, value);
    }

    fn commit(self) -> Result<(), Fault> {
        for (address, value) in self.writes {
            self.cpu.mem.write32(address, value)?;
        }
        Ok(())
    }
}

/// The end of a row: its length written, and the row dropped when it has the same x values as
/// the row before it, as at 0x3144900c.
fn close_row(memory: &mut Pending, free: &mut u32, row: &mut u32, previous: &mut u32) -> Result<(), Fault> {
    let length = ((free.wrapping_sub(*row)) as i32 >> 2) as u32;
    memory.write(row.wrapping_add(4), length);
    if *previous != 0 && memory.read(previous.wrapping_add(4))? == length {
        let mut index = 2u32;
        loop {
            if length == index {
                *free = *row;
                return Ok(());
            }
            let before = memory.read(previous.wrapping_add(index * 4))?;
            let now = memory.read(row.wrapping_add(index * 4))?;
            index = index.wrapping_add(1);
            if before != now {
                break;
            }
        }
    }
    *previous = *row;
    *row = *free;
    Ok(())
}

/// `CA::(anonymous)::shape_subtract(ShapeHandle&, const int* a, const int* b)` at 0x31448f2c:
/// the rows of `a` less those of `b`, row by row, until either runs out; the rest of `a` goes to
/// `ShapeHandle::finish`, which the guest reaches by a tail call. When the buffer has to grow,
/// the guest does it all.
pub(crate) fn shape_subtract(cpu: &mut Cpu) -> Result<Option<Next>, Fault> {
    let r = cpu.st.r;
    let handle = r[0];
    let mut memory = Pending { cpu, writes: HashMap::new(), steps: 0 };
    let base = memory.read(handle)?;
    let capacity = memory.read(base.wrapping_add(4))?;
    let mut free = memory.read(handle.wrapping_add(4))?;
    let mut row = memory.read(handle.wrapping_add(8))?;
    let mut previous = memory.read(handle.wrapping_add(12))?;
    // The rows of b and a in force, which the frame keeps, and the next rows of each.
    let (mut held_b, mut held_a) = (r[2].wrapping_add(8), r[1].wrapping_add(8));
    let (mut a, mut b) = (r[1].wrapping_add(8), r[2].wrapping_add(8));
    let rest = loop {
        let a_y = memory.read(a)?;
        if a_y == END {
            break a;
        }
        let mut y = memory.read(b)?;
        if y == END {
            break a;
        }
        let order = a_y.wrapping_sub(y) as i32;
        let (a_length, b_length, next_a, next_b);
        if order >= 1 {
            a_length = memory.read(held_a.wrapping_add(4))?;
            next_a = a;
            b_length = memory.read(b.wrapping_add(4))?;
            held_b = b;
            next_b = b.wrapping_add(b_length.wrapping_mul(4));
        } else {
            a_length = memory.read(a.wrapping_add(4))?;
            let after = a.wrapping_add(a_length.wrapping_mul(4));
            held_a = a;
            if order <= -1 {
                next_b = b;
                next_a = after;
                y = a_y;
                b_length = memory.read(held_b.wrapping_add(4))?;
            } else {
                next_a = after;
                b_length = memory.read(b.wrapping_add(4))?;
                held_b = b;
                next_b = b.wrapping_add(b_length.wrapping_mul(4));
            }
        }
        let mut a_left = a_length.wrapping_sub(2);
        let needed = (free.wrapping_add(a_left.wrapping_add(b_length).wrapping_mul(4)).wrapping_sub(base)) as i32 >> 2;
        if needed > capacity as i32 {
            return Ok(None);
        }
        memory.write(free, y);
        memory.write(free.wrapping_add(4), 0);
        free = free.wrapping_add(8);
        let mut a_x = held_a.wrapping_add(8);
        let a_done = 'merge: {
            if a_left == 0 {
                break 'merge true;
            }
            let mut b_left = b_length.wrapping_sub(2);
            if b_left == 0 {
                break 'merge false;
            }
            let mut b_x = held_b.wrapping_add(8);
            let mut state = 0u32;
            loop {
                let bv = memory.read(b_x)?;
                let av = memory.read(a_x)?;
                let difference = av.wrapping_sub(bv) as i32;
                let (next, value);
                if difference > 0 {
                    next = state ^ 2;
                    b_left = b_left.wrapping_sub(1);
                    b_x = b_x.wrapping_add(4);
                    value = bv;
                } else {
                    a_left = a_left.wrapping_sub(1);
                    a_x = a_x.wrapping_add(4);
                    if difference == 0 {
                        next = state ^ 3;
                        b_left = b_left.wrapping_sub(1);
                        b_x = b_x.wrapping_add(4);
                        value = bv;
                    } else {
                        next = state ^ 1;
                        value = av;
                    }
                }
                if state == 1 || next == 1 {
                    memory.write(free, value);
                    free = free.wrapping_add(4);
                }
                if a_left == 0 {
                    break 'merge true;
                }
                state = next;
                if b_left == 0 {
                    break 'merge false;
                }
            }
        };
        if !a_done {
            for index in 0..a_left {
                let value = memory.read(a_x.wrapping_add(index * 4))?;
                memory.write(free.wrapping_add(index * 4), value);
            }
            free = free.wrapping_add(a_left.wrapping_mul(4));
        }
        close_row(&mut memory, &mut free, &mut row, &mut previous)?;
        a = next_a;
        b = next_b;
    };
    memory.write(handle.wrapping_add(4), free);
    memory.write(handle.wrapping_add(8), row);
    memory.write(handle.wrapping_add(12), previous);
    memory.commit()?;
    cpu.st.r[0] = handle;
    cpu.st.r[1] = rest;
    Ok(Some(Next::Resume(FINISH, PRESERVED | 0b11 | 1 << 14)))
}
