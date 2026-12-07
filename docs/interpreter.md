# ARMv7 Interpreter

`cpu/` is a Rust interpreter for ARMv7-A user-mode code. It executes ARM and Thumb-2 instructions, including VFP and NEON instructions. When the guest executes `svc`, the interpreter returns control to the Rust Darwin compatibility layer in `runtime/` for system call handling. The iOS and Android builds share this implementation.

## Tests

```sh
make cpu-test
make test
make rust-settings-touch-smoke FIRMWARE_ROOT=/path/to/10A403/mount
```

`make test` runs the Rust tests for the CPU, Darwin runtime, and mobile library, along with ARM ABI and workqueue probes. Firmware tests use the stock iOS 6.0 firmware for the GSM iPhone 4 (10A403).

## Native routines

`cpu/src/native.rs` implements several common QuartzCore compositing pixel loops. After checking the firmware version, the runtime registers these routines at their corresponding guest addresses. The interpreter calls the Rust implementation when it reaches one of those addresses. The original firmware drawing code still renders the guest windows and app UI. [Home Screen and frame delivery on both platforms](compatibility.md#portquarry-023-performance-retest)

## ARM64 JIT

```sh
make android-apk
PQ_ANDROID_JIT=0 make android-apk # Interpreter-only comparison build
```

Android arm64 builds compile frequently executed blocks of guest ARM and Thumb integer and memory instructions to AArch64 by default. The interpreter handles system calls, unsupported instructions, memory faults, and breakpoints. Each block retires at most 16 guest instructions. Generated code is writable during compilation and read-only while executing.

Physical iPhone and iPad builds include the same backend. For optional JIT, install PortQuarry as a standalone app with development signing that grants `get-task-allow`, and enable Developer Mode. [iOS installation guide](ios-sideload.md)

- On devices that support debugger-only JIT, launch under Xcode or LLDB or use StikDebug without a script. PortQuarry also recognizes a debugger that has already detached.
- On iOS 26 or later, pair StikDebug and connect LocalDevVPN. Open PortQuarry from the iOS Home Screen, go to the gear menu, and select **Enable JIT with StikDebug**. Confirm **Enable and Run Script** for StikDebug’s bundled `universal.js` when prompted, then switch back to the same PortQuarry session. Repeat the request after quitting PortQuarry. [StikDebug setup](https://github.com/StikDebug/StikDebug#how-to-enable-jit) · [Pairing by iOS version](https://github.com/StikDebug/StikDebug/blob/main/PAIRING.md)

On the tested iPhone 11 with iOS 26.0.1 and StikDebug 3.2.2, the script ran after enabling **Settings → Behavior → Always Run Scripts** in StikDebug. A debugger-only session on that phone left the interpreter active. [iPhone 11 and Pixel 6 measurements](compatibility.md#dungeon-hunter-3-jit-comparison)

A regular launch uses the interpreter. The FPS display shows `JIT` once the visible guest has executed a compiled block. Set `PQ_IOS_JIT=0` to force the interpreter for a comparison. **Share JIT Log…** in the JIT settings exports `Documents/Diagnostics/jit.log`, which records the StikDebug handoff, debugger state, executable memory checks, and the first compiled block that actually executed. The log keeps recent launches so you can share it after reopening the app. `PQ_CAPTURE=1` starts a fresh log for automated checks.

To run the CPU suite with the JIT on Apple Silicon, use `cargo test --locked --release --manifest-path cpu/Cargo.toml --features android-jit`.

See the [archived interpreter documentation](https://github.com/atomsprout/portquarry/tree/5ea6006/docs/interpreter.md) for early benchmarks and comparison tools.
