//! Native equivalents of a few guest routines.
//!
//! The original software compositor spends most of a frame in short pixel loops. When the
//! host has registered the entry address of one of them, the interpreter runs the same
//! arithmetic here instead of decoding the loop instruction by instruction. Every routine
//! is a transcription of the guest code and is checked against it with random inputs.
//!
//! Some of them stand for a whole guest function and return to its caller. Others stand for
//! one loop in the middle of a function: they leave every register and flag as the loop
//! would and continue at the instruction after it.

use crate::cpu::Cpu;
use crate::mem::Fault;

pub const SPAN_NEAREST: u32 = 1;
pub const SPAN_BILINEAR_OPAQUE: u32 = 2;
pub const SPAN_SOURCE_OVER: u32 = 3;
pub const SPAN_NEAREST_OPAQUE: u32 = 4;
pub const SPAN_BILINEAR: u32 = 5;
pub const EDGE_SETUP: u32 = 6;
pub const EDGE_STEP: u32 = 7;
pub const SPAN_OFFSET: u32 = 8;
pub const LAST: u32 = SPAN_OFFSET;

/// Where the guest goes on after a native routine.
pub enum Next {
    /// To the caller, as the routine's own `pop {..., pc}` would.
    Return,
    /// To this address in the same function.
    Continue(u32),
}

/// Runs routine `id` with the guest's registers as arguments. Returns `None` when it could not
/// complete, in which case the guest code runs as usual: the span routines only write their
/// output span, so starting over is harmless, and the loops check their memory before they
/// change anything.
pub fn call(cpu: &mut Cpu, id: u32) -> Option<Next> {
    let done = match id {
        SPAN_NEAREST => span_nearest(cpu, 0),
        SPAN_NEAREST_OPAQUE => span_nearest(cpu, 0xff00_0000),
        SPAN_BILINEAR_OPAQUE => span_bilinear(cpu, true),
        SPAN_BILINEAR => span_bilinear(cpu, false),
        SPAN_SOURCE_OVER => span_source_over(cpu),
        EDGE_SETUP => return edge_setup(cpu).ok().flatten(),
        EDGE_STEP => return edge_step(cpu).ok().flatten(),
        SPAN_OFFSET => return span_offset(cpu).ok().flatten(),
        _ => return None,
    };
    done.ok().map(|_| Next::Return)
}

#[inline(always)]
fn clamp(value: i32, limit: i32) -> i32 {
    let low = if value <= 0 { 0 } else { value };
    if low >= limit {
        limit
    } else {
        low
    }
}

#[inline(always)]
fn even(word: u32) -> u32 {
    word & 0x00ff_00ff
}

/// The green byte with an opaque alpha above it, as the guest packs the odd bytes of a texel.
#[inline(always)]
fn odd_opaque(word: u32) -> u32 {
    (word >> 8 & 0xff) | 0x00ff_0000
}

/// The green and alpha bytes of a texel, packed like the even ones.
#[inline(always)]
fn odd(word: u32) -> u32 {
    word >> 8 & 0x00ff_00ff
}

struct Texture {
    base: u32,
    stride: u32,
    max_x: i32,
    max_y: i32,
    u: i32,
    du: i32,
    v: i32,
    dv: i32,
}

fn texture(cpu: &mut Cpu, state: u32) -> Result<Texture, Fault> {
    let image = cpu.mem.read32(state)?;
    Ok(Texture {
        base: cpu.mem.read32(image)?,
        stride: cpu.mem.read32(image.wrapping_add(4))?,
        max_x: cpu.mem.read32(image.wrapping_add(0x10))? as i32,
        max_y: cpu.mem.read32(image.wrapping_add(0x14))? as i32,
        u: cpu.mem.read32(state.wrapping_add(0x20))? as i32,
        du: cpu.mem.read32(state.wrapping_add(0x24))? as i32,
        v: cpu.mem.read32(state.wrapping_add(0x28))? as i32,
        dv: cpu.mem.read32(state.wrapping_add(0x2c))? as i32,
    })
}

impl Texture {
    #[inline(always)]
    fn texel(&self, cpu: &mut Cpu, row: u32, x: i32) -> Result<u32, Fault> {
        cpu.mem.read32(self.base.wrapping_add(row).wrapping_add(((x >> 16) as u32) << 2))
    }

