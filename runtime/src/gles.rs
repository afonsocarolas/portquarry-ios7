//! For the verified iPhone 4 iOS 6 cache, translate EAGL and OpenGL ES 1.1 guest calls.
mod host;

use crate::DisplayFrame;
use host::Host;
use pqcpu::{cpu::Cpu, mem::Memory};
use std::collections::HashMap;
use std::ffi::{c_void, CStr};
use std::io;
use std::ptr;

const WIDTH: i32 = 320;
const HEIGHT: i32 = 480;
const FRAMEBUFFER: u32 = 0x8d40;
const FRAMEBUFFER_COMPLETE: u32 = 0x8cd5;
const RENDERBUFFER: u32 = 0x8d41;
const RGBA: u32 = 0x1908;
const UNSIGNED_BYTE: u32 = 0x1401;
const MAX_TRANSFER: usize = 16 * 1024 * 1024;
const INVALID_OPERATION: u32 = 0x0502;

#[derive(Clone, Copy)]
enum Operation {
    Initialize,
    InitializeShared,
    SetCurrent,
    Current,
    Api,
    Deallocate,
    Storage,
    Present,
    BindFramebuffer,
    BindRenderbuffer,
    ConnectRenderbuffer,
    CheckFramebuffer,
    RenderbufferParameter,
    GenFramebuffers,
    GenRenderbuffers,
    GenTextures,
    Clear,
    ClearColor,
    Viewport,
    Identity,
    Ortho,
    MatrixMode,
    Blend,
    Enable,
    Disable,
    BindTexture,
    TextureParameter,
    UploadTexture,
    VertexPointer,
    ColorPointer,
    TexcoordPointer,
    EnableArray,
    DisableArray,
    DrawArrays,
    Error,
}

const HOOKS: &[(u32, Operation)] = &[
    (0x36a63234, Operation::Initialize),
    (0x36a632f4, Operation::InitializeShared),
    (0x36a63ac8, Operation::SetCurrent),
    (0x36a63b68, Operation::Current),
    (0x36a63b7c, Operation::Api),
    (0x36a639b4, Operation::Deallocate),
    (0x36a63ba4, Operation::Storage),
    (0x36a63d8c, Operation::Present),
    (0x36a62158, Operation::BindFramebuffer),
    (0x36a62660, Operation::BindFramebuffer),
    (0x36a62094, Operation::BindRenderbuffer),
    (0x36a6259c, Operation::BindRenderbuffer),
    (0x36a6222c, Operation::ConnectRenderbuffer),
    (0x36a626d0, Operation::ConnectRenderbuffer),
    (0x36a621ac, Operation::CheckFramebuffer),
    (0x36a626b4, Operation::CheckFramebuffer),
    (0x36a6261c, Operation::RenderbufferParameter),
    (0x36a62190, Operation::GenFramebuffers),
    (0x36a62698, Operation::GenFramebuffers),
    (0x36a620cc, Operation::GenRenderbuffers),
    (0x36a625d4, Operation::GenRenderbuffers),
    (0x36a605d0, Operation::GenTextures),
    (0x36a60044, Operation::BindTexture),
    (0x36a610a8, Operation::TextureParameter),
    (0x36a61010, Operation::UploadTexture),
    (0x36a60060, Operation::Blend),
    (0x36a6007c, Operation::Clear),
    (0x36a60094, Operation::ClearColor),
    (0x36a603c0, Operation::Disable),
    (0x36a60444, Operation::Enable),
    (0x36a60a50, Operation::Identity),
    (0x36a60b44, Operation::MatrixMode),
    (0x36a60c10, Operation::Ortho),
    (0x36a611fc, Operation::Viewport),
    (0x36a60268, Operation::ColorPointer),
    (0x36a60f1c, Operation::TexcoordPointer),
    (0x36a611d0, Operation::VertexPointer),
    (0x36a603dc, Operation::DisableArray),
    (0x36a60460, Operation::EnableArray),
    (0x36a603f8, Operation::DrawArrays),
    (0x36a60640, Operation::Error),
];

type ContextHandle = *mut c_void;

#[derive(Default)]
pub(crate) struct Gles {
    host: Option<Host>,
    contexts: HashMap<u32, Context>,
    current: HashMap<u32, u32>,
    frame: Option<DisplayFrame>,
    capturing: bool,
}

struct Context {
    handle: ContextHandle,
    drawable: bool,
    default_surface: bool,
    error: u32,
    arrays: [Option<Array>; 3],
    enabled: [bool; 3],
}

