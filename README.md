# PortQuarry

PortQuarry 是一个 iOS 5 用户态模拟实验。在 Apple Silicon 上，通过 Unicorn 执行 iPhone 4 (GSM) 的 ARMv7 用户态程序，复用原版 iOS 5.0 (9A334) 的 `dyld` 和共享缓存。Python 实现启动栈、部分 Darwin BSD 调用、Mach port 和几条 MIG 消息。实验由挂载的固件读取程序和框架，来宾代码由 Unicorn 执行。

## 实测

| 目标 | 结果 |
| --- | --- |
| 自编译的 ABI 探针 | 在 ARM / Thumb-2 之间切换，执行 `getpid` 和 `write`，验证 Mach `host_info` 请求 200 和回复 300，正常退出 |
| 原版 `launchd` | `dyld` 映射原版共享缓存，随后跳到 `launchd` 入口 `0x00001e7c`。继续执行后遇到 BSD 调用 41（`dup`） |
| 原版 SpringBoard | 进入 SpringBoard 入口 `0x000040e0`。继续执行后遇到 BSD 调用 367（`workq_open`），未显示主屏幕 |

这把问题缩小到了启动后的系统服务。截图作者提到的 syscall 和 MIG 确实是主要接口，但回复格式填对只是第一步。例如 SpringBoard 的 `workq_open` 后面需要线程和工作队列语义。显示、触摸还涉及进程间的服务、共享缓冲区及 CoreAnimation、IOSurface、IOKit 等接口。此处验证的是单进程启动，所以两个原版程序是分开测试的。

## 在这台 Mac 上复跑

需要 Xcode 命令行工具和 `uv`。

```sh
make demo
make launchd springboard FIRMWARE_ROOT=/tmp/ios5-userland-lab.owdlAH/mount
make springboard FIRMWARE_ROOT=/tmp/ios5-userland-lab.owdlAH/mount ENTRY_FLAG=
```

中间的命令在观测到各自的入口时成功退出。最后一条会继续执行，当前版本会在 `workq_open` 停下并报告调用位置。临时挂载消失后，可以按下面的步骤重新准备固件。

## 准备固件

使用已挂载的 iPhone3,1 9A334 文件系统，或从 Apple 下载该机型的 9A334 零售恢复包。准备工具会验证该发行包的 SHA-1。解出根镜像时，交互输入公开资料中 `Root Filesystem` 一栏的 key。

```sh
lab_dir=$(mktemp -d /tmp/portquarry.XXXXXX)
curl -fL 'https://secure-appldnld.apple.com/iPhone4/041-8358.20111012.FFc34/iPhone3,1_5.0_9A334_Restore.ipsw' \
  -o "$lab_dir/firmware.ipsw"
uv run --script prepare_firmware.py "$lab_dir/firmware.ipsw" "$lab_dir/root.dmg"
mkdir "$lab_dir/mount"
hdiutil attach -readonly -nobrowse -noautofsck -mountpoint "$lab_dir/mount" "$lab_dir/root.dmg"
make launchd springboard FIRMWARE_ROOT="$lab_dir/mount"
```

本机实测的根镜像 `SystemVersion.plist` 显示 `5.0 (9A334)`。固件和 Apple 二进制位于工作目录之外。

<details>
<summary>本次样本的 SHA-256 与静态证据</summary>

| 文件 | SHA-256 |
| --- | --- |
| `/usr/lib/dyld` | `30aacc3174d78938c849fbfbb234fdc353f9e9dca904af1b9f47cbe04f0c77e6` |
| `/sbin/launchd` | `b6f87ff193950f6dfee680ac5920eaa3be5440a86c75e4cef92a4a278f447f79` |
| `/System/Library/CoreServices/SpringBoard.app/SpringBoard` | `a3eb8b3168afa7be5d8d9b4559110904198f7ba28edcb24d552b70fb6e82a16f` |
| `/System/Library/Caches/com.apple.dyld/dyld_shared_cache_armv7` | `b5e4608bea9fd446e929c9cf290ea91d83432c404970eac3d7dd720685d8ec75` |

REA 静态证据 `ev_056ea5746fdc214b207cb200a1ee947a213d5bdd8a9701ee98dfdb2c691d1fdb` 记录了原版 `dyld` 中设置线程本地存储的 ARM 平台调用，地址为 `0x2fe1af40`。

</details>

## 调研来源

- 用户提供的 Cyandev 截图展示了 SpringBoard 和设置页面，作者在回复里提到 syscall 和 MIG。搜索了作者公开仓库与相关关键词，暂未发现这个演示对应的源码。公开的 `SimRun` 面向 iOS Simulator 应用。 [Cyandev 的仓库](https://github.com/unixzii?tab=repositories) · [SimRun](https://github.com/unixzii/SimRun)
- `Telluride` 同时是 iOS 5.0 (9A334) 的固件代号。复现实验用的是 Apple CDN 上的 iPhone3,1 零售恢复包。 [9A334 元数据与根镜像 key](https://theapplewiki.com/wiki/Keys:Telluride_9A334_(iPhone3,1)) · [零售包校验值](https://theapplewiki.com/wiki/Firmware/iPhone/5.x)
- Apple 历史源码说明了 ARM 启动栈、BSD 调用编号和 Mach 服务消息格式。原版二进制的运行结果来自本地验证。 [dyld 启动汇编](https://github.com/apple-oss-distributions/dyld/blob/dyld-195.5/src/dyldStartup.s) · [BSD 调用表](https://github.com/apple-oss-distributions/xnu/blob/xnu-1699.24.8/bsd/kern/syscalls.master) · [Mach host 接口](https://github.com/apple-oss-distributions/xnu/blob/xnu-1699.24.8/osfmk/mach/mach_host.defs) · [Mach task 接口](https://github.com/apple-oss-distributions/xnu/blob/xnu-1699.24.8/osfmk/mach/task.defs)
- touchHLE 的公开目标是运行早期 iOS 应用。另一个项目 a32rt 同样提供 ARM32 Mach-O 执行和原版 `dyld` 启动路径，具备后续参考价值。 [touchHLE](https://github.com/touchHLE/touchHLE) · [a32rt](https://github.com/zw3rk/a32rt)
- 根镜像格式参考了公开实现的 FileVault v2 头和分块布局。 [libdmg-hfsplus](https://github.com/planetbeing/libdmg-hfsplus/blob/master/dmg/filevault.c)
