# iOS 应用

`ios/` 提供 SwiftUI 界面，负责宿主输入、显示和固件导入。静态链接的 Rust 运行时在专用线程上运行原版 iOS 用户态程序，包含 [ARMv7 解释器](interpreter.md) 和 Darwin 兼容层。

![实体 iPhone 上的原版主屏](ios-device-home.png)
![实体 iPhone 上的原版设置「通用」页](ios-device-settings.png)

面向使用者的安装步骤见 [在 iPhone 上安装](ios-sideload.md)，真机结果见 [兼容性清单](compatibility.md)。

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

`make ios-ipa` 和 `make ios-simulator` 使用同一套 Rust 运行时。

从 0.2.1 起，Rust 版的锁屏和主屏直接显示原版窗口服务器提交的帧。iOS 宿主把 UIKit 触摸的坐标、时间和取消事件传给来宾。可用 `make rust-springboard-smoke FIRMWARE_ROOT=…` 验证快速解锁、从主屏打开设置和按 Home 返回。

### 下一版本待办

- 将 AudioQueue 的 PCM／MP3 播放和缓冲区回调迁到 Rust，并验证回调在原版 CFRunLoop 上触发。OpenAL 的 PCM 播放已在 iPhone 14 和 Mac 上通过原版 ARM 程序验证。
- 移植 SpringBoard 休眠快照。届时验证退出宿主后重开，从持久化快照恢复原版主屏。

`make ios-ipa` 生成未签名的 arm64 包，安装前需要用自己的签名身份重新签名。工程不含任何团队和描述文件。本机已有覆盖目标设备的开发描述文件（例如团队的通配符描述文件）和对应证书时，可以直接签名安装，不会在开发者账号上新建任何内容：

```sh
ios/scripts/install-device.sh <设备 UDID> /path/to/profile.mobileprovision
```

也可以在 `ios/` 下运行 `xcodegen generate`，打开生成的 `PortQuarry.xcodeproj`，为目标选择开发团队后运行到设备，或把 IPA 交给侧载工具签名。

构建阶段脚本 `ios/scripts/install-runtime.sh` 会打包内置游戏和许可证。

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

在装好当前版本和固件的设备上，这条命令用 Rust 运行时依次执行十五个场景。它核对设置导航、滚动和原版键盘，检查计算器的运算结果、备忘录的编辑、通讯录、邮件、相机、照片、Safari，以及从锁屏解锁、打开应用和按 Home 返回。游戏场景需要已导入一款游戏。内置 BuzzBee 要达到每秒 30 帧并飞过五根柱子。

Rust 检查器按次采集状态、关键画面和来宾日志，默认保存到 `build/ios-device-check/`。可以指定场景单独运行，例如 `ios/scripts/device-check.sh <UDID> build/device-settings settings settings-scroll`。测试包使用其他 Bundle Identifier 时，通过 `IOS_BUNDLE_ID` 指定。相机场景需要系统相机许可。

在 Mac 上运行 `make notes-smoke FIRMWARE_ROOT=/path/to/10A403/mount` 可检查原版备忘录的持久化。测试在原版键盘输入 Hi，核对 `notes.sqlite` 的标题和正文，再用同一个来宾数据卷重开应用。

## 自动化环境变量

| 变量 | 作用 |
| --- | --- |
| `PQ_FIRMWARE_ROOT` | 直接指定已解包的固件目录 |
| `PQ_AUTOIMPORT` | 缺少固件时导入「文稿」里的第一个归档 |
| `PQ_AUTORUN` | 自动打开 `home`、`settings`、`safari`、`photos`、`buzzbee`、`app` 或 `system:<应用标识>` |
| `PQ_APP` | 测试用应用的绝对路径，或相对于「文稿」的路径 |
| `PQ_URL` | 给 Safari 指定初始 HTTP 或 HTTPS 地址 |
| `PQ_AUTOPLAY=buzzbee` | 让 BuzzBee 自动飞行 |
| `PQ_SCRIPT` | 用来宾坐标执行输入，例如 `wait-frame:60;tap:87,366,500;capture:settings`，其中 `500` 是按住的毫秒数 |
| `PQ_CAPTURE` | 将状态、截图和来宾日志写到「文稿／Diagnostics」 |

```sh
ios/scripts/device-run.sh <UDID> 45 build/device-settings PQ_AUTORUN=settings \
  'PQ_SCRIPT=wait:30;tap:150,360'
```

## 主屏

启动后先显示原版锁屏。滑动解锁，从图标打开应用，再用圆形 Home 键回到主屏。第二页可以打开 BuzzBee 和导入的应用，列表变化后会刷新来宾的 LaunchServices 缓存。

Rust 会话把触摸交给前台来宾。齿轮菜单里的「设置」、Safari 和「照片」共用当前主屏会话，返回时保留解锁状态和所在页。宿主退到后台时暂停渲染，回到前台后继续。退出宿主后再次启动会重新启动 SpringBoard。 [真机性能记录](compatibility.md#portquarry-023-性能复测)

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

旧版运行时和早期实测记录见 [移除前的源码与文档](https://github.com/atomsprout/portquarry/tree/5ea6006/docs)。
