# ARMv7 解释器

`cpu/` 是一个用 Rust 写的 ARMv7-A 用户态解释器，没有第三方依赖，不生成机器码。它让 PortQuarry 能在禁止 JIT 的 iOS 上运行，也可以在 Mac 上代替 Unicorn。Python 内核层通过 `cpu/python/unicorn` 使用它，这个包实现了 PortQuarry 用到的那部分 Unicorn Python 接口，放在模块搜索路径前面即可生效。

```sh
make cpu                # 构建 cpu/target/release/libpqcpu.dylib
make cpu-test           # Rust 单元测试
make test-interpreter   # 在解释器上重跑 make test
PYTHONPATH="$PWD/cpu/python" make settings-first-frame FIRMWARE_ROOT=/path/to/10A403/mount
```

## 范围

解释器只模拟用户态：没有 MMU、特权级和中断控制器。`svc` 返回调用方，由 Python 内核层处理。

| 部分 | 内容 |
| --- | --- |
| 整数指令 | ARM 与 Thumb-2 的数据处理、乘法、位域、饱和与并行加减、加载存储、多寄存器传送、原子访问、分支与 IT 块 |
| VFPv3 | 单双精度算术、比较、整数与定点转换、寄存器传送、`vldr`／`vstr`／`vldm`／`vstm` |
| Advanced SIMD | 同长度三寄存器运算、立即数移位与窄化、长乘与标量乘、`vext`、`vtbl`、`vtrn`／`vuzp`／`vzip`、结构化加载存储 |
| 内存 | 每个 4 KiB 来宾页一项的宿主指针表，支持宿主内存直接映射；不需要预留 4 GiB 地址空间 |
| 解码缓存 | 按地址直接映射；写入含代码的页或修改其保护位会使缓存失效 |

未实现的指令会停止执行并报告编码，不会静默跳过。`vrecpe`、`vrsqrte`、半精度转换、VFPv4 融合乘加和整数除法目前不在范围内，原版 iOS 6「设置」、Safari、SpringBoard 和 Flappy Bird 的实测路径没有用到它们。浮点累积异常标志未建模；FPSCR 的舍入模式只影响 `vcvtr`。

## 与 Unicorn 逐块对拍

`cpu/tools/shadow` 把解释器挂在 Unicorn 的代码块钩子上。Unicorn 每进入一个代码块，解释器就从 Unicorn 的寄存器和内存出发重放同一个块，把自己的写入暂存起来；下一个块开始时，再把寄存器和写入的字节与 Unicorn 的实际结果比较。以系统调用结束的块和被调度器截断的块不参与比较。

```sh
PQ_SHADOW_OUT=/tmp/shadow PYTHONPATH="$PWD/cpu/tools/shadow" \
  uv run --with unicorn==2.1.4 python system_app.py --root /path/to/10A403/mount \
  --frame /tmp/settings.png --stop-on-frame --timeout 900
uv run --script cpu/tools/shadow/summarize.py /tmp/shadow
```

2026-11-28 在 iPhone3,1 iOS 6.0 (10A403) 上的结果：

| 场景 | 校验的代码块 | 不一致 | 未实现 |
| --- | --- | --- | --- |
| 原版「设置」启动到首帧 | 91,828,201 | 0 | 0 |
| Flappy Bird 1.2 启动阶段，直到来宾中止（开启来宾联网） | 39,692,976 | 0 | 0 |

对拍只覆盖执行过的路径。新场景出现不一致时，`summarize.py` 会打印该块的反汇编、进入时的寄存器和有差异的寄存器。

## 实测

同一台 Apple Silicon Mac、同一份 10A403 固件，「设置」从启动到首帧共执行约 7.8 亿条来宾指令：

| 引擎 | 总耗时 | 说明 |
| --- | --- | --- |
| Unicorn 2.1.4 | 约 24 秒 | 其中约 22 秒在 Unicorn 内 |
| 解释器 | 约 7 秒 | 解释器内约 6.2 秒，约 125 MIPS；解码缓存未命中 250 万次 |

进一步优化之后的数字（同一台 Mac，「设置」启动）：

| 改动 | 结果 |
| --- | --- |
| 常见指令走专用路径（寄存器传送、加减立即数、比较、字的读写、分支） | 约 137 → 169 MIPS |
| 三个合成器像素循环改为原生执行，见下 | 整屏一帧约 2.15 亿 → 1.3 亿条来宾指令 |
| 又两个采样循环改为原生执行（主屏翻页时占 80%） | 主屏来回翻两页约 7.3 亿 → 3.0 亿条来宾指令，同时多画出一倍多的帧 |
| 图案色的贴片放大，见 [iOS 应用](ios-app.md#画面为什么变快了) | 整屏一帧约 1.3 亿 → 0.13 亿条 |

## 原生例程

原版 QuartzCore 用软件合成每一帧，时间集中在几个很短的像素循环里。解释器为其中五个准备了逐位等价的原生实现（`cpu/src/native.rs`）：最近邻采样和双线性采样各两个（一个保留纹理的透明度，一个把它当作不透明），以及预乘 source-over 混合。`guest_fast_paths.py` 在核对过共享缓存是原版 10A403 之后，把这些例程在 QuartzCore 里的入口地址登记给解释器；执行到入口时解释器直接算完整段像素，再按原例程的方式返回。

每个原生例程都是对来宾代码的转写。`tests/check_native_spans.py` 把原版代码和原生实现放在同样的随机输入上各跑一遍，比较输出的每一个字节（各 400 组，含越界坐标、负步长和原地混合）。`PQ_NO_FAST_PATHS=1` 可以关掉它们。Unicorn 没有这个接口，在它上面来宾代码照常执行。

`PQ_CPU_STATS=1` 会在进程退出时打印解释器执行的指令数和 MIPS。

在解释器上通过的现有测试：`make test` 的 31 项、Flappy Bird 整局、Safari 本地 HTTP 与 JavaScript、设置的勿扰模式与 Wi-Fi 开关、SpringBoard 解锁与主屏。原有引擎的结果保持不变。
