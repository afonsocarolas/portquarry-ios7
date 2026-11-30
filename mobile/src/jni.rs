use crate::{install_firmware, GuestSession};
use jni::objects::{JClass, JString};
use jni::sys::{jfloat, jint, jintArray};
use jni::JNIEnv;
use portquarry_runtime::TouchPhase;
use std::cell::RefCell;
use std::fs::File;
use std::io;
use std::os::fd::{FromRawFd, OwnedFd};
use std::path::Path;
use std::ptr;
use std::time::Duration;

thread_local! {
    static SESSION: RefCell<Option<GuestSession>> = const { RefCell::new(None) };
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
        // Java retains its descriptor for the duration of the call; Rust owns only the duplicate.
        let copy = unsafe { libc::fcntl(descriptor, libc::F_DUPFD_CLOEXEC, 0) };
        if copy == -1 {
            return Err(io::Error::last_os_error());
        }
        let file = File::from(unsafe { OwnedFd::from_raw_fd(copy) });
        install_firmware(file, Path::new(&destination))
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
) {
    let result = (|| {
        let root = string(&mut env, &root)?;
        let executable = string(&mut env, &executable)?;
        let guest = GuestSession::open(Path::new(&root), Path::new(&executable))?;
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
) {
    let result = (|| {
        let root = string(&mut env, &root)?;
        let archive = string(&mut env, &archive)?;
        let scratch = string(&mut env, &scratch)?;
        let guest = GuestSession::open_ipa(
            Path::new(&root),
            Path::new(&archive),
            Path::new(&scratch),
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
extern "system" fn Java_dev_portquarry_android_NativeRuntime_nativeClose(_: JNIEnv, _: JClass) {
    SESSION.with(|session| session.replace(None));
}

fn string(env: &mut JNIEnv, value: &JString) -> io::Result<String> {
    env.get_string(value)
        .map(Into::into)
        .map_err(io::Error::other)
}

fn report(env: &mut JNIEnv, error: io::Error) {
    let _ = env.throw_new("java/io/IOException", error.to_string());
}
