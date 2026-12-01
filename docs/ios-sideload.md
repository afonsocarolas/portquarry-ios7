# 在 iPhone 上安装（侧载）

PortQuarry 不在 App Store 上架，发布的 IPA 没有签名。安装它需要用你自己的 Apple ID 给它签名，这个过程通常叫侧载。免费的 Apple ID 就可以。

需要：arm64 的 iPhone 或 iPad，iOS 17 或更新；一个 Apple ID；一台 Mac 或 Windows 电脑和数据线。

## 下载哪个文件

打开 [GitHub Releases](https://github.com/atomsprout/portquarry/releases)，选好版本后展开 **Assets**，下载 `PortQuarry-<版本>-iOS-arm64-unsigned.ipa`。安装后，应用会从 Apple 的服务器下载 iPhone 4 的 iOS 6.0 固件并在手机上解包。

## 方法一：Sideloadly

适合第一次侧载的人，Mac 和 Windows 都能用。

1. 从 [sideloadly.io](https://sideloadly.io) 下载并安装 Sideloadly。
2. 用数据线连接 iPhone，在手机上点「信任此电脑」。
3. 把 IPA 拖进 Sideloadly 窗口，填入 Apple ID，点 `Start`。第一次会要求输入密码和验证码。
4. 完成后按下面的「第一次打开之前」操作。

## 方法二：AltStore 或 SideStore

适合想在手机上自己续签的人。

1. 按 [altstore.io](https://altstore.io) 的说明在电脑上安装 AltServer，再用它把 AltStore 装到手机上。SideStore（[sidestore.io](https://sidestore.io)）装好后不再需要电脑。
2. 添加 PortQuarry 的安装源：在 `Sources` 页点 `+`，填入 `https://atomsprout.com/portquarry/altstore.json`，然后在源里点 `PortQuarry` 安装。以后有新版本会在这里提示更新。
3. 也可以不用安装源：把 IPA 传到手机，在 `My Apps` 页点左上角的 `+`，选择这个 IPA。
4. 应用会在 7 天后过期，过期前在 AltStore 里点 `Refresh All` 续签。

## 方法三：Xcode

适合已经装了 Xcode 的开发者。

```sh
rustup target add aarch64-apple-ios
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

1. 打开应用，第一次看到的是欢迎页，上面列出接下来的三步。点 `Download iOS 6.0`。下载 930 MB，建议连 Wi-Fi；可以点 `Pause` 暂停，下次从断点继续。
2. 下载完成后应用会校验文件、解密系统镜像并解包，iPhone 14 上实测不到一分钟。完成后安装包自动删除，系统占用约 1 GB。整个过程中需要约 3.2 GB 可用空间。
3. 解包完成后应用直接进入原版锁屏，滑动解锁后就是 iOS 6 的主屏；按屏幕下方的圆形按钮相当于 Home 键。第一次进入时屏幕下方提示 `Slide to unlock.`，解锁后不再出现。以后每次打开应用也是直接到这里。
4. **玩游戏**：应用自带原创小游戏 BuzzBee，在主屏第二页，点屏幕让蜜蜂从蜂巢柱子之间飞过去。**添加别的游戏**：点右上角的齿轮打开设置页，在 `Your apps` 里点 `Add App…`，选择一个未加密、面向 iOS 6 或更早系统的 `.ipa`。在这个列表里点它可以单独启动，向左滑可以移除；下次进入主屏时它也会出现在主屏第二页。
5. **下次打开**：离开应用十秒以上，它会把主屏的状态存下来；下次打开时直接回到主屏，不用再等十几秒的启动。来宾里当时开着的应用不会保留。iOS 在后台清掉这份状态时，下次照常从锁屏启动。
6. 设置页的 `Open one app by itself` 可以不经过主屏，单独打开「设置」、Safari 或「照片」，启动更快；`Home Screen` 回到锁屏重新开始。

解密需要这份固件的根文件系统密钥。应用会向公开的密钥索引 `api.ipsw.me` 查询；查不到时会显示输入框，可以手动粘贴 iPhone3,1 10A403 的 RootFileSystem 密钥（72 个十六进制字符）。

想自己下载固件时，欢迎页的大按钮下面有三个小按钮：`Copy Link` 复制 Apple 的下载地址，`Safari` 在 Safari 里打开它（Safari 问是否下载时点「下载」，文件存进「文件」App 的「下载」文件夹），`Choose File` 选择下载好的文件，应用就从它解包。设置页的 Firmware 里也有 `Copy Link`、`Open in Safari` 和 `Choose a Firmware File…`。在电脑上下载 [iPhone3,1_6.0_10A403_Restore.ipsw](https://secure-appldnld.apple.com/iOS6/Restore/041-7175.20120919.wvv7Y/iPhone3,1_6.0_10A403_Restore.ipsw) 也一样：传到手机的「文件」里再选择它，或者放进应用在「文件」App 或 Finder 文件共享里的文件夹，应用里会出现 `Install from …` 按钮。`.ipa` 放进其中的 `Apps` 文件夹。

## 设置和问题反馈

应用打开后直接是 iOS 6 的画面，其余的东西都在右上角的齿轮里：

| 项目 | 说明 |
| --- | --- |
| iOS 6 | `Home Screen`：从锁屏重新开始 |
| Open one app by itself | 不经过主屏，单独打开「设置」、Safari 或「照片」 |
| Your apps | 添加、启动、移除自己的 `.ipa` |
| Options | Safari 的起始地址、来宾联网、游戏声音 |
| Firmware | 固件状态；更换固件 |
| Report a Problem… | 在浏览器里打开一个新的 GitHub issue，正文里已经填好应用版本、系统版本、设备型号、内存、温度状态和固件是否装好；上一次运行失败时还带上失败信息。提交之前什么都不会发出，需要 GitHub 账号 |
| Discord、Telegram | 提问、随手反馈、看新版本消息 |

- GitHub issues : https://github.com/atomsprout/portquarry/issues
- Discord : https://discord.gg/eGzEaP6TzR
- Telegram : https://t.me/atomsprout

## 更新提示

应用打开时会读取项目网站上的安装源文件 `https://atomsprout.com/portquarry/altstore.json`，其中的版本比本机新时，设置页最下面的 About 里多出一行 `Version x.y.z is out`，点它打开最新的发布页。它不弹窗，也不出现在别处。这个请求只是下载一个公开文件，不带任何设备信息；没有网络时不提示，也不影响使用。

更新的装法和第一次一样：下载新的 IPA，再签名安装。只要 Bundle Identifier 不变，固件和已添加的应用都会保留。用 AltStore 或 SideStore 的安装源装的，在它们里面直接更新。

## 常见问题

| 现象 | 处理 |
| --- | --- |
| 点开应用提示「不受信任的开发者」 | 按「第一次打开之前」的第 2 步信任签名 |
| 点开应用没有反应或提示需要开发者模式 | 按第 1 步打开开发者模式并重启 |
| 应用突然打不开 | 免费签名过了 7 天，重新签名安装 |
| 下载固件时提示没有网络 | 设置 → 无线局域网（或蜂窝网络）→ 使用无线局域网与蜂窝网络的 App，允许 PortQuarry |
| 提示空间不足 | 下载和解包期间需要约 3.2 GB，完成后只占约 1 GB |
| 提示固件与校验值不符 | 下载的文件已损坏，应用会删除它，再点一次下载 |
| Safari 显示未连接互联网 | 检查手机是否联网，以及是否允许 PortQuarry 使用无线数据 |

我们在一台 iPhone 14（iOS 17.3.1）和一台 iPhone 17 Pro（iOS 27.0.1）上用 Xcode 的开发描述文件验证过安装；Sideloadly、AltStore、SideStore 和 TrollStore 的步骤来自各工具的公开说明，没有逐一实测。应用内下载的完整流程在模拟器和这台 iPhone 上都验证过：一份全新安装的应用在允许使用无线数据之后，自己从苹果下载固件、查到密钥、解包并打开「设置」，前后约一分钟（无线局域网）。第一次启动时系统会询问是否允许使用无线数据，在回答之前下载会报「未联网」，允许后再点一次下载即可。「把 IPSW 放进应用文件夹再安装」和断网时的提示也验证过。
