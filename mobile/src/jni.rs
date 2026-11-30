use crate::{install_firmware, ipsw, GuestSession, InstallStage};
use jni::objects::{JClass, JObject, JString, JValue};
use jni::sys::{jfloat, jint, jintArray};
use jni::JNIEnv;
use portquarry_runtime::TouchPhase;
use std::cell::RefCell;
use std::ffi::{c_char, c_int, CString};
use std::fs::File;
use std::io;
use std::os::fd::{FromRawFd, OwnedFd};
use std::path::Path;
use std::ptr;
use std::time::{Duration, Instant};

thread_local! {
    static SESSION: RefCell<Option<GuestSession>> = const { RefCell::new(None) };
}

#[link(name = "log")]
extern "C" {
    fn __android_log_write(priority: c_int, tag: *const c_char, message: *const c_char) -> c_int;
}

pub(super) fn log_guest_error(message: &str) {
    if let Ok(message) = CString::new(message) {
        const ANDROID_LOG_ERROR: c_int = 6;
        unsafe { __android_log_write(ANDROID_LOG_ERROR, c"PortQuarry".as_ptr(), message.as_ptr()) };
    }
}

#[no_mangle]
extern "system" fn Java_dev_portquarry_android_NativeRuntime_nativeInstallIpsw(
    mut env: JNIEnv,
    _: JClass,
    descriptor: jint,
    key: JString,
    destination: JString,
    scratch: JString,
    progress: JObject,
) {
    let result = (|| {
        let key = string(&mut env, &key)?;
        let destination = string(&mut env, &destination)?;
        let scratch = string(&mut env, &scratch)?;
        let mut last_update = Instant::now();
        let mut last_stage = None;
        ipsw::install_file(
            duplicate(descriptor)?,
            &key,
            Path::new(&destination),
            Path::new(&scratch),
            false,
            |stage: InstallStage, done, total| {
                if last_stage == Some(stage as u32)
                    && last_update.elapsed() < Duration::from_millis(200)
                    && done != total
                {
                    return;
                }
                last_stage = Some(stage as u32);
                last_update = Instant::now();
                let _ = env.call_method(
                    &progress,
                    "update",
                    "(ID)V",
                    &[
                        JValue::Int(stage as jint),
                        JValue::Double(done as f64 / total.max(1) as f64),
                    ],
                );
            },
        )
    })();
    if let Err(error) = result {
        report(&mut env, error);
    }
}

#[no_mangle]
extern "system" fn Java_dev_portquarry_android_NativeRuntime_nativeImport(
    mut env: JNIEnv,
    _: JClass,
    descriptor: jint,
    destination: JString,
) {
    let result = (|| {
        let destination = string(&mut env, &destination)?;
        install_firmware(duplicate(descriptor)?, Path::new(&destination))
    })();
    if let Err(error) = result {
        report(&mut env, error);
    }
}

#[no_mangle]
extern "system" fn Java_dev_portquarry_android_NativeRuntime_nativeOpen(
    mut env: JNIEnv,
    _: JClass,
    root: JString,
    executable: JString,
    data: JString,
) {
    let result = (|| {
        let root = string(&mut env, &root)?;
        let executable = string(&mut env, &executable)?;
        let data = string(&mut env, &data)?;
        let guest = GuestSession::open(Path::new(&root), Path::new(&executable), Path::new(&data))?;
        SESSION.with(|session| session.replace(Some(guest)));
        Ok(())
    })();
    if let Err(error) = result {
        report(&mut env, error);
    }
}

#[no_mangle]
extern "system" fn Java_dev_portquarry_android_NativeRuntime_nativeOpenIpa(
    mut env: JNIEnv,
    _: JClass,
    root: JString,
    archive: JString,
    scratch: JString,
    data: JString,
) {
    let result = (|| {
        let root = string(&mut env, &root)?;
        let archive = string(&mut env, &archive)?;
        let scratch = string(&mut env, &scratch)?;
        let data = string(&mut env, &data)?;
        let guest = GuestSession::open_ipa(
            Path::new(&root),
            Path::new(&archive),
            Path::new(&scratch),
            Path::new(&data),
            false,
        )?;
        SESSION.with(|session| session.replace(Some(guest)));
        Ok(())
    })();
    if let Err(error) = result {
        report(&mut env, error);
    }
}

#[no_mangle]
extern "system" fn Java_dev_portquarry_android_NativeRuntime_nativeRender(
    mut env: JNIEnv,
    _: JClass,
    millis: jint,
) -> jintArray {
    let result = (|| {
        let timeout = Duration::from_millis(millis.clamp(1, 45_000) as u64);
        let frame = SESSION.with(|session| {
            let mut session = session.borrow_mut();
            let guest = session
                .as_mut()
                .ok_or_else(|| io::Error::other("no active guest session"))?;
            guest.render(timeout)
        })?;
        let Some(frame) = frame else {
            return Ok(ptr::null_mut());
        };
        let pixels: Vec<_> = frame.argb.into_iter().map(|pixel| pixel as jint).collect();
        let array = env
            .new_int_array(pixels.len() as jint)
            .map_err(io::Error::other)?;
        env.set_int_array_region(&array, 0, &pixels)
            .map_err(io::Error::other)?;
        Ok(array.into_raw())
    })();
    match result {
        Ok(array) => array,
        Err(error) => {
            report(&mut env, error);
            ptr::null_mut()
        }
    }
}

#[no_mangle]
extern "system" fn Java_dev_portquarry_android_NativeRuntime_nativeTouch(
    _: JNIEnv,
    _: JClass,
    phase: jint,
    x: jfloat,
    y: jfloat,
) {
    let phase = match phase {
        1 => TouchPhase::Down,
        2 => TouchPhase::Move,
        6 => TouchPhase::Up,
        8 => TouchPhase::Cancel,
        _ => return,
    };
    SESSION.with(|session| {
        if let Some(guest) = session.borrow_mut().as_mut() {
            guest.touch(phase, x, y);
        }
    });
}

#[no_mangle]
extern "system" fn Java_dev_portquarry_android_NativeRuntime_nativeReturnHome(
    mut env: JNIEnv,
    _: JClass,
) -> jni::sys::jboolean {
    let result = SESSION.with(|session| match session.borrow_mut().as_mut() {
        Some(guest) => guest.return_home(),
        None => Ok(false),
    });
    match result {
        Ok(returned) => returned.into(),
        Err(error) => {
            report(&mut env, error);
            0
        }
    }
}

#[no_mangle]
extern "system" fn Java_dev_portquarry_android_NativeRuntime_nativeClose(_: JNIEnv, _: JClass) {
    SESSION.with(|session| session.replace(None));
}

fn string(env: &mut JNIEnv, value: &JString) -> io::Result<String> {
    env.get_string(value)
        .map(Into::into)
        .map_err(io::Error::other)
}

fn duplicate(descriptor: jint) -> io::Result<File> {
    // Java retains its descriptor for the duration of the call; Rust owns only the duplicate.
    let copy = unsafe { libc::fcntl(descriptor, libc::F_DUPFD_CLOEXEC, 0) };
    if copy == -1 {
        return Err(io::Error::last_os_error());
    }
    Ok(File::from(unsafe { OwnedFd::from_raw_fd(copy) }))
}

fn report(env: &mut JNIEnv, error: io::Error) {
    let _ = env.throw_new("java/io/IOException", error.to_string());
}
