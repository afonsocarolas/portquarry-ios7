# 在 iPhone 上安装（侧载）

PortQuarry 不在 App Store 上架，发布的 IPA 没有签名。安装它需要用你自己的 Apple ID 给它签名，这个过程通常叫侧载。免费的 Apple ID 就可以。

需要：arm64 的 iPhone 或 iPad，iOS 16 或更新；一个 Apple ID；一台 Mac 或 Windows 电脑和数据线。

## 选哪个包

| 文件 | 说明 |
| --- | --- |
| `PortQuarry-<版本>-iOS-arm64-unsigned-with-ios6.ipa` | 内置 iOS 6 系统，约 748 MB。装好后第一次打开会自动解包，约 50 秒 |
| `PortQuarry-<版本>-iOS-arm64-unsigned.ipa` | 约 11 MB，不含系统，装好后要自己选择固件归档 |

## 方法一：Sideloadly

适合第一次侧载的人，Mac 和 Windows 都能用。

1. 从 [sideloadly.io](https://sideloadly.io) 下载并安装 Sideloadly。
2. 用数据线连接 iPhone，在手机上点「信任此电脑」。
3. 把 IPA 拖进 Sideloadly 窗口，填入 Apple ID，点 `Start`。第一次会要求输入密码和验证码。
4. 完成后按下面的「第一次打开之前」操作。

## 方法二：AltStore 或 SideStore

适合想在手机上自己续签的人。

1. 按 [altstore.io](https://altstore.io) 的说明在电脑上安装 AltServer，再用它把 AltStore 装到手机上。SideStore（[sidestore.io](https://sidestore.io)）装好后不再需要电脑。
2. 把 IPA 传到手机，例如用隔空投送或「文件」App。
3. 打开 AltStore，在 `My Apps` 页点左上角的 `+`，选择这个 IPA。
4. 应用会在 7 天后过期，过期前在 AltStore 里点 `Refresh All` 续签。

## 方法三：Xcode

适合已经装了 Xcode 的开发者。

```sh
rustup target add aarch64-apple-ios
make ios-python
cd ios && xcodegen generate && open PortQuarry.xcodeproj
```

在目标的 `Signing & Capabilities` 里选择自己的团队，把 Bundle Identifier 改成自己的，然后运行到设备。本机已有覆盖该设备的开发描述文件时，也可以不打开 Xcode：

```sh
ios/scripts/install-device.sh <设备 UDID> /path/to/profile.mobileprovision
```

## 方法四：TrollStore

设备和系统版本受 [TrollStore](https://github.com/opa334/TrollStore) 支持时，可以直接安装未签名的 IPA，不会过期。是否支持以它的说明为准。

## 第一次打开之前

1. **打开开发者模式**：设置 → 隐私与安全性 → 开发者模式，打开后按提示重启。这个开关在装过一个侧载应用之后才会出现。
2. **信任签名**：设置 → 通用 → VPN 与设备管理，点你的 Apple ID，再点「信任」。

## 免费 Apple ID 的限制

| 限制 | 说明 |
| --- | --- |
| 7 天过期 | 过期后应用打不开，重新签名安装即可。只要 Bundle Identifier 不变，数据会保留 |
| 同时 3 个侧载应用 | 超过时需要先移除一个 |
| 每 7 天 10 个 App ID | 频繁更换 Bundle Identifier 会用完额度 |

付费的开发者账号签名有效期是一年，没有后两项限制。

## 装好之后

- **内置系统的包**：打开后显示 `Preparing iOS 6.0`，等进度条走完。解包只做一次，之后直接可用。设备上总共占用约 2.4 GB。
- **不含系统的包**：点 `Choose Firmware Archive…`，选择用 `tools/pack-ios-firmware.py` 打好的归档。做法见 [iOS 应用](ios-app.md#提供固件和应用)。
- **添加游戏**：点 `Add App…`，选择一个未加密、面向 iOS 6 或更早系统的 `.ipa`。在列表里向左滑可以移除。
- 应用的文件夹也出现在「文件」App 的「我的 iPhone」下，以及 Finder 的文件共享里。放进去的固件归档会出现在列表中，`.ipa` 放进其中的 `Apps` 文件夹。

## 常见问题

| 现象 | 处理 |
| --- | --- |
| 点开应用提示「不受信任的开发者」 | 按「第一次打开之前」的第 2 步信任签名 |
| 点开应用没有反应或提示需要开发者模式 | 按第 1 步打开开发者模式并重启 |
| 应用突然打不开 | 免费签名过了 7 天，重新签名安装 |
| 内置系统的包安装很慢或失败 | 748 MB 的包签名和传输需要几分钟；空间不足时先腾出约 3 GB |
| Safari 显示未连接互联网 | 检查手机是否联网，以及是否允许 PortQuarry 使用无线数据 |

我们只在一台 iPhone 14（iOS 17.3.1）上用 Xcode 的开发描述文件验证过安装；Sideloadly、AltStore、SideStore 和 TrollStore 的步骤来自各工具的公开说明，没有逐一实测。
