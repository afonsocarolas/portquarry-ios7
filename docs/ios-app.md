# iOS 应用

`ios/` 是 PortQuarry 的 iOS 外壳：SwiftUI 界面、嵌入的 CPython 3.14 和 [ARMv7 解释器](interpreter.md)。Python 内核层与 Mac 版是同一份源码，在应用内的专用线程上运行，不使用 JIT，也不启动子进程。

2026-11-28 实测，固件为 iPhone3,1 iOS 6.0 (10A403)：

| 环境 | 结果 |
| --- | --- |
| 实体 iPhone 14（iOS 17.3.1） | 原版主屏：解锁、从图标打开「设置」和 Flappy Bird、Home 键返回并再次打开。原版「照片」显示空相簿页，Safari 启动并显示界面。应用内导入 1.57 GB 固件归档约 40 秒。原版「设置」在启动后 6–12 秒内显示首页，脚本触摸进入「通用」。Flappy Bird 1.2 显示标题画面，脚本点击开始并起飞，撞水管后进入 Game Over；标题与游戏中应用统计为 60 帧／秒 |
| 实体 iPhone 17 Pro（iOS 27.0.1） | 2026-11-29：全新安装后应用自己下载并解包固件，不到 40 秒进入「设置」。0.1.2 之后的构建十二个场景的真机检查全部通过（相机权限已允许）。「设置」首帧 2.7–2.9 秒；主屏从头启动 14.8–16.8 秒画出第一帧，从保存的状态恢复 0.2 秒（保存 0.6 秒，125 MB）；Flappy Bird 60 帧／秒，占一个核心约 52%。主屏解锁和翻页最好的一秒 22–29 帧，「设置」滚动 18 帧，键盘滑出 20 帧，和 iPhone 14 相差不多；第二个核开和关看不出差别 |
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
make ios-python      # 下载并校验 BeeWare 的 Python 3.14 iOS 支持包（约 37 MB）
make ios-simulator IOS_SIMULATOR=<模拟器 UDID>
make ios-ipa         # build/dist/PortQuarry-<版本>-iOS-arm64-unsigned.ipa
make ios-ipa-with-ios6   # 同上，内置 iOS 6 固件归档，约 748 MB
make release             # 一次构建：macOS DMG 与 iOS IPA
make release-with-ios6   # 同一对产物，都内置 iOS 6 固件
```

`make ios-ipa` 生成未签名的 arm64 包，安装前需要用自己的签名身份重新签名。工程不含任何团队和描述文件。本机已有覆盖目标设备的开发描述文件（例如团队的通配符描述文件）和对应证书时，可以直接签名安装，不会在开发者账号上新建任何内容：

```sh
ios/scripts/install-device.sh <设备 UDID> /path/to/profile.mobileprovision
```

也可以在 Xcode 中打开 `ios/PortQuarry.xcodeproj`（由 `xcodegen generate` 生成），为目标选择开发团队后运行到设备，或把 IPA 交给侧载工具签名。

构建阶段脚本 `ios/scripts/install-runtime.sh` 为当前平台编译解释器并装成 `pqcpu.framework`，安装 Python 标准库和扩展模块，再把仓库顶层的 Python 源码、`cpu/python/unicorn` 和 `ios/python/ios_main.py` 复制到应用包的 `app/` 目录。

## 内置固件的包

`make ios-ipa-with-ios6` 把 `artifacts/firmware/ios6/ios6-root.tar.zst` 放进应用包，测试者只需要安装这一个 IPA。首次启动时应用自动把归档解包到 Application Support，之后直接可用；在实体 iPhone 14 上全新安装实测，解包约 50 秒，随后原版「设置」正常显示。

```sh
uv run python tools/pack-ios-firmware.py /path/to/10A403/mount artifacts/firmware/ios6/ios6-root.tar
zstd -19 -T0 artifacts/firmware/ios6/ios6-root.tar     # 1.57 GB → 约 737 MB
make ios-ipa-with-ios6
```

这个包里有 Apple 的固件，只供持有该固件的人自己测试，不要放到公开的下载地址。归档留在应用包里，解包后设备上总共占用约 2.4 GB。包仍然是未签名的，安装前要用自己的身份签名。

## 提供固件和应用

应用包内没有 Apple 的文件。固件由应用从 Apple 的服务器下载，游戏由使用者自行提供。

1. 点 `Download iOS 6.0 from Apple`。应用下载 `iPhone3,1_6.0_10A403_Restore.ipsw`（930 MB，支持断点续传），核对大小和 SHA-1，向 `api.ipsw.me` 查询根文件系统密钥，然后在本机解密并解包。查不到密钥时可以手动输入。
2. 解密和解包由 `firmware_image.py` 与 `firmware_setup.py` 完成，不依赖 macOS 的磁盘工具：解开 FileVault 式的加密层、UDIF 压缩块和 HFSX 卷，保留修改时间。语音、手写、非英文输入法等来宾用不到的数据不解出，装好后约 1.0 GB、46,015 项。iPhone 14 上从已有的 IPSW 安装实测约 30 秒。
3. 已经有这份 IPSW 时，把它放进应用在「文件」App 或 Finder 文件共享里的文件夹，点 `Install from …`；或者点 `Choose a Firmware File…` 选择它。旧版用 `tools/pack-ios-firmware.py` 打的 `.tar` 归档仍然可以导入。
4. 在设置页（右上角的齿轮）的 `Your apps` 里点 `Add App…` 选择未加密的 `.ipa`，或者把它放进应用文件夹里的 `Apps`，它会出现在这个列表里。

在 Mac 上可以用同一套代码把 IPSW 解成目录：

```sh
uv run python firmware_setup.py iPhone3,1_6.0_10A403_Restore.ipsw /path/to/root --fetch-key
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