#[derive(Clone, Copy)]
struct Array {
    count: u32,
    format: u32,
    components: u32,
    stride: u32,
    address: u32,
}

impl Gles {
    pub(crate) fn install(cpu: &mut Cpu) {
        for &(address, _) in HOOKS {
            cpu.breaks.insert(address);
            cpu.mark(address);
        }
    }

    pub(crate) fn has_frame(&self) -> bool {
        self.frame.is_some()
    }

    pub(crate) fn take_frame(&mut self) -> Option<DisplayFrame> {
        self.frame.take()
    }

    pub(crate) fn capture(&mut self) {
        self.capturing = true;
    }

    pub(crate) fn invoke(&mut self, cpu: &mut Cpu, thread: u32) -> io::Result<Option<u32>> {
        let Some((_, operation)) = HOOKS.iter().find(|(address, _)| *address == cpu.st.r[15])
        else {
            return Err(io::Error::other("unhandled guest breakpoint"));
        };
        let parts: [u32; 4] = cpu.st.r[..4].try_into().unwrap();
        let [receiver, _, argument, layer] = parts;
        let current = self.current.get(&thread).copied().unwrap_or(0);
        let result = match operation {
            Operation::Initialize | Operation::InitializeShared => {
                if argument != 1
                    || receiver == 0
                    || matches!(operation, Operation::InitializeShared) && layer != 0
                {
                    return Ok(None);
                }
                if self.contexts.contains_key(&receiver) {
                    return Ok(Some(receiver));
                }
                if self.contexts.len() >= 8 {
                    return Ok(Some(0));
                }
                if self.host.is_none() {
                    self.host = Some(Host::open()?);
                }
                let Some(handle) = self.host.as_ref().and_then(Host::create_context) else {
                    return Err(io::Error::other(
                        "cannot initialize an OpenGL ES 1.1 context on this host",
                    ));
                };
                self.contexts.insert(
                    receiver,
                    Context {
                        handle,
                        drawable: false,
                        default_surface: false,
                        error: 0,
                        arrays: [None; 3],
                        enabled: [false; 3],
                    },
                );
                receiver
            }
            Operation::SetCurrent => {
                let Some(host) = self.host.as_mut() else {
                    return Ok(None);
                };
                let handle = if argument == 0 {
                    ptr::null_mut()
                } else if let Some(context) = self.contexts.get(&argument) {
                    context.handle
                } else {
                    self.current.remove(&thread);
                    host.make_current(ptr::null_mut());
                    return Ok(None);
                };
                if !host.make_current(handle) {
                    return Ok(Some(0));
                }
                self.current.insert(thread, argument);
                1
            }
            Operation::Current => {
                if self.host.is_some() {
                    current
                } else {
                    return Ok(None);
                }
            }
            Operation::Api => {
                if self.contexts.contains_key(&receiver) {
                    1
                } else {
                    return Ok(None);
                }
            }
            Operation::Deallocate => {
                if let Some(context) = self.contexts.remove(&receiver) {
                    self.current.retain(|_, object| *object != receiver);
                    self.host.as_mut().unwrap().destroy_context(context.handle);
                }
                return Ok(None); // The Objective-C object itself is released by the original method.
            }
            _ => {
                let Some(context) = self.contexts.get_mut(&current) else {
                    return Ok(None);
                };
                let host = self.host.as_mut().unwrap();
                if !host.make_current(context.handle) {
                    return Ok(Some(context.reject()));
                }
                if matches!(operation, Operation::Storage | Operation::Present) {
                    if receiver != current || argument != RENDERBUFFER {
                        return Ok(Some(0));
                    }
                    if matches!(operation, Operation::Storage) {
                        u32::from(layer != 0 && context.allocate_drawable(host)?)
                    } else if context.drawable
                        && context.framebuffer_status(host, FRAMEBUFFER)? == FRAMEBUFFER_COMPLETE
                    {
                        if self.capturing {
                            self.frame = Some(read_drawable(host)?);
                        }
                        1
                    } else {
                        0
                    }
                } else {
                    context.call(host, *operation, parts, cpu.st.r[13], &mut cpu.mem)?
                }
            }
        };
        Ok(Some(result))
    }
}

impl Drop for Gles {
    fn drop(&mut self) {
        if let Some(host) = self.host.as_mut() {
            for (_, context) in self.contexts.drain() {
                host.destroy_context(context.handle);
            }
        }
    }
}

