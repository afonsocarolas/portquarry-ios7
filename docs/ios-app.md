# iOS 应用

`ios/` 提供 SwiftUI 界面，负责宿主输入、显示和固件导入。静态链接的 Rust 运行时在专用线程上运行原版 iOS 用户态程序，包含 [ARMv7 解释器](interpreter.md) 和 Darwin 兼容层。

2026-11-28 实测，固件为 iPhone3,1 iOS 6.0 (10A403)：

| 环境 | 结果 |
| --- | --- |
| 实体 iPhone 14（iOS 17.3.1） | 原版主屏：解锁、从图标打开「设置」和 Flappy Bird、Home 键返回并再次打开。原版「照片」显示空相簿页，Safari 启动并显示界面。应用内导入 1.57 GB 固件归档约 40 秒。原版「设置」在启动后 6–12 秒内显示首页，脚本触摸进入「通用」。Flappy Bird 1.2 显示标题画面，脚本点击开始并起飞，撞水管后进入 Game Over；标题与游戏中应用统计为 60 帧／秒 |
| 实体 iPhone 17 Pro（iOS 27.0.1） | 2026-11-29：全新安装后应用自己下载并解包固件，不到 40 秒进入「设置」。现在的构建在真机检查里全部通过（相机权限已允许）。「设置」首帧 2.7–2.9 秒；主屏从头启动 14.8–16.8 秒画出第一帧，从保存的状态恢复 0.2 秒（保存 0.6 秒，125 MB）；Flappy Bird 60 帧／秒，占一个核心约 52%。按每秒 60 次移动手指（下面「每条扫描线都原生执行」），主屏拖动翻页最好的一秒 61 帧，「设置」滚动 51 帧 |
| iOS 27.2 模拟器（iPhone 18 Pro Max） | 同样的流程通过，另外验证了关闭「设置」后接着启动 Flappy Bird |

真机上的画面由应用存到「文稿／Diagnostics」后取回，下面后两张是实体 iPhone 上的来宾帧。

![原版 iOS 6 设置运行在 iOS 应用内](ios-app-settings.png)
![原版 Flappy Bird 运行在 iOS 应用内](ios-app-flappy.png)
![实体 iPhone 上的原版设置「通用」页](ios-device-settings.png)
![实体 iPhone 上的 Flappy Bird Game Over](ios-device-flappy.png)

面向使用者的安装步骤见 [在 iPhone 上安装](ios-sideload.md)，哪些应用和功能可用见 [兼容性清单](compatibility.md)。

## 构建

需要 Xcode、Rust（含 `aarch64-apple-ios` 与 `aarch64-apple-ios-sim` 目标）和 XcodeGen。

```sh
rustup target add aarch64-apple-ios aarch64-apple-ios-sim
make ios-simulator IOS_SIMULATOR=<模拟器 UDID>
make ios-ipa         # build/dist/PortQuarry-<版本>-iOS-arm64-unsigned.ipa
make release             # 构建同版 IPA 和签名 APK
make release-with-ios6   # 构建内置 iOS 6 固件归档的 IPA，约 748 MB
```

