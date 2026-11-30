# PortQuarry

[English](README.md) · **简体中文**

PortQuarry 在现代 iPhone、iPad 和 Android 手机上运行原版 iPhone 4 的 iOS 6.0 用户态程序。两端共用 Rust 运行时，解释执行 ARMv7 指令，并提供原版 SpringBoard、UIKit 和系统应用使用的 Darwin 接口。两个安装包都内置原创 iOS 6 游戏 [BuzzBee](games/buzzbee/README.md)。

## 下载

| iPhone 和 iPad | Android |
| --- | --- |
| **[下载 iOS IPA](https://github.com/atomsprout/portquarry/releases/download/v0.2.2/PortQuarry-0.2.2-iOS-arm64-unsigned.ipa)** | **[下载 Android APK](https://github.com/atomsprout/portquarry/releases/download/v0.2.2/PortQuarry-0.2.2-Android-arm64.apk)** |
| 支持 arm64 设备上的 iOS 17 及以上系统。侧载前需签名。 | 支持 arm64 设备上的 Android 7 及以上系统。下载后打开已签名的 APK 安装。 |
| [iOS 安装步骤](#iphone-和-ipad-安装步骤) | [Android 安装步骤](#android-安装步骤) |

[发布说明与校验值](https://github.com/atomsprout/portquarry/releases/tag/v0.2.2) · [所有版本](https://github.com/atomsprout/portquarry/releases) · [项目网站](https://atomsprout.com/portquarry/)

### iPhone 和 iPad 安装步骤

1. 下载上面的 IPA，用 [Sideloadly](https://sideloadly.io/)、[AltStore](https://altstore.io/) 或 [SideStore](https://sidestore.io/) 签名并侧载。根据工具提示开启开发者模式或信任签名。
2. 打开 PortQuarry，点 **Download iOS 6.0**，就能从 Apple 下载并安装 iPhone 4 固件。也可以点 **Copy Link** 复制下载地址，在 Safari 中打开链接，或用 **Choose File** 选取已复制到设备上的固件。
3. 滑动解锁，点主屏图标打开应用，按圆形 Home 键返回。向左翻页可以找到 BuzzBee。

[完整 iOS 安装指南](docs/ios-sideload.md)

### Android 安装步骤

1. 在手机上下载 APK 并打开。若 Android 提示授权，请允许打开该文件的浏览器或文件管理器安装应用。
2. 打开 PortQuarry，点 **Download iOS 6.0**，就能从 Apple 下载并安装 iPhone 4 固件。**Copy Link** 可复制同一个下载地址，**Open in Browser** 可在浏览器打开。用 **Choose File** 可导入已复制到手机的 iPhone 4 GSM **iOS 6.0（10A403）** IPSW 或 PortQuarry 固件归档。
3. 滑动解锁，点图标打开应用，按圆形 Home 键返回主屏。向左翻页可以找到 BuzzBee。右上角的齿轮打开 PortQuarry 设置。

[从 Apple 下载 IPSW](https://secure-appldnld.apple.com/iOS6/Restore/041-7175.20120919.wvv7Y/iPhone3,1_6.0_10A403_Restore.ipsw) · [固件密钥资料](https://theapplewiki.com/wiki/Keys:Sundance_10A403_%28iPhone3,1%29) · [固件导入与打包](docs/ios-app.md#提供固件和应用)

固件需单独获取。下载和解包时建议预留约 3.2 GB。 [兼容性清单](docs/compatibility.md)

两端都可以从齿轮菜单打开原版 **Safari** 并访问网页。如果想从主屏图标打开 Safari 上网，在齿轮菜单打开 **Guest network access**，然后重启来宾系统。

## 视频演示

[YouTube 演示](https://youtube.com/shorts/G2QIQL0eIkU) 拍摄于 iPhone 17 Pro，展示了原版锁屏、设置、备忘录、计算器和 BuzzBee。视频使用的是 PortQuarry 0.1.0。

## 架构

```mermaid
flowchart TD
    IOS["iOS 宿主 · SwiftUI"] --> Mobile
    Android["Android 宿主 · Java 和 Android SDK"] --> Mobile
    Mobile["共用 Rust 移动会话<br/>固件导入、画面和触摸"] <--> Runtime
    Guest["原版 iOS 6 用户态<br/>dyld、SpringBoard、UIKit 和应用"] --> CPU
    CPU["Rust ARMv7 解释器 · cpu/"] <--> Runtime
    Runtime["Rust Darwin 兼容层 · runtime/<br/>BSD、Mach、线程和服务"] --> Volume["可写来宾数据卷"]
    Firmware["只读的 iPhone 4 固件"] --> Guest
```

解释器以无 JIT 的方式执行 ARM 和 Thumb-2 指令。来宾界面由固件自己的绘图代码绘制，PortQuarry 接入宿主触摸和相机帧，并把来宾写入保存在独立的数据卷中。 [解释器内部实现](docs/interpreter.md) · [iOS 宿主与固件](docs/ios-app.md)

## 兼容性与实测

- **iPhone 14** · 已验证解锁、打开设置并返回主屏、原版键盘、备忘录、拍照和 BuzzBee。另用 ARM 测试程序验证了 OpenAL 播放。
- **Pixel 6** · 已验证固件导入、锁屏、主屏左右翻页、两个设置入口、打开照片和 BuzzBee。
- 后续版本将补充 AudioQueue、主屏休眠恢复，以及 Android 相机胶卷登记。两个发布包使用 Rust。部分桌面工具、测试和可选 iOS 兼容构建仍使用 Python。 [已知兼容性缺口](docs/compatibility.md) · [iOS 迁移待办](docs/ios-app.md#下一版本待办)

## 从源码构建

```sh
make ios-ipa
make android-apk
make rust-settings-touch-smoke FIRMWARE_ROOT=/path/to/10A403/mount
make rust-buzzbee-smoke FIRMWARE_ROOT=/path/to/10A403/mount
```

构建 iOS 版需要 Xcode、XcodeGen 和 Rust 的 `aarch64-apple-ios` 目标。构建 Android 版需要 JDK、Android SDK Platform 36、Build Tools 36.0.0、NDK 28.1.13356709 和 Rust 的 `aarch64-linux-android` 目标。在 Linux 上构建时，用 `PQ_BUZZBEE_IPA` 指向同一版源码在 macOS 上构建的 BuzzBee。Android 开发包使用本地测试密钥签名。 [iOS 构建与真机检查](docs/ios-app.md#构建) · [报告问题](https://github.com/atomsprout/portquarry/issues)

PortQuarry 和 BuzzBee 使用 [Apache License 2.0](LICENSE)。 [第三方许可](THIRD-PARTY-NOTICES.txt)