fn symbol<T: Copy>(host: &Host, name: &CStr) -> io::Result<T> {
    host.symbol(name).ok_or_else(|| {
        io::Error::other(format!(
            "host OpenGL entry {} is unavailable",
            name.to_string_lossy()
        ))
    })
}

fn framebuffer_symbol<T: Copy>(host: &Host, desktop: &CStr, embedded: &CStr) -> io::Result<T> {
    host.framebuffer_symbol(desktop, embedded).ok_or_else(|| {
        io::Error::other(format!(
            "host OpenGL framebuffer entry {} is unavailable",
            embedded.to_string_lossy()
        ))
    })
}

macro_rules! gl {
    ($host:ident, $name:literal, ($($arg:ty),*) $(-> $out:ty)? $(, $value:expr)*) => {{
        let function: unsafe extern "C" fn($($arg),*) $(-> $out)? = symbol($host, $name)?;
        unsafe { function($($value),*) }
    }};
}

macro_rules! fbo {
    ($host:ident, $desktop:literal, $embedded:literal, ($($arg:ty),*) $(-> $out:ty)? $(, $value:expr)*) => {{
        let function: unsafe extern "C" fn($($arg),*) $(-> $out)? = framebuffer_symbol($host, $desktop, $embedded)?;
        unsafe { function($($value),*) }
    }};
}

impl Context {
    fn reject(&mut self) -> u32 {
        if self.error == 0 {
            self.error = INVALID_OPERATION;
        }
        0
    }

    fn allocate_drawable(&mut self, host: &Host) -> io::Result<bool> {
        let pending = gl!(host, c"glGetError", () -> u32);
        if self.error == 0 {
            self.error = pending;
        }
        self.drawable = false;
        // RGBA8 is optional in GLES 1.1. Fall back to its required RGBA4 format on those drivers.
        for format in [0x8058, 0x8056] {
            fbo!(
                host,
                c"glRenderbufferStorageEXT",
                c"glRenderbufferStorageOES",
                (u32, u32, i32, i32),
                RENDERBUFFER,
                format,
                WIDTH,
                HEIGHT
            );
            if gl!(host, c"glGetError", () -> u32) == 0 {
                self.drawable = true;
                break;
            }
        }
        if !self.drawable && cfg!(target_os = "android") {
            // Some Android emulators reject GLES 1 renderbuffer formats. The EGL pixel buffer
            // can serve as a fullscreen drawable at the same extent.
            fbo!(
                host,
                c"glBindFramebufferEXT",
                c"glBindFramebufferOES",
                (u32, u32),
                FRAMEBUFFER,
                0
            );
            let _ = gl!(host, c"glGetError", () -> u32);
            self.default_surface = true;
            self.drawable = true;
        }
        Ok(self.drawable)
    }

    fn framebuffer_status(&self, host: &Host, target: u32) -> io::Result<u32> {
        if self.default_surface && target == FRAMEBUFFER {
            return Ok(FRAMEBUFFER_COMPLETE);
        }
        framebuffer_status(host, target)
    }