`make release` 同时构建 `build/dist/PortQuarry-<版本>-Android-arm64.apk`。运行前设置 `ANDROID_RELEASE_KEYSTORE`、`ANDROID_RELEASE_KEY_ALIAS` 和 `ANDROID_RELEASE_STORE_PASSWORD`。密钥密码与 keystore 密码不同时，另设 `ANDROID_RELEASE_KEY_PASSWORD`。Android 构建环境见 [简体中文 README](../README.zh-CN.md#从源码构建)。

`make ios-ipa` 和 `make ios-simulator` 默认构建纯 Rust 运行时。原版主屏第二页可以打开导入的应用和 BuzzBee。应用列表变化后会刷新原版 LaunchServices 缓存。旧兼容构建仍可用于迁移期间的回归对照，通过 `make ios-ipa PQ_IOS_NATIVE_ONLY=0` 或 `make ios-simulator PQ_IOS_NATIVE_ONLY=0` 构建。

从 0.2.1 起，Rust 版的锁屏和主屏直接显示原版窗口服务器提交的帧。iOS 宿主把 UIKit 触摸的坐标、时间和取消事件传给来宾。可用 `make rust-springboard-smoke FIRMWARE_ROOT=…` 验证快速解锁、从主屏打开设置和按 Home 返回。

### 下一版本待办

- 将 AudioQueue 的 PCM／MP3 播放和缓冲区回调迁到 Rust，并验证回调在原版 CFRunLoop 上触发。OpenAL 的 PCM 播放已在 iPhone 14 和 Mac 上通过原版 ARM 程序验证。
- 移植 SpringBoard 休眠快照。届时验证退出宿主后重开，从持久化快照恢复原版主屏。
- 替换仍依赖 Python 的兼容构建、桌面工具和回归测试，逐项验证替代路径后清理旧文件。

`make ios-ipa` 生成未签名的 arm64 包，安装前需要用自己的签名身份重新签名。工程不含任何团队和描述文件。本机已有覆盖目标设备的开发描述文件（例如团队的通配符描述文件）和对应证书时，可以直接签名安装，不会在开发者账号上新建任何内容：

```sh
ios/scripts/install-device.sh <设备 UDID> /path/to/profile.mobileprovision
```

也可以在 `ios/` 下运行 `xcodegen generate --spec project-native.yml`，打开生成的 `PortQuarryNative.xcodeproj`，为目标选择开发团队后运行到设备，或把 IPA 交给侧载工具签名。

构建阶段脚本 `ios/scripts/install-runtime.sh` 会打包内置游戏和许可证。兼容构建还会生成 `pqcpu.framework`，安装 Python 标准库和扩展模块，并把仓库顶层的 Python 源码、`cpu/python/unicorn` 和 `ios/python/ios_main.py` 复制到应用包的 `app/` 目录。

## 内置固件的包

`make ios-ipa-with-ios6` 把 `artifacts/firmware/ios6/ios6-root.tar.zst` 放进应用包，测试者只需要安装这一个 IPA。首次启动时应用自动把归档解包到 Application Support，之后直接可用；在实体 iPhone 14 上全新安装实测，解包约 50 秒，随后原版「设置」正常显示。

```sh
cargo run --locked --release --manifest-path mobile/Cargo.toml --bin pack-ios-firmware -- \
  /path/to/10A403/mount artifacts/firmware/ios6/ios6-root.tar
zstd -19 -T0 artifacts/firmware/ios6/ios6-root.tar     # 1.57 GB → 约 737 MB
make ios-ipa-with-ios6
```

这个包里有 Apple 的固件，只供持有该固件的人自己测试，不要放到公开的下载地址。归档留在应用包里，解包后设备上总共占用约 2.4 GB。包仍然是未签名的，安装前要用自己的身份签名。

## 提供固件和应用

应用包内没有 Apple 的文件。固件由应用从 Apple 的服务器下载。应用自带一个原创小游戏 [BuzzBee](../games/buzzbee/README.md)，其余游戏由使用者自行提供。

1. 在欢迎页点 `Download iOS 6.0`（设置页的 Firmware 里叫 `Download iOS 6.0 from Apple`）。应用下载 `iPhone3,1_6.0_10A403_Restore.ipsw`（930 MB，支持断点续传），核对大小和 SHA-1，向 `api.ipsw.me` 查询根文件系统密钥，然后在本机解密并解包。查不到密钥时可以手动输入。
2. Rust 安装器在 iOS 和 Android 上读取 IPSW，解密磁盘映像、展开 UDIF 压缩块并提取 HFSX 卷，保留文件修改时间。默认省略语音模型、手写模型和非英文输入法等数据，安装后约占 1.0 GB。
3. 已经有这份 IPSW 时，把它放进应用在「文件」App 或 Finder 文件共享里的文件夹，点 `Install from …`；或者点 `Choose File`（欢迎页）或 `Choose a Firmware File…`（设置页）选择它。欢迎页的 `Copy Link` 和 `Safari` 把 Apple 的下载地址交给用户，让用户自己在 Safari 或电脑上下载。旧版工具打的 `.tar` 固件归档仍然可以导入。
4. 在设置页（右上角的齿轮）的 `Your apps` 里点 `Add App…` 选择未加密的 `.ipa`，或者把它放进应用文件夹里的 `Apps`，它会出现在这个列表里。

Mac 上可以用同一个 Rust 安装器。将根文件系统密钥放入环境变量 `PQ_FIRMWARE_KEY`，目标目录需尚未创建。

```sh
cargo run --locked --release --manifest-path mobile/Cargo.toml --bin install-ios-firmware -- \
  iPhone3,1_6.0_10A403_Restore.ipsw /path/to/root
```

模拟器调试时可以跳过导入，直接指向 Mac 上的挂载目录：

```sh
make ios-simulator IOS_SIMULATOR=<UDID> \
  IOS_ENVIRONMENT='PQ_FIRMWARE_ROOT=/path/to/10A403/mount PQ_AUTORUN=settings'
make ios-simulator IOS_SIMULATOR=<UDID> \
  IOS_ENVIRONMENT='PQ_FIRMWARE_ROOT=/path/to/10A403/mount PQ_APP=/path/to/FlappyBird.ipa PQ_AUTORUN=app'
```

## 一条命令的真机检查

```sh
make ios-device-check IOS_DEVICE=<设备 UDID>
```

在装好当前版本和固件的设备上，这条命令用 Rust 运行时依次执行十三个场景。它核对设置导航、滚动和原版键盘，检查计算器的运算结果、备忘录的编辑、通讯录、邮件、相机、照片、Safari，以及从锁屏解锁、打开应用和按 Home 返回。游戏场景需要已导入一款游戏。内置 BuzzBee 要达到每秒 30 帧并飞过五根柱子。

Rust 检查器按次采集状态、关键画面和来宾日志，默认保存到 `build/ios-device-check/`。可以指定场景单独运行，例如 `ios/scripts/device-check.sh <UDID> build/device-settings settings settings-scroll`。测试包使用其他 Bundle Identifier 时，通过 `IOS_BUNDLE_ID` 指定。相机场景需要系统相机许可。

在 Mac 上运行 `make notes-smoke FIRMWARE_ROOT=/path/to/10A403/mount` 可检查原版备忘录的持久化。测试在原版键盘输入 Hi，核对 `notes.sqlite` 的标题和正文，再用同一个来宾数据卷重开应用。

## 无人值守检查

真机上没有截图和点按工具，应用提供几个环境变量供自动化使用：

| 变量 | 作用 |
| --- | --- |
| `PQ_AUTOIMPORT` | 没有固件时自动导入「文稿」里的第一个归档 |
| `PQ_AUTORUN` | `settings`、`safari`（配合 `PQ_URL`）、`photos` 或 `app`，就绪后自动启动 |
| `PQ_NATIVE_RUNTIME` | 设为 `1`，让锁屏、主屏、原版内置应用及内置 BuzzBee 走 Rust 运行时。可用 `PQ_AUTORUN=system:<应用标识>` 直接打开内置应用。 |
| `PQ_NATIVE_HOME` | 设为 `1` 并配合 `PQ_AUTORUN=home`，验证 Rust 运行时中的原版锁屏、主屏及内置应用。 |
| `PQ_NATIVE_SETTINGS` | 设为 `1` 并配合 `PQ_AUTORUN=settings`，用 Rust 运行时验证原版「设置」。固件归档与 IPSW 安装均使用 Rust。 |
| `PQ_NATIVE_BUZZBEE` | 设为 `1` 并配合 `PQ_AUTORUN=buzzbee`，从 iOS 应用启动内置 BuzzBee 的 Rust 版本。`PQ_AUTOPLAY=buzzbee` 可让游戏自动飞行。 |
| `PQ_NATIVE_SAFARI` | 设为 `1` 并配合 `PQ_AUTORUN=safari`，允许 Rust 运行时中的原版 Safari 联网。可用 `PQ_URL` 指定初始 HTTP 或 HTTPS 地址。 |
| `PQ_SCRIPT` | 用来宾点坐标执行输入。例子为 `wait-frame:60;tap:87,366,500;capture:settings`，500 表示按住 500 毫秒。 |
| `PQ_AUTOPLAY` | `flappy`：按每帧画面里小鸟和水管缺口的位置自动点击，用于演示和无人值守检查。模拟器里实测得 4 分 |
| `PQ_CAPTURE` | 把最新一帧、脚本截图、状态和 Rust 来宾日志写到「文稿／Diagnostics」。 |
| `PQ_PROFILE` | 每个来宾每秒在日志里写一行 `[profile]`：来宾代码、合成线程、内核层、取帧、交给界面和空闲各占的毫秒数，执行的指令数，新帧之间的间隔 |
| `PQ_PROFILE_INTERVAL` | `[profile]` 每行覆盖的秒数，默认 1；比如 `0.05` 可以看清一次按键之后的半秒里发生了什么 |
| `PQ_NETWORK_PROBE` | 启动时让应用自己解析并连接指定主机，用来区分宿主网络问题和来宾问题 |

```sh
# 启动、等待 45 秒，再把帧、状态和日志取到 build/device-settings
ios/scripts/device-run.sh <UDID> 45 build/device-settings PQ_AUTORUN=settings 'PQ_SCRIPT=wait:30;tap:150,360'
```

## 主屏

应用打开后直接启动原版 SpringBoard（设置页的 `Home Screen` 可以重新开始）：先是锁屏，滑动解锁后进入主屏，点图标打开应用，按屏幕下方的 Home 键返回。导入的 `.ipa` 出现在主屏第二页。

Mac 上的窗口为每个来宾启动一个进程；iOS 只允许一个进程，所以 `home_session.py` 把每个来宾放在一条线程里，各自带一个解释器实例：

| 事项 | 做法 |
| --- | --- |
| 启动应用 | SpringBoard 的启动请求由回调直接交给会话，会话新开一条线程运行该应用，返回它的来宾进程号 |
| 显示 | 每个来宾保留自己的最新一帧，会话只把前台来宾的帧交给界面；应用画出第一帧后才通知 SpringBoard 它已就绪 |
| 输入 | 触摸写入前台来宾的管道，Home 键交给 SpringBoard |
| 回到主屏 | SpringBoard 的缩小动画需要应用的最后一帧，会话从内存直接提供 |
| 后台 | 回到主屏后应用线程停在调度循环的入口，不占 CPU；再点图标时继续 |
| 停止 | 会话对每条来宾线程触发 `KeyboardInterrupt`，各自保存数据后退出 |

解释器在 ctypes 调用期间释放 GIL，两个来宾可以各占一个核心。原版的翻页和滚动惯性由 `CADisplayLink` 驱动，现在所有 iOS 6 来宾都能收到屏幕刷新通知（此前只有 OpenGL 游戏有）。

2026-11-28 在 Mac 上用同一套会话代码逐个点开主屏第一页的图标：

| 结果 | 应用 |
| --- | --- |
| 画出界面 | 信息、日历、照片、视频、地图（无地图数据）、天气、Passbook、备忘录、提醒事项、时钟、Game Center、iTunes 和 App Store（空白页）、设置、电话、Safari、音乐、相机、邮件 |

![主屏第一页各应用的画面](ios6-stock-apps.png)

这张表只说明应用能启动并画出第一屏，没有逐个验证功能。真机上验收的是：解锁、从图标打开「设置」、按 Home 返回、再次打开；翻到第二页打开 Flappy Bird、玩到 Game Over、返回再打开。

![实体 iPhone 上的原版主屏](ios-device-home.png)

`make home-session-smoke FIRMWARE_ROOT=…` 在 Mac 上用解释器跑同样的流程。

### 下次打开接着用

启动原版 SpringBoard 要十几秒，都是解释执行的启动工作。所以应用退到后台满十秒后，会话把 SpringBoard 存成一个文件（`guest_hibernate.py`）：内核层的对象、每条线程的寄存器、来宾内存，以及它自己的可写文件。下次打开应用时直接读回来，从主屏接着用。十秒之内回到应用，什么都不会发生。

| 事项 | 做法 |
| --- | --- |
| 保存之前 | 如果有应用在前台，先按一次 Home 回到主屏，再结束来宾里的应用。所以恢复后看到的是主屏，不是离开时的那个应用 |
| 什么时候作废 | 文件只对写它那一刻成立。应用回到前台、来宾继续运行的那一刻它就被删掉；恢复时读完也立刻删掉。能留下来的文件，一定属于一个之后什么都没做过的来宾 |
| 用不了的时候 | 应用版本、固件、数据目录或导入的应用有任何变化，或者来宾里有存不下来的东西（比如打开着的网络连接），就照常从头启动 |
| 时间 | 来宾的单调时钟从保存的那一刻接着走，墙上时钟是真实时间，状态栏的时钟在恢复后更新 |
| 宿主资源 | 打开的文件按路径重新打开；文件映射和共享内存重新建立；来宾已经删除但还映射着的临时文件，内容随文件一起保存 |
| 钩子 | 内核层挂在来宾地址上的回调大多是函数里定义的函数，按名字在同一份源码里找回，并取回它们捕获的变量 |

系统可能清掉缓存目录里的这个文件，应用也可能在后台的十秒之内被结束，这两种情况下一次都是照常启动。无人值守的检查不使用保存的状态，除非设置 `PQ_SAVED_HOME=1`；脚本里的 `away` 和 `back` 相当于应用退到后台和回到前台。

2026-11-29 实测：

| | 从头启动到主屏第一帧 | 保存 | 从保存的状态恢复 |
| --- | --- | --- | --- |
| Mac | 约 9–13 秒 | 0.2 秒，128 MB | 0.2 秒 |
| iPhone 14 | 18 秒 | 0.6–0.7 秒，126 MB | 0.1–0.2 秒 |

iPhone 14 上恢复后翻到第二页、打开导入的 Flappy Bird，游戏以每秒 59 帧运行。`make hibernation-smoke FIRMWARE_ROOT=…` 在 Mac 上跑一遍往返：一个进程启动、解锁、打开「设置」、保存后不做任何清理就退出；另一个进程恢复，要求 6 秒内显示主屏，然后翻页、打开「设置」、按 Home 返回，再保存一次并继续运行。

## 工作方式

| 部分 | 做法 |
| --- | --- |
| 画面 | Python 把来宾提交的 BGRA 帧交给 Swift 的回调，界面直接显示，不再编码 PNG |
| 输入 | 触摸和 Home 键以文本行（`touch down X Y`、`home down` 等）写入管道 |
| 切换 | 在设置页里选另一种启动方式时，先在 Python 线程里触发 `KeyboardInterrupt` 停下当前来宾，会话收尾后再启动新的；来宾自己停止时回到一个只有 `Home Screen` 按钮的起始页 |
| 图形 | 导入的应用通过 `host_gl.py` 的 EAGL 后端使用宿主 OpenGL ES；每个来宾上下文对应一个同版本的宿主上下文 |
| 数据 | 来宾设置和应用存档保存在 Application Support 的设备目录 |

## 所有窗口都由原版窗口服务器显示

应用的每个窗口（主窗口、状态栏、键盘、提示框，SpringBoard 的墙纸和图标、锁屏）各自有一个图层上下文，原版的渲染服务器把它们合成到屏幕上，动画也由它播放。早先只有主窗口和状态栏能出现在它的输出里，其余的要靠把窗口用 `renderInContext:` 画进位图来补，每秒大约一帧，也没有动画。原因是内核层有两处拒绝，让这些窗口的图层提交到不了渲染服务器：

| 拒绝 | 后果 | 现在 |
| --- | --- | --- |
| 一条 Mach 消息最多带 1 MiB 的外带数据 | 窗口的第一次提交带着整屏位图（640 × 960 × 4 字节）时被丢弃，这个窗口在渲染服务器里始终没有根图层：墙纸、锁屏、提示框的背景都是这样 | 上限是 64 MiB |
| `vm_remap` 不接受属于文件映射的内存 | 渲染服务器取不到图像，放弃这次提交；键盘的图像来自映射进来的缓存文件 | 给调用方一份当前内容的副本 |

`PQ_NO_WINDOW_SERVER_FRAMES=1` 可以换回窗口截取，只用于对照。原版键盘会忽略在同一次运行循环里开始又结束的触摸；按下事件被来宾取走之后，抬起事件才会送达。

2026-11-29 实测，脚本注入触摸，数字是屏幕上实际更新的帧数：

| 场景 | 之前 | 现在 |
| --- | --- | --- |
| Mac：滑动解锁（6 秒内） | 3 帧 | 36 帧 |
| Mac：主屏翻一页（5 秒内） | 1 帧 | 21 帧，帧间隔的中位数 47 毫秒 |
| iPhone 14：解锁和主屏翻页 | 约每 0.8 秒一帧 | 每秒 8–15 帧 |
| iPhone 14：键盘出现时 | 约每秒一帧 | 最多每秒 19 帧 |

邮件的账户表单里点文本框不会出现键盘，这在两种显示方式下都一样，原因还没有查。

2026-11-28 在 iPhone 14 上验证：设置 → 通用 → 关于本机 → 名称，键盘出现，依次点 H、I、R，文本框显示「Hir」。

### 合成器的扫描线代码改为原生

卡顿的另一半在合成器自己的代码上：它画每条扫描线都要执行几百条和像素无关的指令。把这些代码换成解释器里的原生实现之后（见 [解释器](interpreter.md#原生例程)），同样的操作再测一遍：

| 场景 | 之前 | 之后 |
| --- | --- | --- |
| Mac：主屏翻一页 | 帧间隔的中位数 35–48 毫秒 | 17 毫秒，也就是来宾自己的每秒 60 帧 |
| Mac：「设置」列表滚动（6 秒内） | 没有记录 | 116 帧，帧间隔的中位数 21 毫秒 |
| iPhone 14：解锁和主屏翻页，最好的一秒 | 15 帧 | 22 帧 |
| iPhone 14：「设置」列表滚动，最好的一秒 | 8 帧 | 19 帧 |
| iPhone 14：键盘出现时，最好的一秒 | 19 帧 | 20 帧 |

后来查明，表里手机上拖动时的帧数受的是测试脚本的限制：那时脚本的 `swipe` 每 0.11 秒才移动一次手指，来宾每收到一次触摸画一帧，拖动中最多也就每秒九帧左右。见下一节。

### 每条扫描线都原生执行

`PQ_PROFILE=1` 让每个来宾每秒打印一行：解释器执行来宾代码（合成线程单列）、内核层、取帧、交给界面、空闲各占多少毫秒，以及屏幕上新帧之间的间隔。在 iPhone 14 上用它看拖动主屏：SpringBoard 六到八成的时间在空闲，帧间隔稳定在 116 毫秒，正好是脚本移动手指的间隔。把脚本改成每秒 60 次移动（和真实手指一样，总时长不变）之后，帧间隔降到 20–33 毫秒，合成线程占满每秒 780 毫秒：这时才是解释器跟不上。

PC 采样显示，合成线程的指令约一半花在多边形光栅化器每条扫描线的固定开销上：比较两条边的交点、调用 `floorf` 和 `ceilf`、按图层范围裁剪、准备插值量和扫描线例程的参数、扫完后把边下移一行。每条扫描线约 150 条指令，一帧约 5400 条扫描线。这两段现在也原生执行（见 [解释器](interpreter.md#原生例程)），Mac 上同样的拖动，来宾指令从 3.1 亿降到 1.9 亿。

2026-11-29 实测，脚本按每秒 60 次移动手指，第二个核打开：

| 场景 | 之前 | 之后 |
| --- | --- | --- |
| iPhone 14：主屏拖动翻页，最好的一秒 | 36–42 帧，帧间隔 20–33 毫秒 | 57–61 帧，帧间隔 16–17 毫秒 |
| iPhone 14：「设置」列表滚动，最好的一秒 | 19 帧 | 35 帧 |
| iPhone 17 Pro：主屏拖动翻页，最好的一秒 | 没有在这个速度下测过 | 57–61 帧，帧间隔 17 毫秒 |
| iPhone 17 Pro：「设置」列表滚动，最好的一秒 | 18 帧（旧脚本） | 51 帧 |

两台手机拖动主屏时都跟上了每秒 60 次的手指，SpringBoard 仍有七成以上的时间空闲。来宾按触摸画帧：Mac 上把手指移动加快到每秒 120 次，帧间隔跟着降到 10–11 毫秒，所以 iPhone 17 Pro 的 120 Hz 触摸还能画得更快，前提是处理器跟得上。「设置」滚动还没到 60 帧，那里花时间的是「设置」自己的进程。

### 主屏和应用之间的过渡

拖动翻页到了每秒 60 帧之后，剩下不顺的是打开应用和按 Home 键的缩放动画。iPhone 14 上它们只有四五帧，帧间隔约 200 毫秒。查下来是四件事：

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 缩放动画每帧要约 1000 万条来宾指令，拖动翻页只要约 60 万 | 动画每帧都在改图层的透明度，合成器走的是带颜色的通用路径：纹理乘颜色、纯色填充黑底，这几段原生实现都不接手 | 透明度、灰度采样、带透明度的纹理和纯色填充改为原生执行（见 [解释器](interpreter.md#原生例程)）。同一组切换的来宾指令从 2.7 亿降到 1.1 亿 |
| 按下 Home 的一瞬间先闪一下灰屏 | 会话立即改显示 SpringBoard，而 SpringBoard 的最后一帧还是上次打开应用时放大到全屏的启动图 | 按下 Home 后继续显示应用的最后一帧，直到 SpringBoard 画出新的一帧 |
| 从后台回到应用时看不到放大动画 | 应用一直在后台挂着，帧也还在，会话一点图标就切到应用，SpringBoard 画的放大过程没人显示 | 打开应用时先显示 SpringBoard，等它画了几帧、又停下 80 毫秒（最多 1.2 秒）再切到应用 |
| 按下 Home 约 0.4–0.5 秒后动画才开始 | 松开按键后 SpringBoard 等约 0.3 秒，看是不是双击（双击打开多任务栏）。这是原版 iOS 6 的行为，真机上也一样，没有改 | 不变 |

先前以为「再次打开要两秒」，其实是测量的误会：应用在后台保持挂起，再次打开立刻就有画面，只是之后画面不再变化，计数里就没有新帧。

2026-11-29 实测（Mac 关闭第二个核，iPhone 打开第二个核），帧间隔：

| 场景 | 之前 | 之后 |
| --- | --- | --- |
| Mac：按 Home，前半（应用缩小） | 44–107 毫秒，整段 5 帧 | 10–12 毫秒 |
| Mac：按 Home，后半（图标飞回） | 248 毫秒 | 29–41 毫秒，整段 16 帧 |
| Mac：打开「设置」的缩放 | 43–69 毫秒 | 22–41 毫秒 |
| Mac：从后台回到「设置」 | 2 帧，看不到动画 | 17 帧 |
| iPhone 14：按 Home，前半 | 约 200 毫秒，整段约 4 帧 | 18 毫秒 |
| iPhone 14：按 Home，后半 | 约 200 毫秒 | 51–62 毫秒 |
| iPhone 14：打开「设置」的缩放 | 约 200 毫秒 | 30–58 毫秒 |
| iPhone 17 Pro：按 Home，前半 | 没有测 | 12–33 毫秒 |
| iPhone 17 Pro：按 Home，后半 | 没有测 | 42–44 毫秒 |
| iPhone 17 Pro：打开「设置」的缩放 | 没有测 | 26–42 毫秒 |

两台手机上十三个场景的真机检查都全部通过。

现在后半段每帧只剩约 150 万条来宾指令，分散在 QuartzCore 遍历图层树的几百个函数里，没有集中的热点；Mac 上时间约三分之二花在解释这些指令，四分之一在原生像素例程。要再快，得整体提高解释器的速度。打开应用时 SpringBoard 还会解码应用的全屏启动图（PNG，约占这段过程的 7%），也还在来宾代码里。

## 相机

Rust 运行时给原版「相机」接入宿主提供的取景画面。

| 环节 | 做法 |
| --- | --- |
| 启动 | 相机和「照片」一样，与原版图库守护进程 assetsd 在同一个会话里运行 |
| 画面来源 | iOS 使用 `AVCaptureSession`，Android 使用 Camera2。系统在打开来宾相机时询问权限。宿主画面以 480 × 640 BGRA 送给来宾。没有可用画面时显示移动色条。 |
| 取景器 | 会话在来宾主线程上调用相机视图自己的「预览已开始」回调，光圈随之打开；一个放在控件下面的图层以一块 IOSurface 为内容，宿主每 0.1 秒把新的一帧写进去 |
| 快门 | 原版的拍照方法被替换：把当前这一帧交给来宾的 UIKit 编码成 JPEG，再调用 `UIImageWriteToSavedPhotosAlbum`，由原版 assetsd 写入相机胶卷并登记到图库 |

`make camera-smoke FIRMWARE_ROOT=…` 在 Mac 上打开原版相机，检查取景画面、快门生成的 JPEG、照片库数据库记录，以及重开原版「照片」后的相机胶卷。

当前支持拍摄静态照片。录像、闪光灯、在来宾切换摄像头、变焦、对焦和照片缩略图仍待实现。iOS 真机测试可通过 `PQ_CAMERA=front` 指定前置镜头，或通过 `PQ_CAMERA=torch` 打开后置摄像头的补光灯。

## 画面为什么变快了

0.3 里原版「设置」滚动时几秒才出一帧。测下来时间不在启动，也不在帧的传输，而在来宾自己的软件合成上：

| 发现 | 做法 |
| --- | --- |
| 分组表格背后的细条纹是 8 × 1 点的图案色，原版软件合成器逐片绘制，「设置」一帧约 15,500 个多边形 | UIKit 用小图创建图案色时，让来宾先把它当图案画进一张至少 64 × 64 点的大图，再用大图创建颜色。画面相同，一帧约 180 个多边形（`guest_patterns.py`） |
| 每一帧被画两遍：原版窗口服务器合成一次，窗口截取又用 `renderInContext:` 重画一次 | 所有应用直接显示窗口服务器的输出，它只重画变化的区域（`guest_uikit_window.py`，见下面「所有窗口都由原版窗口服务器显示」） |
| 合成器的像素循环是标量代码，每像素几十条指令 | 五个循环在解释器里原生执行，见 [解释器](interpreter.md#原生例程) |

2026-11-28 实测，iPhone 14（iOS 17.3.1），脚本注入触摸：

| 项目 | 优化前 | 优化后 |
| --- | --- | --- |
| 单独启动「设置」到首帧 | 8.1 秒 | 3.7 秒 |
| 从主屏图标打开「设置」到首帧 | 8.7 秒 | 3.8 秒 |
| 「设置」列表滚动 | 没有在真机上计数；Mac 上一帧要 5 亿条以上来宾指令，约 3 秒 | 每秒 4–8 帧 |
| SpringBoard 到首帧 | 18.2 秒 | 17.4 秒 |
| Flappy Bird | 60 帧／秒，占一个核心约 44% | 相同 |

没有变快的部分：SpringBoard 从头启动到第一帧仍然要 18 秒左右，启动的指令分散在属性列表解析、图标的 PNG 解压和 CoreGraphics 里，没有单一热点。现在的办法是不必每次都从头启动，见上面「下次打开接着用」。游戏画面仍然要从 GPU 读回一次；读回的像素现在原样交给界面，不再在 Python 里翻转和放大，但 CPU 占用没有可测的变化。宿主图形仍是 OpenGL ES，没有换成 Metal。

## 内存

最低系统是 iOS 17。原版 dyld 共享缓存（242 MB）以只读方式直接映射文件，来宾没有写过的页不计入应用内存，多个来宾实例之间共享。iOS 27.2 模拟器里实测的应用内存占用：

| 场景 | 占用 | 改为映射文件之前 |
| --- | --- | --- |
| 原版「设置」 | 约 177 MB | 约 771 MB |
| Flappy Bird 1.2 | 约 148 MB | 约 344 MB |

iPhone 14 上应用自己报告的占用（`phys_footprint`）：单独运行「设置」约 170 MB；主屏会话里 SpringBoard 加「设置」约 280 MB，SpringBoard 加 Flappy Bird 约 460 MB。内存 2–3 GB 的设备没有实测。

## 已知边界

| 项目 | 现状 |
| --- | --- |
| 真机 | 在一台 iPhone 14（iOS 17.3.1）和一台 iPhone 17 Pro（iOS 27.0.1）上验收过，触摸由脚本注入，没有人工长时间游玩。其他机型、系统版本和内存占用未测 |
| 来宾联网 | 设置页里的开关默认关闭，Safari 始终联网。此前联网的来宾会在 URL 加载器启动时因 `malloc` 报错中止，原因是内核层没有应答 `getifaddrs()` 用的接口列表查询，原版代码随后释放了未初始化的链表；补上 `lo0` 和 `en0` 后，Mac 上联网的 Flappy Bird 运行 40 秒无报错，Safari 取到 `example.com` 的标题。真机上 Safari 能启动，但测试用的 iPhone 对本应用没有可用网络（应用自身直连 IP 也报 `No route to host`），公网页面在真机上未验收 |
| 游戏声音 | 真机上 Flappy Bird 启动的 7 个 OpenAL 声音源全部在宿主进入播放状态，没有人在场确认听感。来宾日志有 `OALAudioSession` 设置类别失败的提示 |
| 主屏 | 后台应用只是静止，收不到进入后台的通知；同一时间只保留一个应用，打开另一个应用会结束前一个。没有多任务栏。「信息」等应用的后台守护进程不存在，功能只到界面为止 |
| 接着用 | 只保存 SpringBoard：离开超过十秒，来宾里开着的应用会被结束，回来看到的是主屏。保存和恢复只在 iPhone 14 上验证过，恢复后长时间使用没有测过。恢复出来的状态如果不对，重新打开应用会从头启动，因为文件读完就删了 |
| OpenGL ES | 宿主的 OpenGL ES 已被 Apple 标记为弃用，目前在 iOS 17.3.1 真机和 iOS 27.2 模拟器上可用。真机 GPU 不接受 BGRA 回读，iOS 后端固定用 RGBA 回读再换通道 |
| 帧传输 | 游戏画面先由 `glReadPixels` 读回再交给界面，没有直接渲染到屏幕 |
