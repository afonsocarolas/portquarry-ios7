# ARMv7 解释器

`cpu/` 是 Rust 编写的 ARMv7-A 用户态解释器。它解释执行 ARM 和 Thumb-2 指令，覆盖 VFP 和 NEON 指令。来宾执行 `svc` 时，解释器将控制权交给 `runtime/`，由 Rust 的 Darwin 兼容层处理系统调用。iOS 和 Android 共用这套实现。

## 测试

```sh
make cpu-test
make test
make rust-settings-touch-smoke FIRMWARE_ROOT=/path/to/10A403/mount
```

`make test` 运行 CPU、Darwin 运行时和移动库的 Rust 测试，并执行 ARM ABI 和工作队列测试程序。固件测试使用原版 iPhone 4 GSM iOS 6.0（10A403）。

## 原生例程

QuartzCore 合成时常用的部分像素循环由 `cpu/src/native.rs` 直接计算。运行时核对固件后，在对应的来宾地址登记这些例程，解释器执行到该地址时调用 Rust 实现。来宾的窗口和应用界面继续由固件中的绘图代码绘制。 [两端的主屏与帧传输](compatibility.md#portquarry-023-性能复测)

早期基准和解释器对照工具见 [移除前的说明](https://github.com/atomsprout/portquarry/tree/5ea6006/docs/interpreter.md)。