    fn call(
        &mut self,
        host: &Host,
        operation: Operation,
        parts: [u32; 4],
        stack: u32,
        memory: &mut Memory,
    ) -> io::Result<u32> {
        use Operation::*;
        let [a, b, c, d] = parts;
        match operation {
            BindFramebuffer | BindRenderbuffer | ConnectRenderbuffer if self.default_surface => (),
            BindFramebuffer => fbo!(
                host,
                c"glBindFramebufferEXT",
                c"glBindFramebufferOES",
                (u32, u32),
                a,
                b
            ),
            BindRenderbuffer => fbo!(
                host,
                c"glBindRenderbufferEXT",
                c"glBindRenderbufferOES",
                (u32, u32),
                a,
                b
            ),
            ConnectRenderbuffer => fbo!(
                host,
                c"glFramebufferRenderbufferEXT",
                c"glFramebufferRenderbufferOES",
                (u32, u32, u32, u32),
                a,
                b,
                c,
                d
            ),
            CheckFramebuffer => return self.framebuffer_status(host, a),
            RenderbufferParameter => {
                let value = if self.default_surface {
                    match b {
                        0x8d42 => WIDTH,
                        0x8d43 => HEIGHT,
                        0x8d44 => 0x8058,
                        _ => return Ok(self.reject()),
                    }
                } else {
                    let mut value = 0;
                    fbo!(
                        host,
                        c"glGetRenderbufferParameterivEXT",
                        c"glGetRenderbufferParameterivOES",
                        (u32, u32, *mut i32),
                        a,
                        b,
                        &mut value
                    );
                    value
                };
                if memory.write32(c, value as u32).is_err() {
                    return Ok(self.reject());
                }
            }
            GenFramebuffers | GenRenderbuffers | GenTextures => {
                if a > 1024 {
                    return Ok(self.reject());
                }
                let mut names = vec![0u32; a as usize];
                let out = names.as_mut_ptr();
                match operation {
                    GenFramebuffers => fbo!(
                        host,
                        c"glGenFramebuffersEXT",
                        c"glGenFramebuffersOES",
                        (i32, *mut u32),
                        a as i32,
                        out
                    ),
                    GenRenderbuffers => fbo!(
                        host,
                        c"glGenRenderbuffersEXT",
                        c"glGenRenderbuffersOES",
                        (i32, *mut u32),
                        a as i32,
                        out
                    ),
                    _ => gl!(host, c"glGenTextures", (i32, *mut u32), a as i32, out),
                }
                let data: Vec<_> = names.into_iter().flat_map(u32::to_le_bytes).collect();
                if !memory.write_raw(b, &data) {
                    return Ok(self.reject());
                }
            }
            Clear => gl!(host, c"glClear", (u32), a),
            ClearColor => gl!(
                host,
                c"glClearColor",
                (f32, f32, f32, f32),
                f32::from_bits(a),
                f32::from_bits(b),
                f32::from_bits(c),
                f32::from_bits(d)
            ),
            MatrixMode => gl!(host, c"glMatrixMode", (u32), a),
            Identity => gl!(host, c"glLoadIdentity", ()),
            Ortho => {
                let Some([e, f]) = words(memory, stack) else {
                    return Ok(self.reject());
                };
                let [a, b, c, d, e, f] = [a, b, c, d, e, f].map(f32::from_bits);
                if cfg!(target_os = "macos") {
                    gl!(
                        host,
                        c"glOrtho",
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
                        c"glOrthof",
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
            Viewport => gl!(
                host,
                c"glViewport",
                (i32, i32, i32, i32),
                a as i32,
                b as i32,
                c as i32,
                d as i32
            ),
            Blend => gl!(host, c"glBlendFunc", (u32, u32), a, b),
            Enable => gl!(host, c"glEnable", (u32), a),
            Disable => gl!(host, c"glDisable", (u32), a),
            BindTexture => gl!(host, c"glBindTexture", (u32, u32), a, b),
            TextureParameter => gl!(host, c"glTexParameteri", (u32, u32, i32), a, b, c as i32),
            UploadTexture => self.upload(host, parts, stack, memory)?,
            VertexPointer | ColorPointer | TexcoordPointer => {
                let index = match operation {
                    VertexPointer => 0,
                    ColorPointer => 1,
                    _ => 2,
                };
                let component_size = match b {
                    0x1406 => 4,
                    0x1400 | UNSIGNED_BYTE => 1,
                    0x1402 => 2,
                    _ => return Ok(self.reject()),
                };
                let count_ok = match operation {
                    VertexPointer => (2..=4).contains(&a),
                    ColorPointer => (3..=4).contains(&a),
                    _ => (1..=4).contains(&a),
                };
                if !count_ok || c > i32::MAX as u32 || c != 0 && c < a * component_size {
                    return Ok(self.reject());
                }
                self.arrays[index] = Some(Array {
                    count: a,
                    format: b,
                    components: a * component_size,
                    stride: if c == 0 { a * component_size } else { c },
                    address: d,
                });
            }
            EnableArray | DisableArray => {
                let index = match a {
                    0x8074 => 0,
                    0x8076 => 1,
                    0x8078 => 2,
                    _ => return Ok(self.reject()),
                };
                let enabled = matches!(operation, EnableArray);
                if enabled {
                    gl!(host, c"glEnableClientState", (u32), a);
                } else {
                    gl!(host, c"glDisableClientState", (u32), a);
                }
                self.enabled[index] = enabled;
            }
            DrawArrays => self.draw(host, a, b, c, memory)?,
            Error => {
                let stored = std::mem::take(&mut self.error);
                return Ok(if stored != 0 {
                    stored
                } else {
                    gl!(host, c"glGetError", () -> u32)
                });
            }
            _ => unreachable!(),
        }
        Ok(0)
    }

    fn upload(
        &mut self,
        host: &Host,
        [target, level, internal, width]: [u32; 4],
        stack: u32,
        memory: &Memory,
    ) -> io::Result<()> {
        let Some([height, border, format, kind, pointer]) = words(memory, stack) else {
            self.reject();
            return Ok(());
        };
        if target != 0x0de1
            || format != RGBA
            || kind != UNSIGNED_BYTE
            || width > 2048
            || height > 2048
        {
            self.reject();
            return Ok(());
        }
        let mut data = Vec::new();
        let bytes = if pointer == 0 {
            ptr::null()
        } else {
            data.resize((width * height * 4) as usize, 0);
            if !memory.read_raw(pointer, &mut data) {
                self.reject();
                return Ok(());
            }
            data.as_ptr().cast()
        };
        gl!(
            host,
            c"glTexImage2D",
            (u32, i32, i32, i32, i32, i32, u32, u32, *const c_void),
            target,
            level as i32,
            internal as i32,
            width as i32,
            height as i32,
            border as i32,
            format,
            kind,
            bytes
        );
        Ok(())
    }

    fn draw(
        &mut self,
        host: &Host,
        mode: u32,
        first: u32,
        count: u32,
        memory: &Memory,
    ) -> io::Result<()> {
        if count == 0 {
            return Ok(());
        }
        if count > 65_536 || !self.enabled[0] {
            self.reject();
            return Ok(());
        }
        let mut backing = Vec::new();
        for (index, array) in self.arrays.into_iter().enumerate() {
            if !self.enabled[index] {
                continue;
            }
            let Some(array) = array else {
                self.reject();
                return Ok(());
            };
            let address = first
                .checked_mul(array.stride)
                .and_then(|offset| array.address.checked_add(offset));
            let bytes = (count - 1)
                .checked_mul(array.stride)
                .and_then(|size| size.checked_add(array.components));
            let (Some(address), Some(bytes)) = (address, bytes) else {
                self.reject();
                return Ok(());
            };
            if bytes as usize > MAX_TRANSFER {
                self.reject();
                return Ok(());
            }
            let mut data = vec![0; bytes as usize];
            if !memory.read_raw(address, &mut data) {
                self.reject();
                return Ok(());
            }
            backing.push((index, array, data));
        }
        for (index, array, data) in &backing {
            let name = [c"glVertexPointer", c"glColorPointer", c"glTexCoordPointer"][*index];
            let pointer: unsafe extern "C" fn(i32, u32, i32, *const c_void) = symbol(host, name)?;
            unsafe {
                pointer(
                    array.count as i32,
                    array.format,
                    array.stride as i32,
                    data.as_ptr().cast(),
                )
            };
        }
        gl!(
            host,
            c"glDrawArrays",
            (u32, i32, i32),
            mode,
            0,
            count as i32
        );
        Ok(())
    }
}

fn words<const N: usize>(memory: &Memory, stack: u32) -> Option<[u32; N]> {
    let mut result = [0; N];
    for (index, word) in result.iter_mut().enumerate() {
        let mut bytes = [0; 4];
        if !memory.read_raw(stack.checked_add(index as u32 * 4)?, &mut bytes) {
            return None;
        }
        *word = u32::from_le_bytes(bytes);
    }
    Some(result)
}

fn framebuffer_status(host: &Host, target: u32) -> io::Result<u32> {
    Ok(
        fbo!(host, c"glCheckFramebufferStatusEXT", c"glCheckFramebufferStatusOES", (u32) -> u32, target),
    )
}

fn read_drawable(host: &Host) -> io::Result<DisplayFrame> {
    let mut buffer = vec![0u8; (WIDTH * HEIGHT * 4) as usize];
    gl!(
        host,
        c"glReadPixels",
        (i32, i32, i32, i32, u32, u32, *mut c_void),
        0,
        0,
        WIDTH,
        HEIGHT,
        RGBA,
        UNSIGNED_BYTE,
        buffer.as_mut_ptr().cast()
    );
    let width = WIDTH as u32 * 2;
    let height = HEIGHT as u32 * 2;
    let row_pixels = width as usize;
    let mut argb = Vec::with_capacity(row_pixels * height as usize);
    for row in buffer.chunks_exact(WIDTH as usize * 4).rev() {
        let start = argb.len();
        for &[red, green, blue, _] in row.as_chunks::<4>().0 {
            let pixel = u32::from_be_bytes([255, red, green, blue]);
            argb.extend_from_slice(&[pixel, pixel]);
        }
        argb.extend_from_within(start..start + row_pixels);
    }
    Ok(DisplayFrame::new(width, height, argb))
}