应用和固件已经装在设备上时，这条命令依次运行十二个脚本场景并逐项报告 PASS 或 FAIL：设置首帧、设置滚动的帧数、键盘滑出时的帧数、计算器、备忘录、通讯录、邮件、相机、照片、Safari、主屏（解锁并从图标打开设置）和游戏帧率。`PQ_AUTORUN=system:<包标识>` 可以直接打开固件里的任何应用。诊断文件保存在 `build/ios-device-check/`。

## 无人值守检查

真机上没有截图和点按工具，应用提供几个环境变量供自动化使用：

| 变量 | 作用 |
| --- | --- |
| `PQ_AUTOIMPORT` | 没有固件时自动导入「文稿」里的第一个归档 |
| `PQ_AUTORUN` | `settings`、`safari`（配合 `PQ_URL`）、`photos` 或 `app`，就绪后自动启动 |
| `PQ_SCRIPT` | 脚本化输入，例如 `wait:30;tap:87,366;home`，坐标是来宾的点 |
| `PQ_AUTOPLAY` | `flappy`：按每帧画面里小鸟和水管缺口的位置自动点击，用于演示和无人值守检查。模拟器里实测得 4 分 |
| `PQ_CAPTURE` | 把最新一帧、状态和 Python 日志写到「文稿／Diagnostics」，并记录声音源是否在宿主播放 |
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
| 输入 | 触摸和 Home 键以 `window.py` 相同的文本行写入管道 |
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

### 0.1.2

卡顿的另一半在合成器自己的代码上：它画每条扫描线都要执行几百条和像素无关的指令。把这些代码换成解释器里的原生实现之后（见 [解释器](interpreter.md#原生例程)），同样的操作再测一遍：

| 场景 | 0.1.1 | 0.1.2 |
| --- | --- | --- |
| Mac：主屏翻一页 | 帧间隔的中位数 35–48 毫秒 | 17 毫秒，也就是来宾自己的每秒 60 帧 |
| Mac：「设置」列表滚动（6 秒内） | 没有记录 | 116 帧，帧间隔的中位数 21 毫秒 |
| iPhone 14：解锁和主屏翻页，最好的一秒 | 15 帧 | 22 帧 |
| iPhone 14：「设置」列表滚动，最好的一秒 | 8 帧 | 19 帧 |
| iPhone 14：键盘出现时，最好的一秒 | 19 帧 | 20 帧 |

iPhone 17 Pro 上同样的操作，最好的一秒是 22–29 帧，和 iPhone 14 差不多，尽管它的处理器快得多。这说明手机上的瓶颈多半不在解释器本身。

手机上的提升比 Mac 上小得多：来宾指令少了一半以上，帧数只多了三到五成，说明手机上还有别的环节在限制帧率，没有查清。合成线程现在跑在第二个解释器核上（见 [解释器](interpreter.md#第二个核)），在 iPhone 14 上开和关对比，最好的一秒是 22 帧对 17 帧，其余大多数时候看不出差别。

## 相机

原版「相机」的取景画面在真机上由媒体服务器提供，这里没有它。`guest_camera.py` 的做法：

| 环节 | 做法 |
| --- | --- |
| 启动 | 相机和「照片」一样，与原版图库守护进程 assetsd 在同一个会话里运行 |
| 画面来源 | iOS 应用用 `AVCaptureSession` 取后置摄像头的 480 × 640 BGRA 帧（`CameraFeed.swift`），第一次使用时系统会询问相机权限；Mac 上没有接摄像头，用移动的彩条代替 |
| 取景器 | 会话在来宾主线程上调用相机视图自己的「预览已开始」回调，光圈随之打开；一个放在控件下面的图层以一块 IOSurface 为内容，宿主每 0.1 秒把新的一帧写进去 |
| 快门 | 原版的拍照方法被替换：把当前这一帧交给来宾的 UIKit 编码成 JPEG，再调用 `UIImageWriteToSavedPhotosAlbum`，由原版 assetsd 写入相机胶卷并登记到图库 |

`make camera-smoke FIRMWARE_ROOT=…` 在 Mac 上验证：取景器出现彩条，按快门后 `DCIM/100APPLE/IMG_0001.JPG` 是一张 JPEG，图库数据库里有一条记录，应用和守护进程都还在运行。

没有做的：录像、闪光灯、前后摄像头切换、变焦、对焦框；左下角的缩略图不会更新；「照片」里这张照片的缩略图和大图显示成黑色。真机上的画面在 iPhone 14 上验证过：允许相机权限后取景器显示后置摄像头的实时画面，按快门保存当前这一帧。无人值守的检查里手机平放在桌上，后置镜头什么也看不到，所以检查用 `PQ_CAMERA=torch` 打开手电筒（`PQ_CAMERA=front` 改用前置摄像头），并要求日志里的 `[camera] device frame` 一行不是全黑。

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
