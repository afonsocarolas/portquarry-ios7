use crate::GuestSession;
use portquarry_runtime::TouchPhase;
use std::cell::RefCell;
use std::ffi::{c_char, c_void, CStr, OsStr};
use std::io;
use std::os::unix::ffi::OsStrExt;
use std::path::Path;
use std::ptr;
use std::time::Duration;

type FrameHandler = extern "C" fn(*mut c_void, *const u32, u32, u32);

thread_local! {
    static SESSION: RefCell<Option<GuestSession>> = const { RefCell::new(None) };
}

#[no_mangle]
unsafe extern "C" fn pq_guest_open(
    root: *const c_char,
    executable: *const c_char,
    error: *mut c_char,
    capacity: usize,
) -> bool {
    let result = if root.is_null() || executable.is_null() {
        Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "firmware and executable paths are required",
        ))
    } else {
        let root = Path::new(OsStr::from_bytes(CStr::from_ptr(root).to_bytes()));
        let program = Path::new(OsStr::from_bytes(CStr::from_ptr(executable).to_bytes()));
        GuestSession::open(root, program)
    };
    match result {
        Ok(guest) => {
            SESSION.with(|session| session.replace(Some(guest)));
            true
        }
        Err(reason) => {
            write_error(error, capacity, reason);
            false
        }
    }
}

#[no_mangle]
unsafe extern "C" fn pq_guest_render(
    timeout_ms: u32,
    frame: Option<FrameHandler>,
    context: *mut c_void,
    error: *mut c_char,
    capacity: usize,
) -> i32 {
    let Some(frame) = frame else {
        write_error(
            error,
            capacity,
            io::Error::new(io::ErrorKind::InvalidInput, "frame callback required"),
        );
        return -1;
    };
    let result = SESSION.with(|session| {
        let mut session = session.borrow_mut();
        let guest = session
            .as_mut()
            .ok_or_else(|| io::Error::other("no active guest session"))?;
        guest.render(Duration::from_millis(u64::from(
            timeout_ms.clamp(1, 45_000),
        )))
    });
    match result {
        Ok(Some(pixels)) => {
            frame(context, pixels.argb.as_ptr(), pixels.width, pixels.height);
            1
        }
        Ok(None) => 0,
        Err(reason) => {
            write_error(error, capacity, reason);
            -1
        }
    }
}

#[no_mangle]
extern "C" fn pq_guest_touch(phase: u32, x: f32, y: f32) -> bool {
    let phase = match phase {
        1 => TouchPhase::Down,
        2 => TouchPhase::Move,
        6 => TouchPhase::Up,
        8 => TouchPhase::Cancel,
        _ => return false,
    };
    SESSION.with(|session| {
        session
            .borrow_mut()
            .as_mut()
            .is_some_and(|guest| guest.touch(phase, x, y))
    })
}

#[no_mangle]
extern "C" fn pq_guest_close() {
    SESSION.with(|session| session.replace(None));
}

unsafe fn write_error(output: *mut c_char, capacity: usize, reason: io::Error) {
    if capacity == 0 || output.is_null() {
        return;
    }
    let reason = reason.to_string();
    let mut length = reason.len().min(capacity - 1);
    while !reason.is_char_boundary(length) {
        length -= 1;
    }
    ptr::copy_nonoverlapping(reason.as_ptr(), output.cast(), length);
    output.add(length).write(0);
}
