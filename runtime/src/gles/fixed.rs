use super::{symbol, words, Context, Host, Operation as Hook};
use pqcpu::mem::Memory;
use std::io;

#[derive(Clone, Copy)]
pub(super) enum Operation {
    AlphaFunc,
    ColorBytes,
    DepthRange,
    Fog,
    FogFixed,
    FogVector,
    GetFloat,
    Light,
    LightModel,
    LightModelVector,
    LightVector,
    LineWidth,
    Material,
    MaterialVector,
    Normal,
    PolygonOffset,
    Frustum,
    MultMatrix,
    PopMatrix,
    PushMatrix,
    Rotate,
    Scale,
    ShadeModel,
    TextureEnvironment,
    TextureEnvironmentVector,
    Translate,
}

pub(super) const HOOKS: &[(&str, Hook)] = &[
    ("_glAlphaFunc", Hook::Fixed(Operation::AlphaFunc)),
    ("_glColor4ub", Hook::Fixed(Operation::ColorBytes)),
    ("_glDepthRangef", Hook::Fixed(Operation::DepthRange)),
    ("_glFogf", Hook::Fixed(Operation::Fog)),
    ("_glFogx", Hook::Fixed(Operation::FogFixed)),
    ("_glGetFloatv", Hook::Fixed(Operation::GetFloat)),
    ("_glLightf", Hook::Fixed(Operation::Light)),
    ("_glLightfv", Hook::Fixed(Operation::LightVector)),
    ("_glLightModelf", Hook::Fixed(Operation::LightModel)),
    ("_glLightModelfv", Hook::Fixed(Operation::LightModelVector)),
    ("_glLineWidth", Hook::Fixed(Operation::LineWidth)),
    ("_glMaterialf", Hook::Fixed(Operation::Material)),
    ("_glMaterialfv", Hook::Fixed(Operation::MaterialVector)),
    ("_glNormal3f", Hook::Fixed(Operation::Normal)),
    ("_glPolygonOffset", Hook::Fixed(Operation::PolygonOffset)),
    ("_glFogfv", Hook::Fixed(Operation::FogVector)),
    ("_glFrustumf", Hook::Fixed(Operation::Frustum)),
    ("_glMultMatrixf", Hook::Fixed(Operation::MultMatrix)),
    ("_glPopMatrix", Hook::Fixed(Operation::PopMatrix)),
    ("_glPushMatrix", Hook::Fixed(Operation::PushMatrix)),
    ("_glRotatef", Hook::Fixed(Operation::Rotate)),
    ("_glScalef", Hook::Fixed(Operation::Scale)),
    ("_glShadeModel", Hook::Fixed(Operation::ShadeModel)),
    ("_glTexEnvf", Hook::Fixed(Operation::TextureEnvironment)),
    ("_glTexEnvfv", Hook::Fixed(Operation::TextureEnvironmentVector)),
    ("_glTranslatef", Hook::Fixed(Operation::Translate)),
];