    #[inline(always)]
    fn row(&self, y: i32) -> u32 {
        ((y >> 16) as u32).wrapping_mul(self.stride)
    }
}

/// `span(state, count, output)`: one texel per pixel, coordinates in 16.16 fixed point.
/// `alpha` is OR-ed into every texel: zero, or the opaque byte for sources without alpha.
fn span_nearest(cpu: &mut Cpu, alpha: u32) -> Result<(), Fault> {
    let (state, count, mut output) = (cpu.st.r[0], cpu.st.r[1], cpu.st.r[2]);
    if count == 0 {
        return Ok(());
    }
    let mut t = texture(cpu, state)?;
    for _ in 0..count {
        let row = t.row(clamp(t.v, t.max_y));
        let texel = t.texel(cpu, row, clamp(t.u, t.max_x))?;
        cpu.mem.write32(output, texel | alpha)?;
        output = output.wrapping_add(4);
        t.u = t.u.wrapping_add(t.du);
        t.v = t.v.wrapping_add(t.dv);
    }
    Ok(())
}

/// `span(state, count, output)`: four texels blended by the fractions of the coordinates,
/// two channels at a time. The guest has one routine that takes the texels' alpha as opaque
/// and one that blends it like a colour.
fn span_bilinear(cpu: &mut Cpu, opaque: bool) -> Result<(), Fault> {
    let odd_of = if opaque { odd_opaque } else { odd };
    let (state, count, mut output) = (cpu.st.r[0], cpu.st.r[1], cpu.st.r[2]);
    if count == 0 {
        return Ok(());
    }
    let t = texture(cpu, state)?;
    let mut u = t.u.wrapping_sub(0x8000);
    let mut v = t.v.wrapping_sub(0x8000);
    for _ in 0..count {
        let y0 = clamp(v, t.max_y);
        let y1 = clamp(v.wrapping_add(0x10000), t.max_y);
        let x0 = clamp(u, t.max_x);
        let x1 = clamp(u.wrapping_add(0x10000), t.max_x);
        let (row0, row1) = (t.row(y0), t.row(y1));
        let p01 = t.texel(cpu, row0, x1)?;
        let p11 = t.texel(cpu, row1, x1)?;
        let p10 = t.texel(cpu, row1, x0)?;
        let p00 = t.texel(cpu, row0, x0)?;
        let fy = (y0 as u32) >> 8 & 0xff;
        let fx = (x0 as u32) >> 8 & 0xff;
        // Each step is `a + ((b - a) * fraction >> 8)` on two packed channels, without carries
        // being kept apart; the guest masks afterwards, and so does this.
        let lerp = |a: u32, b: u32, f: u32| a.wrapping_add(b.wrapping_sub(a).wrapping_mul(f) >> 8);
        let even_right = even(lerp(even(p01), even(p11), fy));
        let even_left = even(lerp(even(p00), even(p10), fy));
        let odd_left = even(lerp(odd_of(p00), odd_of(p10), fy));
        let odd_right = even(lerp(odd_of(p01), odd_of(p11), fy));
        let low = even(lerp(even_left, even_right, fx));
        let high = (odd_right.wrapping_sub(odd_left).wrapping_mul(fx).wrapping_add(odd_left << 8)) & !0x00ff_00ff;
        cpu.mem.write32(output, low | high)?;
        output = output.wrapping_add(4);
        u = u.wrapping_add(t.du);
        v = v.wrapping_add(t.dv);
    }
    Ok(())
}

