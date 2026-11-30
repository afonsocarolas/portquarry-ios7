# PortQuarry

[English](README.md) · **简体中文**

在现代 iPhone、iPad 和 Android 手机上运行原版 iPhone 4 的 iOS 6.0 用户态。滑动解锁，从 SpringBoard 主屏打开应用，或玩一局随安装包附带的原创 iOS 6 游戏 [BuzzBee](games/buzzbee/README.md)。两个平台共用 Rust ARMv7 解释器和 Darwin 兼容层。

[项目网站](https://atomsprout.com/portquarry/) · [YouTube 演示](https://youtube.com/shorts/G2QIQL0eIkU) · [报告问题](https://github.com/atomsprout/portquarry/issues)

## 下载

| iPhone 和 iPad | Android |
| --- | --- |
| **[下载 iOS IPA](https://github.com/atomsprout/portquarry/releases/download/v0.2.5/PortQuarry-0.2.5-iOS-arm64-unsigned.ipa)** | **[下载 Android APK](https://github.com/atomsprout/portquarry/releases/download/v0.2.5/PortQuarry-0.2.5-Android-arm64.apk)** |
| iOS 或 iPadOS 17 及以上。IPA 需签名后侧载。 | Android 7 及以上的 arm64 设备。打开已签名的 APK 即可安装。 |
| [iOS 安装步骤](#iphone-和-ipad-安装步骤) | [Android 安装步骤](#android-安装步骤) |

[0.2.5 发布说明与校验值](https://github.com/atomsprout/portquarry/releases/tag/v0.2.5) · [所有版本](https://github.com/atomsprout/portquarry/releases)

### iPhone 和 iPad 安装步骤

下载 IPA，用 [Sideloadly](https://sideloadly.io/)、[AltStore](https://altstore.io/) 或 [SideStore](https://sidestore.io/) 签名并侧载。根据工具提示在设备上打开开发者模式或信任签名。详见 [iOS 安装指南](docs/ios-sideload.md)。

### Android 安装步骤

在手机上下载 APK 并打开。若 Android 提示授权，请允许打开该文件的浏览器或文件管理器安装应用。

### 首次启动

1. 打开 PortQuarry，点 **Download iOS 6.0**。应用从 Apple 下载 iPhone 4 GSM 的 **10A403** 固件并在本机解包。下载约 930 MB，安装时请预留约 3.2 GB。
2. 已经下载过固件的话，点 **Choose File** 选取 IPSW 或支持的 PortQuarry 固件归档。也可以点 **Copy Link** 复制链接，或用 iOS 上的 **Safari**、Android 上的 **Open in Browser** 打开同一个 [Apple 下载地址](https://secure-appldnld.apple.com/iOS6/Restore/041-7175.20120919.wvv7Y/iPhone3,1_6.0_10A403_Restore.ipsw)。
3. 滑动解锁，点主屏图标打开应用，按圆形 Home 键返回。主屏向左翻一页就能找到 BuzzBee。齿轮菜单里是 PortQuarry 自己的设置和应用快捷入口。

公开发布的 IPA 和 APK 不含 Apple 固件。归档格式见[固件导入指南](docs/ios-app.md#提供固件和应用)。

## 现在能做什么

<p align="center">
  <img src="docs/ios-device-home.png" width="190" alt="在 iPhone 14 上通过 PortQuarry 显示的原版 iOS 6 主屏">
  <img src="docs/ios-device-settings.png" width="190" alt="PortQuarry 中运行的原版 iOS 6 设置">
</p>

iPhone 14 和 Pixel 6 都已实测解锁、主屏操作、设置和 BuzzBee。0.2.2 另测了 24 个原版应用，两台手机都能从主屏打开这 24 个应用。每个应用能用到哪一步，见[兼容性清单](docs/compatibility.md)。

两台真机的 Safari 都打开过 `example.com`。可以从齿轮菜单打开 **Safari**，也可以启用 **Guest network access**、重启来宾后，从主屏 Safari 图标上网。iOS 6 的 WebKit 对现代网页兼容有限，部分 Apple 服务、音频和相机功能也还有缺口。

[YouTube 演示](https://youtube.com/shorts/G2QIQL0eIkU) 用 iPhone 17 Pro 录制，展示了 PortQuarry 0.1.0 的固件安装、锁屏、设置、备忘录、计算器和 BuzzBee。

## 性能实测

以下是真机上原版「设置」和 Home 键的耗时。两台手机均使用 10A403 固件，单位为秒。

| 设备 | 操作 | 0.2.4 | 0.2.5 |
| --- | --- | ---: | ---: |
| Pixel 6 | 点「设置」→ 显示首帧 | 4.66 | 4.70 |
| Pixel 6 | 点「设置」，再点「通用」→ 显示「通用」 | 10.37 | 8.94 |
| Pixel 6 | 在「设置」按 Home → 显示主屏图标 | 1.85 | 2.39 |
| iPhone 14 | 点「设置」→ 显示首帧 | 2.52 | 2.03 |
| iPhone 14 | 点「设置」，再点「通用」→ 显示「通用」 | 5.35 | 4.36 |
| iPhone 14 | 在「设置」按 Home → 显示主屏图标 | 0.97 | 1.01 |

0.2.5 加快了 CoreGraphics 的两条位图绘制路径，也跳过了「设置」忙碌时的部分中间抓帧。两台真机进入「通用」都更快了。Pixel 6 的「设置」首帧仍约需 4.7 秒。按 Home 后，PortQuarry 会等 SpringBoard 能接收点击再显示图标，Pixel 6 上约晚半秒。

Pixel 6 每版取三次中位数，包含截图采集耗时。iPhone 14 每版取两次中位数，按来宾画面计时。另一次单独的首次安装验证中，Pixel 6 通过 Wi-Fi 使用正式 0.2.5 APK，从点 **Download iOS 6.0** 到出现锁屏约两分钟。[计时方法与历史数据](docs/compatibility.md#portquarry-025)

## 架构

iOS 的 SwiftUI 宿主和 Android 宿主共用同一套 Rust 会话。运行时从固件加载原版 Mach-O 可执行文件，解释执行 ARMv7 指令，并处理它们调用的 Darwin 接口。发布包的运行时无需 JIT 或 Python。

```mermaid
flowchart TB
    ios["iOS 宿主 · SwiftUI"] --> mobile["共用 Rust 会话 · mobile/"]
    android["Android 宿主 · Java"] --> mobile
    mobile --> runtime["Mach-O 加载器和 Darwin 服务 · runtime/"]
    runtime <--> cpu["ARMv7 解释器 · cpu/"]
    firmware["只读 iPhone 4 固件<br/>dyld、SpringBoard、UIKit 和应用"] --> runtime
    runtime <--> data["可写来宾数据卷"]
```

Darwin 运行时把宿主触摸事件交给前台来宾进程。原版框架绘制界面，Rust 会话把更新后的画面交给宿主显示。

```mermaid
sequenceDiagram
    participant Host as 移动端宿主
    participant Session as Rust 会话
    participant Runtime as Darwin 运行时
    participant Guest as iOS 6 来宾
    Host->>Session: 转发触摸事件
    Session->>Runtime: 将事件入队
    Runtime->>Guest: 传递触摸事件
    Guest-->>Runtime: 更新画面
    Runtime-->>Session: 返回新帧
    Session-->>Host: 交给宿主显示
```

[解释器内部实现](docs/interpreter.md) · [移动端宿主与固件](docs/ios-app.md)

## 构建和测试

| 命令 | 依赖与产物 |
| --- | --- |
| `make ios-ipa` | 需要 macOS、Xcode、XcodeGen 和 Rust 目标 `aarch64-apple-ios`。生成未签名的 IPA。 |
| `make android-apk` | 需要 JDK、Android SDK Platform 36、Build Tools 36.0.0、NDK 28.1.13356709 和 Rust 目标 `aarch64-linux-android`。默认用测试密钥签名。 |
| `make test` | 在装有 Xcode 的 macOS 上构建 ARM 来宾测试程序并运行 Rust 测试。只测解释器可运行 `make cpu-test`。 |

Android 正式包使用发布密钥签名。在 Linux 上构建 Android 时，用 `PQ_BUZZBEE_IPA` 指向同一份源码在 macOS 上构建的 BuzzBee IPA。

固件已解包时，可在 macOS 上运行来宾冒烟测试。

```sh
make firmware-ios6-smoke FIRMWARE_ROOT=/path/to/10A403/mount
```

[构建与真机测试指南](docs/ios-app.md#构建)列出了移动端构建和真机测试命令。

## 参与项目

提交 [GitHub issue](https://github.com/atomsprout/portquarry/issues) 时，请附上 PortQuarry 版本、手机型号、宿主系统版本和复现步骤。齿轮菜单的 **Report a Problem** 会自动填入设备和版本信息。也可以在 [Discord](https://discord.gg/eGzEaP6TzR) 或 [Telegram](https://t.me/atomsprout) 交流。

## 许可证

PortQuarry 和 BuzzBee 采用 [Apache 2.0](LICENSE) 许可。随包分发的依赖见[第三方声明](THIRD-PARTY-NOTICES.txt)。