pub(super) fn call(
    context: &mut Context,
    host: &Host,
    operation: Operation,
    [a, b, c, d]: [u32; 4],
    stack: u32,
    memory: &mut Memory,
) -> io::Result<u32> {
    use Operation::*;
    if context.host_index != 0 {
        return Ok(context.reject());
    }
    match operation {
        AlphaFunc => gl!(host, c"glAlphaFunc", (u32, f32), a, f32::from_bits(b)),
        ColorBytes => gl!(
            host,
            c"glColor4ub",
            (u8, u8, u8, u8),
            a as u8,
            b as u8,
            c as u8,
            d as u8
        ),
        DepthRange => {
            let (near, far) = (f32::from_bits(a), f32::from_bits(b));
            if cfg!(target_os = "macos") {
                gl!(host, c"glDepthRange", (f64, f64), near.into(), far.into());
            } else {
                gl!(host, c"glDepthRangef", (f32, f32), near, far);
            }
        }
        Fog => gl!(host, c"glFogf", (u32, f32), a, f32::from_bits(b)),
        FogFixed => {
            // GL_FOG_MODE takes an enum. The other fog parameters are 16.16 fixed point.
            let value = if a == 0x0b65 { b as f32 } else { b as i32 as f32 / 65536.0 };
            gl!(host, c"glFogf", (u32, f32), a, value);
        }
        GetFloat => {
            // Games read the matrices back, as Minecraft PE does to cull chunks outside the view.
            let count = match a {
                0x0ba6..=0x0ba8 => 16,                  // Modelview, projection and texture matrices.
                0x0b00 | 0x0b66 | 0x0c22 => 4,          // Current color, fog color, clear color.
                0x0b70 | 0x846d | 0x846e | 0x0b12 => 2, // Depth range, point and line size ranges.
                0x0b21 | 0x0b62..=0x0b64 | 0x0b73 | 0x8038 | 0x2a00 | 0x0b11 => 1,
                _ => return Ok(context.reject()),
            };
            let mut values = [0f32; 16];
            gl!(host, c"glGetFloatv", (u32, *mut f32), a, values.as_mut_ptr());
            let bytes: Vec<u8> = values[..count].iter().flat_map(|value| value.to_le_bytes()).collect();
            if !memory.write_raw(b, &bytes) {
                return Ok(context.reject());
            }
        }
        Light => gl!(host, c"glLightf", (u32, u32, f32), a, b, f32::from_bits(c)),
        LightModel => gl!(host, c"glLightModelf", (u32, f32), a, f32::from_bits(b)),
        Material => gl!(host, c"glMaterialf", (u32, u32, f32), a, b, f32::from_bits(c)),
        LightVector | LightModelVector | MaterialVector | TextureEnvironmentVector => {
            let (target, parameter, address) = match operation {
                LightModelVector => (0, a, b),
                _ => (a, b, c),
            };
            let count = match (operation, parameter) {
                // Spot direction is three floats. Colors, positions and the
                // texture environment color are four.
                (LightVector, 0x1204) => 3,
                (LightVector, 0x1200..=0x1203) => 4,
                (LightModelVector, 0x0b53) => 4,
                (MaterialVector, 0x1200..=0x1202 | 0x1600 | 0x1602) => 4,
                (TextureEnvironmentVector, 0x2201) => 4,
                _ => 1,
            };
            let mut bytes = [0u8; 16];
            if !memory.read_raw(address, &mut bytes[..count * 4]) {
                return Ok(context.reject());
            }
            let values = bytes.as_chunks::<4>().0.iter().map(|value| f32::from_le_bytes(*value));
            let values: Vec<f32> = values.collect();
            match operation {
                LightVector => gl!(host, c"glLightfv", (u32, u32, *const f32), target, parameter, values.as_ptr()),
                MaterialVector => gl!(host, c"glMaterialfv", (u32, u32, *const f32), target, parameter, values.as_ptr()),
                TextureEnvironmentVector => gl!(host, c"glTexEnvfv", (u32, u32, *const f32), target, parameter, values.as_ptr()),
                _ => gl!(host, c"glLightModelfv", (u32, *const f32), parameter, values.as_ptr()),
            }
        }
        LineWidth => gl!(host, c"glLineWidth", (f32), f32::from_bits(a)),
        Normal => gl!(
            host,
            c"glNormal3f",
            (f32, f32, f32),
            f32::from_bits(a),
            f32::from_bits(b),
            f32::from_bits(c)
        ),
        PolygonOffset => gl!(
            host,
            c"glPolygonOffset",
            (f32, f32),
            f32::from_bits(a),
            f32::from_bits(b)
        ),
        FogVector => {
            // GL_FOG_COLOR takes four floats. The other fog parameters take one.
            let value = if a == 0x0b66 {
                words::<4>(memory, b)
            } else {
                words::<1>(memory, b).map(|[value]| [value, 0, 0, 0])
            };
            let Some(value) = value.map(|value| value.map(f32::from_bits)) else {
                return Ok(context.reject());
            };
            gl!(host, c"glFogfv", (u32, *const f32), a, value.as_ptr());
        }
        Frustum => {
            let Some([e, f]) = words(memory, stack) else {
                return Ok(context.reject());
            };
            let [a, b, c, d, e, f] = [a, b, c, d, e, f].map(f32::from_bits);
            if cfg!(target_os = "macos") {
                gl!(
                    host,
                    c"glFrustum",
                    (f64, f64, f64, f64, f64, f64),
                    a.into(),
                    b.into(),
                    c.into(),
                    d.into(),
                    e.into(),
                    f.into()
                );
            } else {
                gl!(
                    host,
                    c"glFrustumf",
                    (f32, f32, f32, f32, f32, f32),
                    a,
                    b,
                    c,
                    d,
                    e,
                    f
                );
            }
        }
        MultMatrix => {
            let Some(matrix) = words::<16>(memory, a).map(|matrix| matrix.map(f32::from_bits))
            else {
                return Ok(context.reject());
            };
            gl!(host, c"glMultMatrixf", (*const f32), matrix.as_ptr());
        }
        PopMatrix => gl!(host, c"glPopMatrix", ()),
        PushMatrix => gl!(host, c"glPushMatrix", ()),
        Rotate => gl!(
            host,
            c"glRotatef",
            (f32, f32, f32, f32),
            f32::from_bits(a),
            f32::from_bits(b),
            f32::from_bits(c),
            f32::from_bits(d)
        ),
        ShadeModel => gl!(host, c"glShadeModel", (u32), a),
        TextureEnvironment => gl!(host, c"glTexEnvf", (u32, u32, f32), a, b, f32::from_bits(c)),
        Scale | Translate => {
            let name = match operation {
                Scale => c"glScalef",
                _ => c"glTranslatef",
            };
            let apply: unsafe extern "C" fn(f32, f32, f32) = symbol(host, name)?;
            unsafe { apply(f32::from_bits(a), f32::from_bits(b), f32::from_bits(c)) };
        }
    }
    Ok(0)
}