/// `span(output, under, over, count)`: premultiplied source-over.
fn span_source_over(cpu: &mut Cpu) -> Result<(), Fault> {
    let (mut output, mut under, mut over, mut count) = (cpu.st.r[0], cpu.st.r[1], cpu.st.r[2], cpu.st.r[3]);
    let blend = |below: u32, above: u32| {
        let keep = 0x100u32.wrapping_sub(above >> 24);
        let low = even(below).wrapping_mul(keep) >> 8 & 0x00ff_00ff;
        let high = (below >> 8 & 0x00ff_00ff).wrapping_mul(keep) & !0x00ff_00ff;
        above.wrapping_add(low | high)
    };
    // The guest handles two pixels at a time and reads both before it writes either.
    while count > 1 {
        let (above0, above1) = (cpu.mem.read32(over)?, cpu.mem.read32(over.wrapping_add(4))?);
        let (below0, below1) = (cpu.mem.read32(under)?, cpu.mem.read32(under.wrapping_add(4))?);
        cpu.mem.write32(output, blend(below0, above0))?;
        cpu.mem.write32(output.wrapping_add(4), blend(below1, above1))?;
        output = output.wrapping_add(8);
        under = under.wrapping_add(8);
        over = over.wrapping_add(8);
        count -= 2;
    }
    if count == 1 {
        let above = cpu.mem.read32(over)?;
        let below = cpu.mem.read32(under)?;
        cpu.mem.write32(output, blend(below, above))?;
    }
    Ok(())
}

// The polygon rasterizer keeps up to 32 interpolated values per edge and names the ones in use
// with a bit mask. Its loops walk the mask one bit at a time, also over the unused positions,
// and the compiler placed the scalar arithmetic in Advanced SIMD registers, so every operation
// works on two lanes of which only the lower one carries a value. The upper lanes are computed
// here as well, so the registers end up exactly as the guest code leaves them.

/// Number of times a loop of the form `do { ...; mask >>= 1 } while mask != 0` runs.
#[inline(always)]
fn mask_steps(mask: u32) -> u32 {
    (32 - mask.leading_zeros()).max(1)
}

/// Whether `count` words from `address` can be read and written. Probing the first and the last
/// word is enough for these arrays, which are shorter than a page.
fn writable(cpu: &mut Cpu, address: u32, count: u32) -> bool {
    let last = address.wrapping_add((count - 1) * 4);
    for probe in [address, last] {
        match cpu.mem.read32(probe) {
            Ok(value) if cpu.mem.write32(probe, value).is_ok() => {}
            _ => return false,
        }
    }
    true
}

#[inline(always)]
fn low(register: u64, word: u32) -> u64 {
    register & !0xffff_ffff | word as u64
}

/// Leaves the flags as `cmp` leaves them for equal operands, which is how these loops end.
fn flags_equal(cpu: &mut Cpu) {
    cpu.st.n = false;
    cpu.st.z = true;
    cpu.st.c = true;
    cpu.st.v = false;
}

/// The loop at 0x314b7762: for every value in use, the slope between two edge ends and the
/// value where the edge crosses the centre of the scanline.
///
/// r4 mask, r2 and r3 the two ends, lr the slopes, r0 the values; d0 holds the reciprocal of the
/// edge's height and d16 the distance to the scanline.
fn edge_setup(cpu: &mut Cpu) -> Result<Option<Next>, Fault> {
    let st = &cpu.st;
    let (mut mask, mut end, mut start, mut slopes, mut values) = (st.r[4], st.r[2], st.r[3], st.r[14], st.r[0]);
    let (d0, mut d1, mut d2, d16, mut d17) = (st.d[0], st.d[1], st.d[2], st.d[16], st.d[17]);
    let steps = mask_steps(mask);
    for array in [end, start, slopes, values] {
        if !writable(cpu, array, steps) {
            return Ok(None);
        }
    }
    loop {
        if mask & 1 != 0 {
            d1 = low(d1, cpu.mem.read32(start)?);
            d2 = low(d2, cpu.mem.read32(end)?);
            d17 = crate::simd::float_pair(d2, d1, |x, y| x - y);
            d1 = crate::simd::float_pair(d17, d0, |x, y| x * y);
            cpu.mem.write32(slopes, d1 as u32)?;
            d17 = crate::simd::float_pair(d1, d16, |x, y| x * y);
            d1 = low(d1, cpu.mem.read32(start)?);
            d1 = crate::simd::float_pair(d1, d17, |x, y| x + y);
            cpu.mem.write32(values, d1 as u32)?;
        }
        slopes = slopes.wrapping_add(4);
        values = values.wrapping_add(4);
        end = end.wrapping_add(4);
        start = start.wrapping_add(4);
        mask >>= 1;
        if mask == 0 {
            break;
        }
    }
    let st = &mut cpu.st;
    (st.r[4], st.r[5], st.r[9]) = (0, 0, 0);
    (st.r[2], st.r[3], st.r[14], st.r[0]) = (end, start, slopes, values);
    (st.d[1], st.d[2], st.d[17]) = (d1, d2, d17);
    flags_equal(cpu);
    Ok(Some(Next::Continue(0x314b_77ae)))
}

