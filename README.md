# PortQuarry

PortQuarry 是一个早期 iOS 用户态模拟实验。在 Apple Silicon 上，通过 Unicorn 执行 iPhone 4（GSM）的 ARM 用户态程序，复用原版固件的 `dyld` 和共享缓存。Python 实现启动栈、部分 Darwin BSD 调用、Mach 端口和系统服务消息。iOS 5.0（9A334）提供可操作的锁屏和主屏，iOS 6.0（10A403）正在接入。

除 Unicorn 外，仓库自带一个 Rust 写的 ARMv7 解释器，不依赖 JIT。它让同一套内核层运行在 iOS 应用里：原版 iOS 6「设置」和 Flappy Bird 已在实体 iPhone 14 和 iOS 模拟器中运行。应用和 Mac 包都自带一个本项目原创、从源码构建的 iOS 6 小游戏 [BuzzBee](games/buzzbee/README.md)。详见 [ARMv7 解释器](docs/interpreter.md) 和 [iOS 应用](docs/ios-app.md)。

## 实测

| 目标 | 结果 |
| --- | --- |
| 自编译的 ARMv7 探针 | 验证 ARM / Thumb-2、事件队列、pthread 同步、Mach 消息和端口集合，以及 ARM 工作线程复用 |
| 原版 `launchd` | `dyld` 映射原版共享缓存，随后跳到 `launchd` 入口 `0x00001e7c` |
| 原版 SpringBoard | 从固件识别 34 个系统应用。CoreAnimation 渲染 640 × 960 的开机画面、滑动锁屏和解锁后的主屏。实测可用鼠标拖动原版锁屏滑块，再点主屏上的「设置」 |
| 原版「设置」 | 接收 SpringBoard 发出的应用启动请求，读取来宾设备能力数据，以 UIKit 的独立运行模式启动固件内的 `Preferences`。实测点开「通用 → 关于本机」，显示 `5.0 (9A334)` |
| 原版 CoreGraphics | 自编译的动态 ARMv7 程序调用固件共享缓存中的 CoreGraphics，输出一帧 320 × 192 的 RGB 图像、通过像素校验并正常退出 |
| Apple SimpleURLConnections 1.2（2012） | 从 Apple 原始源码重建 ARMv7 应用。在原版 UIKit 中点按 Get，由 iOS 5 的 NSURLConnection 和 CFNetwork 通过 HTTP 及 HTTPS 下载并显示测试图像。HTTPS 会拒绝未知 CA 以及主机名不匹配的证书 |
| iNetHack 1.3（2009） | 从作者公开的原始源码重建 ARMv7 应用。触屏选角色、进入地牢并移动一步，回合从 T:1 变成 T:2 |
| Touch & Go LITE 1.2（2009） | 从作者授权存档导入原版 ARMv6 IPA，执行到 UIKit 加载资源、创建显示表面。固件的 IOAcceleratorES 无可用设备，游戏区域显示白屏 |

![原版 iOS 5 CoreGraphics 来宾帧](docs/coregraphics.png)

SpringBoard、launchd 和各应用分别运行在独立的来宾进程环境里。每个环境协作调度多个来宾 pthread。窗口接入了「设置」及导入应用的启动和退出。主屏图标从固件和导入的应用资源读入临时图标缓存，由原版 SpringBoard 显示。上图是离屏绘图探针的实际输出。本地系统截图在 `build/ios5-lock-screen.png`、`build/ios5-home-screen.png` 和 `build/ios5-about-from-home.png`。

来宾通过进程内 Unix 域套接字查询固件标识。对 iOS 数据卷的写入保存在临时目录中，进程退出后清理。固件保持只读。

## iOS 6 自带应用测过哪些

2026-11-28，固件 iPhone3,1 iOS 6.0 (10A403)。每个应用都实际打开并操作过，下面只写看到的结果；「Mac」指在 Mac 上用解释器运行，「真机」指 iPhone 14（iOS 17.3.1）上用脚本注入触摸。逐项说明和输入、硬件方面的限制见 [兼容性清单](docs/compatibility.md)。

