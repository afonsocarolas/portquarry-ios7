# PortQuarry

**English** · [简体中文](README.zh-CN.md)

PortQuarry runs the original iPhone 4 iOS 6.0 userland on modern iPhones, iPads, and Android phones. The same Rust runtime interprets ARMv7 code and provides the Darwin calls used by the original SpringBoard, UIKit, and system apps. Both mobile builds include [BuzzBee](games/buzzbee/README.md), an original game for iOS 6.

## Download

| iPhone and iPad | Android |
| --- | --- |
| **[Download iOS IPA](https://github.com/atomsprout/portquarry/releases/download/v0.2.2/PortQuarry-0.2.2-iOS-arm64-unsigned.ipa)** | **[Download Android APK](https://github.com/atomsprout/portquarry/releases/download/v0.2.2/PortQuarry-0.2.2-Android-arm64.apk)** |
| iOS 17 or later on arm64. Sign the IPA before sideloading. | Android 7 or later on arm64. Open the signed APK to install. |
| [iOS setup](#iphone-and-ipad-setup) | [Android setup](#android-setup) |

[Release notes and checksums](https://github.com/atomsprout/portquarry/releases/tag/v0.2.2) · [All versions](https://github.com/atomsprout/portquarry/releases) · [Project website](https://atomsprout.com/portquarry/)

### iPhone and iPad setup

1. Download the IPA above and sign and sideload it using [Sideloadly](https://sideloadly.io/), [AltStore](https://altstore.io/), or [SideStore](https://sidestore.io/). Follow the tool's prompts for Developer Mode and trust settings.
2. Open PortQuarry and tap **Download iOS 6.0** to fetch and install the iPhone 4 firmware from Apple. You can also **Copy Link**, open the link in Safari, or use **Choose File** to import firmware you copied to the device.
3. Slide to unlock and open an app from its icon. Tap the round Home button to return. Swipe left from the first Home page to find BuzzBee.

[Full iOS installation guide](docs/ios-sideload.md)

### Android setup

1. Download the APK on your phone and open it. If Android prompts you, allow installs from the browser or file manager opening it.
2. Open PortQuarry and tap **Download iOS 6.0** to fetch and install the iPhone 4 firmware from Apple. **Copy Link** and **Open in Browser** use the same download. Use **Choose File** to import the iPhone 4 GSM **iOS 6.0 (10A403)** IPSW or a PortQuarry firmware archive you copied to the device.
3. Slide to unlock, tap a stock app, and use the round Home button to return. Swipe left to find BuzzBee. The top-right gear opens PortQuarry Settings.

[Download the IPSW from Apple](https://secure-appldnld.apple.com/iOS6/Restore/041-7175.20120919.wvv7Y/iPhone3,1_6.0_10A403_Restore.ipsw) · [Firmware key reference](https://theapplewiki.com/wiki/Keys:Sundance_10A403_%28iPhone3,1%29) · [Firmware import and packing](docs/ios-app.md#提供固件和应用)

Firmware is separate from the IPA and APK. Leave about 3.2 GB free for the download and extraction. [Compatibility details](docs/compatibility.md)

On either platform, open the gear menu and choose **Safari** to load a web address in the original browser. To browse from the Home screen icon, enable **Guest network access** and restart the guest.

## Watch it run

The [YouTube demo](https://youtube.com/shorts/G2QIQL0eIkU) shows the original lock screen, Settings, Notes, Calculator, and BuzzBee on an iPhone 17 Pro. It was recorded with PortQuarry 0.1.0.

## Architecture

```mermaid
flowchart TD
    IOS["iOS host · SwiftUI"] --> Mobile
    Android["Android host · Java and Android SDK"] --> Mobile
    Mobile["Shared Rust mobile session<br/>Firmware import, frames and touch"] <--> Runtime
    Guest["Original iOS 6 userland<br/>dyld, SpringBoard, UIKit and apps"] --> CPU
    CPU["Rust ARMv7 interpreter · cpu/"] <--> Runtime
    Runtime["Rust Darwin compatibility · runtime/<br/>BSD, Mach, threads and services"] --> Volume["Writable guest data volume"]
    Firmware["Read-only iPhone 4 firmware"] --> Guest
```

The interpreter executes ARM and Thumb-2 instructions without a JIT. The firmware's own graphics code draws the guest UI. PortQuarry feeds host touch and camera data to the guest and keeps guest writes in a separate data volume. [Interpreter internals](docs/interpreter.md) · [iOS host and firmware](docs/ios-app.md)

## Compatibility and testing

- **iPhone 14** · Verified unlocking, opening Settings and returning Home, the original keyboard, Notes, Camera capture, and BuzzBee. A test program also verified OpenAL playback.
- **Pixel 6** · Verified firmware import, the lock screen, horizontal Home-screen swipes, both Settings entry points, Photos launch, and BuzzBee.
- AudioQueue, saved SpringBoard sessions, and Android Camera Roll indexing are planned for a later release. Both release packages use Rust. Some desktop tools, tests, and the opt-in iOS compatibility build still use Python. [Known compatibility gaps](docs/compatibility.md) · [iOS migration tasks](docs/ios-app.md#下一版本待办)

## Build from source

```sh
make ios-ipa
make android-apk
make rust-settings-touch-smoke FIRMWARE_ROOT=/path/to/10A403/mount
make rust-buzzbee-smoke FIRMWARE_ROOT=/path/to/10A403/mount
```

The iOS build requires Xcode, XcodeGen, and the Rust `aarch64-apple-ios` target. The Android build requires a JDK, Android SDK Platform 36, Build Tools 36.0.0, NDK 28.1.13356709, and the Rust `aarch64-linux-android` target. On Linux, set `PQ_BUZZBEE_IPA` to BuzzBee built from the same checkout on macOS. Local Android builds use a test signing key. [iOS build and device checks](docs/ios-app.md#构建) · [Report an issue](https://github.com/atomsprout/portquarry/issues)

PortQuarry and BuzzBee are available under [Apache License 2.0](LICENSE). [Third-party notices](THIRD-PARTY-NOTICES.txt)
