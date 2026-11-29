//! Native equivalents of a few guest routines.
//!
//! The original software compositor spends most of a frame in short pixel loops. When the
//! host has registered the entry address of one of them, the interpreter runs the same
//! arithmetic here instead of decoding the loop instruction by instruction. Every routine
//! is a transcription of the guest code and is checked against it with random inputs.

use crate::cpu::Cpu;
use crate::mem::Fault;

pub const SPAN_NEAREST: u32 = 1;
pub const SPAN_BILINEAR_OPAQUE: u32 = 2;
pub const SPAN_SOURCE_OVER: u32 = 3;
pub const SPAN_NEAREST_OPAQUE: u32 = 4;
pub const SPAN_BILINEAR: u32 = 5;

/// Runs routine `id` with the guest's registers as arguments. Returns `false` when it could not
/// complete, in which case the guest code runs as usual; the routines only write their output
/// span, so starting over is harmless.
pub fn call(cpu: &mut Cpu, id: u32) -> bool {
    let done = match id {
        SPAN_NEAREST => span_nearest(cpu, 0),
        SPAN_NEAREST_OPAQUE => span_nearest(cpu, 0xff00_0000),
        SPAN_BILINEAR_OPAQUE => span_bilinear(cpu, true),
        SPAN_BILINEAR => span_bilinear(cpu, false),
        SPAN_SOURCE_OVER => span_source_over(cpu),
        _ => return false,
    };
    done.is_ok()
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