/// One pass of `values[i] += slopes[i]` over the values in use.
fn add_slopes(cpu: &mut Cpu, mut mask: u32, mut slopes: u32, mut values: u32, d0: &mut u64, d1: &mut u64) -> Result<(u32, u32), Fault> {
    loop {
        if mask & 1 != 0 {
            *d0 = low(*d0, cpu.mem.read32(slopes)?);
            *d1 = low(*d1, cpu.mem.read32(values)?);
            *d0 = crate::simd::float_pair(*d1, *d0, |x, y| x + y);
            cpu.mem.write32(values, *d0 as u32)?;
        }
        slopes = slopes.wrapping_add(4);
        values = values.wrapping_add(4);
        mask >>= 1;
        if mask == 0 {
            return Ok((slopes, values));
        }
    }
}

/// The two loops from 0x314b781c to 0x314b7884: both edges move down one scanline.
///
/// r4 mask for the first edge (r3 slopes, r2 values); r9 mask for the second, whose arrays are
/// in the function's frame.
fn edge_step(cpu: &mut Cpu) -> Result<Option<Next>, Fault> {
    let st = &cpu.st;
    let (first, second, sp) = (st.r[4], st.r[9], st.r[13]);
    let (slopes, values) = (st.r[3], st.r[2]);
    let (other_slopes, other_values) = (sp.wrapping_add(0x1b0), sp.wrapping_add(0x250));
    let (mut d0, mut d1) = (st.d[0], st.d[1]);
    for (array, mask) in [(slopes, first), (values, first), (other_slopes, second), (other_values, second)] {
        if !writable(cpu, array, mask_steps(mask)) {
            return Ok(None);
        }
    }
    add_slopes(cpu, first, slopes, values, &mut d0, &mut d1)?;
    let (slopes_end, values_end) = add_slopes(cpu, second, other_slopes, other_values, &mut d0, &mut d1)?;
    let st = &mut cpu.st;
    (st.r[2], st.r[3], st.r[4], st.r[14]) = (0, 0, 0, 0);
    st.r[5] = second;
    (st.r[0], st.r[1]) = (slopes_end, values_end);
    (st.d[0], st.d[1]) = (d0, d1);
    flags_equal(cpu);
    Ok(Some(Next::Continue(0x314b_7884)))
}

/// The loops at 0x314b6cee and 0x314b6d30: `values[i] += slopes[i] * distance` for the values
/// in use, with the distance in d16. r6 mask, r2 slopes, r3 values; r1 is zero.
fn span_offset(cpu: &mut Cpu) -> Result<Option<Next>, Fault> {
    let st = &cpu.st;
    let (mut mask, mut slopes, mut values) = (st.r[6], st.r[2], st.r[3]);
    let (mut d0, mut d1, d16, mut d17) = (st.d[0], st.d[1], st.d[16], st.d[17]);
    let steps = mask_steps(mask);
    if st.r[1] != 0 || !writable(cpu, slopes, steps) || !writable(cpu, values, steps) {
        return Ok(None);
    }
    loop {
        if mask & 1 != 0 {
            d1 = low(d1, cpu.mem.read32(slopes)?);
            d17 = crate::simd::float_pair(d1, d16, |x, y| x * y);
            d0 = low(d0, cpu.mem.read32(values)?);
            d0 = crate::simd::float_pair(d0, d17, |x, y| x + y);
            cpu.mem.write32(values, d0 as u32)?;
        }
        slopes = slopes.wrapping_add(4);
        values = values.wrapping_add(4);
        mask >>= 1;
        if mask == 0 {
            break;
        }
    }
    let after = cpu.st.r[15].wrapping_add(0x30);
    let st = &mut cpu.st;
    (st.r[5], st.r[6]) = (0, 0);
    (st.r[2], st.r[3]) = (slopes, values);
    (st.d[0], st.d[1], st.d[17]) = (d0, d1, d17);
    flags_equal(cpu);
    Ok(Some(Next::Continue(after)))
}