| 应用 | 测了什么 | 结果 |
| --- | --- | --- |
| 设置 | 滚动、进子页面、开关勿扰模式和 Wi-Fi、在「名称」里打字 | 可用（真机） |
| 计算器 | 7 + 8 = | 显示 15（Mac、真机） |
| 备忘录 | 新建备忘录，用键盘输入 | 文字进入备忘录（Mac、真机） |
| 通讯录 | 新建联系人，输入名字，完成 | 联系人保存并显示（Mac、真机） |
| 邮件 | 打开，选一种账户类型 | 显示欢迎页和账户表单；没有试过真实账户（Mac、真机） |
| 信息 | 新建信息，在收件人栏打字 | 键盘和输入可用；发不出去，没有电话和 iMessage 服务（Mac） |
| 电话 | 拨号盘按数字 | 号码显示；不能拨打（Mac） |
| Safari | 打开网页、在地址栏打字并前往 | HTTP 页面和 JavaScript 可用；域名解析不到时提示未联网（Mac）。iPhone 14 上打开真实网站并画出正文 |
| 照片 | 相簿页、新建相簿并命名 | 相簿写入数据库；没有照片可看（Mac，启动在真机） |
| 时钟 | 世界时钟、秒表、计时器的铃声列表 | 界面可用；闹钟到点响铃没有试（Mac） |
| 天气 | 城市列表、背面的设置页 | 界面可用；取不到天气数据（Mac） |
| 股市 | 列表和图表区 | 界面可用；取不到行情（Mac） |
| 指南针 | 打开 | 画出罗盘，没有方向数据（Mac） |
| 语音备忘录 | 点录音 | 弹出「没有可用的麦克风」（Mac） |
| 音乐、视频 | 打开 | 「无内容」页（Mac） |
| Passbook、Game Center | 打开 | 介绍页和登录页（Mac） |
| 地图 | 打开 | 界面可用，没有地图：Apple 已不再提供这一版的地图数据（Mac） |
| iTunes、App Store | 打开 | 空白页：对应的商店服务已不可用（Mac） |
| 日历、提醒事项 | 打开，尝试添加 | 能显示，添加不了：它们依赖的日历守护进程没有运行 |
| 相机 | 打开、看取景器、按快门 | 光圈打开，取景器显示宿主送来的画面，按快门后一张 JPEG 存进相机胶卷并登记到图库（Mac，用彩条当画面）。iPhone 14 上允许相机权限后，取景器里是后置摄像头的实时画面，按快门存下的就是这一帧。录像、闪光灯、前后摄像头切换、变焦都没有接 |
| Nike + iPod | 打开 | 不能启动：安装固件时没有保留它依赖的框架；真实设备上它默认也是隐藏的 |

这一轮为了让它们能用而做的改动：

| 问题 | 改动 |
| --- | --- |
| 计算器每按一个键卡 8 秒，键盘每打一个字也是 | 按键音走系统声音服务，原版客户端要等一个不存在的音频守护进程；这些调用现在立即返回（`guest_system_sounds.py`） |
| 备忘录键盘出现但打不进字 | 同上：卡住的是按键音，不是编辑区 |
| 通讯录提示「此应用无权访问通讯录」 | 固件自带的通讯录类应用获得通讯录授权（`guest_photo_privacy.py`） |
| 邮件启动即崩溃 | 允许应用登记以自己的包标识命名的服务；邮件固定带上虚拟网络和网络配置存储（`system_app.py`） |
| 解锁后 SpringBoard 在后台自动启动邮件，把它当成了前台应用 | 后台挂起式的启动请求一律回报失败（`guest_workspace.py`） |
| 相机启动后退出，没有取景画面，也拍不了照 | 相机和「照片」一样与原版图库守护进程一起运行；宿主提供画面，来宾在自己的主线程上被告知预览已开始并把画面放进取景层；快门改为把当前画面交给原版图库保存（`guest_camera.py`）。为此内核层补了：对已有内存创建内存对象、把大消息和内存对象转交给图库守护进程、`link()`、扩展属性、`open()` 的加锁标志、带地址提示的 `mmap`、映射到文件末页的共享映射 |

## 反馈

iOS 应用右上角的齿轮（设置页）里有 `Report a Problem…`：它在浏览器里打开一个新的 issue，并填好应用版本、系统版本、设备型号和固件状态。也可以直接到下面这些地方：

- [GitHub issues](https://github.com/atomsprout/portquarry/issues)：不能用、崩溃、卡住这类问题
- [Discord](https://discord.gg/eGzEaP6TzR) 和 [Telegram](https://t.me/atomsprout)：提问、随手反馈、新版本消息

有新版本时，设置页的 About 里会多出一行提示，点它打开发布页。详见 [侧载说明](docs/ios-sideload.md#更新提示)。

## macOS 本地测试包

在 Apple Silicon Mac 上运行 `make macos-package`，构建可拖入「应用程序」的 DMG。包内带有运行所需的 Python 和项目自己的 ARMv7 解释器。使用时自行提供原版固件。构建方式、启动入口和验证步骤见 [macOS 安装包说明](docs/macos-install.md)。

## iOS 应用与解释器

```sh
make cpu-test test-interpreter     # 解释器单元测试，并在解释器上重跑 make test
make ios-simulator IOS_SIMULATOR=<UDID> \
  IOS_ENVIRONMENT='PQ_FIRMWARE_ROOT=/path/to/10A403/mount PQ_AUTORUN=settings'
make release                       # 一次构建出 macOS DMG 和未签名的 iOS IPA
```

解释器在原版「设置」启动全程与 Unicorn 逐块对拍，约 9183 万个代码块没有不一致；同一场景下总耗时约 7 秒，Unicorn 约 24 秒。iOS 应用已在一台实体 iPhone 14 和模拟器上验收。构建方式、固件导入和已知边界见 [iOS 应用](docs/ios-app.md)，安装步骤见 [在 iPhone 上安装](docs/ios-sideload.md)。

## 在这台 Mac 上复跑

需要 Xcode 命令行工具和 `uv`。打开模拟器窗口还需要带 Tk 的 Python。

```sh
make test
make firmware-smoke FIRMWARE_ROOT=/tmp/ios5-userland-lab.owdlAH/mount
make springboard-first-frame FIRMWARE_ROOT=/tmp/ios5-userland-lab.owdlAH/mount
make springboard-boot FIRMWARE_ROOT=/tmp/ios5-userland-lab.owdlAH/mount
make springboard-lock-screen FIRMWARE_ROOT=/tmp/ios5-userland-lab.owdlAH/mount
make settings-first-frame FIRMWARE_ROOT=/tmp/ios5-userland-lab.owdlAH/mount
make simulator FIRMWARE_ROOT=/tmp/ios5-userland-lab.owdlAH/mount FRAME=build/simulator.png
make settings-simulator FIRMWARE_ROOT=/tmp/ios5-userland-lab.owdlAH/mount
make springboard FIRMWARE_ROOT=/tmp/ios5-userland-lab.owdlAH/mount GUEST_TIMEOUT=90 \
  ENTRY_FLAG='--frame build/springboard-live.png'
```

`firmware-smoke` 验证原版程序的入口、CoreAnimation 渲染线程收到消息 `40001`、绘图探针、开机画面、SpringBoard 的开机通知、锁屏、独立运行的设置首页、原版 libSystem 的 DNS 解析和原版 Security.framework 的证书验证。`springboard-first-frame`、`springboard-lock-screen` 和 `settings-first-frame` 保存对应流程的第一帧非黑画面并退出。最后一条命令让 SpringBoard 继续运行并更新截图。临时挂载消失后，可以按下面的步骤重新准备固件。

`make simulator` 在 Mac 窗口显示来宾画面，默认使用已完成首次设置的空白虚拟设备配置。该配置保持虚拟屏幕可见，并关闭自动启动电话和邮件的后台行为。设置只写入临时来宾数据卷。锁屏出现后点窗口下方的 Home，再把滑块拖到底。主屏显示后点按「设置」，等待新来宾进程提交画面。`make settings-simulator` 可在窗口中直接打开原版「设置」。

可以通过 `SIMULATOR_FLAGS='--configured --battery-level 37 --battery-state charging --battery-percentage'` 配置虚拟电池。电量范围为 0–100，供电状态支持 `unplugged`、`charging` 和 `plugged`。默认电量为 100%，状态为 `unplugged`。加入 `--battery-percentage` 可在原版状态栏显示数字百分比。配置在来宾启动时读取。

测试和打包都在本机运行，仓库没有配置持续集成。发布前依次执行 `make test`、`make cpu-test test-interpreter`，装有固件时再执行 `make firmware-ios6-smoke`。

## 导入早期 iOS 应用

可以导入最低系统版本不高于当前来宾的未加密 ARMv6／ARMv7 设备应用，支持本地 `.ipa` 或 `.app`。每次启动使用临时应用容器。`make simulator APP=…` 将应用加入 SpringBoard，`make app-simulator APP=…` 直接打开该应用。在 `window.py` 重复指定 `--app PATH` 可以加入多个应用。

```sh
make app-first-frame FIRMWARE_ROOT=/path/to/9A334 APP=/path/to/Example.ipa
make app-simulator FIRMWARE_ROOT=/path/to/9A334 APP=/path/to/Example.app
make simulator FIRMWARE_ROOT=/path/to/9A334 APP=/path/to/Example.app NETWORK=1
```

可从 Apple 官方归档重建 SimpleURLConnections，使用原版 Objective-C 源码和图片资源。构建脚本用当前 Xcode 生成 ARMv7 可执行文件，并将编译后的界面资源转换成 UIKit 5 可读的格式。 [Apple 原始示例](https://developer.apple.com/library/archive/samplecode/SimpleURLConnections/Introduction/Intro.html)

```sh
mkdir -p build
tools/build-urlconnect.sh build/URLConnect.app
python3 -m http.server --bind 127.0.0.1 --directory build/URLConnect.app 9000
# 在另一个终端打开应用，点按 Get。
uv run --script window.py --root /path/to/9A334 --frame build/urlconnect.png \
  --run-app build/URLConnect.app --network \
  --guest-arg=-GetURLText --guest-arg=http://localhost:9000/TestImage1.png
```

Touch & Go LITE 原版 IPA 可从 touchHLE 的应用归档下载。 [作者授权存档](https://touchhle.org/app-archive/)

如本机已有 iPhoneOS 5.0 SDK，也可重新编译原版 iNetHack 1.3。脚本从作者仓库读取 2009 年 12 月的固定提交。 [iNetHack 1.3 上游](https://github.com/dirkz/iNetHack/tree/b4b99f22c7cd65315b3d88df8748996e21382f48)

```sh
mkdir -p build
tools/build-inethack.py /path/to/iPhoneOS5.0.sdk build/iNetHack.app
make app-simulator FIRMWARE_ROOT=/path/to/9A334 APP=build/iNetHack.app
```

## 来宾联网

为 `emulate.py`、`system_app.py` 或 `window.py` 加上 `--network`，来宾应用即可通过宿主发起 IPv4／IPv6 的 TCP 和 UDP 连接。使用 Make 启动应用时可传 `NETWORK=1`。地址解析走来宾的原版 libSystem 和模拟的 mDNSResponder，支持 A、AAAA 及 PTR。来宾绑定的监听地址限于宿主回环接口。

iOS 6 用 `NETWORK=1` 启动时，原版「设置」中的 Wi-Fi 开关控制虚拟网络，列表显示 `PortQuarry Host` 宿主路由。使用 `--data-dir` 时，开关状态在重启后保留，同一设备数据目录中的 Safari 等应用也遵守该状态。关闭时断开已建立的来宾 TCP、UDP 和 DNS 套接字。实际流量由 Mac 的现有连接转发。列表中的虚拟网络点选关联尚未完成；物理 Wi-Fi 扫描和入网、蜂窝网络及 Bonjour 服务发现也未实现。

HTTPS 握手由原版 iOS 5／6 Secure Transport 处理。来宾通过模拟的 securityd 使用相应固件内置的根证书校验证书链与主机名。`--trust-anchor CA.pem` 可以为当前来宾额外指定测试 CA。站点需要支持原版客户端提供的 TLS 版本和加密套件。已用原版 iOS 6 的 NSURLConnection 从公网下载并显示 HTTPS 图片。详见 [iOS 6 联网与游戏实测](docs/ios6-network-games.md)。

```sh
make network-test
make firmware-dns-test FIRMWARE_ROOT=/tmp/ios5-userland-lab.owdlAH/mount
make firmware-trust-test FIRMWARE_ROOT=/tmp/ios5-userland-lab.owdlAH/mount
```

网络探针通过回环网络向宿主发 HTTP 请求并收发 UDP 数据报。DNS 探针使用原版 iOS 5 的 `getaddrinfo` 解析 `example.com`，可用 `DNS_HOST` 指定其他 IPv4 域名。证书探针调用原版 `SecTrustEvaluate`，验证匹配的测试 CA 与主机名，并检查不可信 CA 和错误主机名被拒绝。

## 准备固件

使用已挂载的 iPhone3,1 9A334 文件系统，或从 Apple 下载该机型的 9A334 零售恢复包。准备工具会验证该发行包的 SHA-1。解出根镜像时，交互输入公开资料中 `Root Filesystem` 一栏的 key。

```sh
lab_dir=$(mktemp -d /tmp/portquarry.XXXXXX)
curl -fL 'https://secure-appldnld.apple.com/iPhone4/041-8358.20111012.FFc34/iPhone3,1_5.0_9A334_Restore.ipsw' \
  -o "$lab_dir/firmware.ipsw"
uv run --script prepare_firmware.py "$lab_dir/firmware.ipsw" "$lab_dir/root.dmg"
mkdir "$lab_dir/mount"
hdiutil attach -readonly -nobrowse -noautofsck -mountpoint "$lab_dir/mount" "$lab_dir/root.dmg"
make firmware-smoke FIRMWARE_ROOT="$lab_dir/mount"
```

本机实测的根镜像 `SystemVersion.plist` 显示 `5.0 (9A334)`。固件和 Apple 二进制位于工作目录之外。

## iOS 6.0 实验

PortQuarry 可直接运行 iPhone 4 GSM 原版 iOS 6.0（10A403）的「设置」、Safari 和「照片」，输出 640 × 960 Retina 画面。`launchd`、`backboardd` 和 SpringBoard 均进入原始程序入口。原版 `lsd` 生成应用目录后，SpringBoard 发出 `com.apple.springboard.bootedcleanly` 并显示锁屏。已实测拖动原版滑块解锁，从主屏打开「设置」并进入 Wi-Fi 页面，按 Home 返回，再次打开后继续操作同一页面。独立启动「照片」时，原版 `checkpointd` 生成设备缓存，原版 `assetsd` 在隔离来宾数据卷中建立图库；已实测打开新建相簿对话框、用原版键盘输入标题，并在图库数据库中保存相簿。

独立启动应用时可用 `--data-dir /path/to/device-data` 保留来宾的照片图库、设置和应用存档。原版「照片」重启后可显示并打开先前保存的空相簿。macOS 启动器把独立模式及主屏启动的应用数据存到 `~/Library/Application Support/PortQuarry/Devices/`。同一设备目录一次只由一个应用写入；从主屏切换应用时，前一个应用会先保存并退出。SpringBoard 本身仍使用临时容器，但会读取该设备目录中已保存的锁屏与主屏壁纸文件。已用非默认测试壁纸验证原版锁屏渲染；原版「设置」能写出主屏壁纸文件。桌面窗口检测到壁纸文件变化后会通知运行中的 SpringBoard，锁屏和主屏都已实测即时刷新。

原版「设置」的亮度滑块经 BackBoard 消息保存到同一设备目录，重启后恢复。macOS 窗口按保存值调暗模拟画面，不更改 Mac 的实体屏幕亮度。命令行输出的原始来宾帧不叠加这个调暗层。

iOS 6 继续使用 ARMv7 和同类共享缓存格式。启动层新增了 `LC_MAIN`，更换了 ARM commpage 地址和部分 Mach 接口，并使用新版 `libdispatch` 工作线程协议。显示与触摸服务迁到独立的 `backboardd`，应用清单查询改用 XPC。PortQuarry 在 UI 来宾中启动原版 QuartzCore 渲染服务，通过共享映射接收像素，并为原版 MobileInstallation 客户端提供应用清单。

```sh
ios6_dir=$(mktemp -d /tmp/portquarry-ios6.XXXXXX)
curl -fL 'https://secure-appldnld.apple.com/iOS6/Restore/041-7175.20120919.wvv7Y/iPhone3,1_6.0_10A403_Restore.ipsw' \
  -o "$ios6_dir/firmware.ipsw"
uv run --script prepare_firmware.py "$ios6_dir/firmware.ipsw" "$ios6_dir/root.dmg"
mkdir "$ios6_dir/mount"
hdiutil attach -readonly -nobrowse -noautofsck -mountpoint "$ios6_dir/mount" "$ios6_dir/root.dmg"
make firmware-ios6-smoke FIRMWARE_ROOT="$ios6_dir/mount"
make settings-simulator FIRMWARE_ROOT="$ios6_dir/mount" SETTINGS_FRAME=build/ios6-settings-window.png
```

`firmware-ios6-smoke` 验证上述入口、SpringBoard 开机通知和首帧、CoreGraphics 像素、原版 libSystem DNS 与 Security.framework，以及「设置」和 Safari 的完整画面。主屏测试拖动原版锁屏滑块，检查 SpringBoard 发布解锁状态并画出图标网格和 Dock。测试还给原版「设置」发送触摸并检查「勿扰模式」和 Wi-Fi 开关。

手动验证的页面、开关和仍缺失的系统服务记录在 [iOS 6 设置实测](docs/ios6-settings.md)。

准备工具校验 10A403 的 IPSW SHA-1 `4553077c61fd9c487c906ee419d2159f807a00fb`，然后读取解密所需的根镜像 key。 [10A403 固件资料](https://theapplewiki.com/wiki/Keys:Sundance_10A403_(iPhone3,1))

<details>
<summary>iOS 5（9A334）样本的 SHA-256 与静态证据</summary>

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
- 事件队列、pthread 同步和 launchd 服务查询参考 Apple 的同期源码。 [XNU 事件队列](https://github.com/apple-oss-distributions/xnu/blob/xnu-1699.24.8/bsd/kern/kern_event.c) · [pthread 同步](https://github.com/apple-oss-distributions/xnu/blob/xnu-1699.24.8/bsd/kern/pthread_support.c) · [launchd 消息接口](https://github.com/apple-oss-distributions/launchd/blob/launchd-392.18/launchd/src/protocol_jobmgr.defs)
- 来宾的应用启动套接字按原版 liblaunch 的数据格式收发，iOS 5 的 ARMv7 布局在固件中的 liblaunch 上核对。 [Apple liblaunch 源码](https://github.com/apple-oss-distributions/launchd/blob/launchd-392.18/launchd/src/liblaunch.c)
- iOS 5 的手势类型、触点数量位置和接触位由原版 GraphicsServices 与同期的鼠标输入实现交叉验证。 [MouseSupport 的 iOS 5 输入实现](https://github.com/mringwal/mouse-support/blob/master/Tweak.xm#L285-L348)
- `IODeviceTree` 的机型属性取自同一 9A334 恢复包内的 `DeviceTree.n90ap.img3`。 [9A334 DeviceTree 条目](https://theapplewiki.com/wiki/Keys:Telluride_9A334_(iPhone3,1)#DeviceTree)
- touchHLE 的公开目标是运行早期 iOS 应用。另一个项目 a32rt 同样提供 ARM32 Mach-O 执行和原版 `dyld` 启动路径，具备后续参考价值。 [touchHLE](https://github.com/touchHLE/touchHLE) · [a32rt](https://github.com/zw3rk/a32rt)
- 根镜像格式参考了公开实现的 FileVault v2 头和分块布局。 [libdmg-hfsplus](https://github.com/planetbeing/libdmg-hfsplus/blob/master/dmg/filevault.c)
- DNS 请求和回调的消息结构取自同期 Apple 开源实现。 [Libinfo 查询模块](https://github.com/apple-oss-distributions/Libinfo/blob/Libinfo-406.17/lookup.subproj/mdns_module.c) · [mDNSResponder 协议](https://github.com/apple-oss-distributions/mDNSResponder/blob/mDNSResponder-320.10/mDNSShared/dnssd_ipc.h)
