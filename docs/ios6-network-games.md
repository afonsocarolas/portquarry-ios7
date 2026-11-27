# iOS 6 联网与游戏实测

使用 iPhone 4 GSM 原版固件 6.0（10A403）。以下命令都在 PortQuarry 仓库运行。

## 联网

```sh
make settings-simulator FIRMWARE_ROOT=/path/to/10A403/mount NETWORK=1
make settings-wifi-smoke FIRMWARE_ROOT=/path/to/10A403/mount
```

原版「设置」的 Wi-Fi 开关实测开启、关闭、恢复开启。`NETWORK=1` 授权当前来宾使用 Mac 的网络，新启动的授权会话默认开启。关闭开关会断开来宾路由使用的 TCP、UDP 和 DNS 套接字。Wi-Fi 状态属于当前来宾会话，独立启动的应用有自己的网络授权和状态。物理 Wi-Fi 选网尚未实现。

使用 Apple 2012 年的 SimpleURLConnections 示例，在 10A403 中用原版 NSURLConnection 从公网下载并显示图片。固件内置根证书用于验证连接。用相同固件的 Security.framework 检查了有效证书、不可信 CA 和主机名不匹配三种情形。 [Apple 原始示例](https://developer.apple.com/library/archive/samplecode/SimpleURLConnections/Introduction/Intro.html)

原版 Safari 可通过 macOS 启动器或 `window.py --system-app com.apple.mobilesafari --network --open-url URL` 打开。已实测载入公网 `https://example.com/`。在本地 HTTP 和 HTTPS 测试页中已验证原版 WebKit 执行 JavaScript、滚动和链接跳转。其他公网网站的兼容性仍需逐站验证。

构建该示例并启动后，按窗口内的 Get 即可复跑公网取图。

```sh
mkdir -p build
tools/build-urlconnect.sh build/URLConnect-iOS6.app
uv run --script window.py --root /path/to/10A403/mount --frame build/ios6-https.png \
  --run-app build/URLConnect-iOS6.app --network --guest-arg=-GetURLText \
  --guest-arg=https://www.google.com/images/branding/googlelogo/1x/googlelogo_color_272x92dp.png
```

## 游戏

| 游戏 | iOS 6.0 结果 |
| --- | --- |
| Lights Off（2008，作者公开原版移植源码） | 构建 ARMv7 应用，用两次实际触摸解开第一关并进入第二关。 [作者发布页](https://furbo.org/2008/09/19/lights-off/) |
| iNetHack 1.3（2009，上游源码重建） | 完成角色选择，进入地牢并移动。用原版 `NETHACKOPTIONS=!legacy` 跳过不可见的开场弹窗后，实测 `T:1` 推进至 `T:3`。 [历史上游源码](https://github.com/dirkz/iNetHack/tree/b4b99f22c7cd65315b3d88df8748996e21382f48) |
| Touch & Go 1.1（2009，发布商授权存档） | 启用 `--host-gles1` 后可点按新游戏、进入第 1 关并暂停。`--host-openal` 播放原版游戏音效，`--host-audioqueue` 播放和循环原版 MP3 背景音乐。已验证实际播放时钟和原版 ARM 回调。 [授权存档](https://touchhle.org/app-archive/) |
| Flappy Bird 1.2（董阮原版） | 苹果历史页面确认最低要求 iOS 6.0。作者确认下架后未重发原版。当前缺少可验证来源、可导入的原版 iOS 安装包，运行与可玩性均未验证。 [苹果 App Store 历史页面](https://web.archive.org/web/20140208222610/https://itunes.apple.com/us/app/flappy-bird/id642099621?mt=8) · [发行方说明](https://dotgears.com/faq.html) |

Flappy Bird 的最低版本符合 10A403。拿到原版安装包后，先确认设备版 ARMv6／ARMv7 可执行文件可读取，再用 `Local App` 验证菜单、点击起飞、计分、碰撞后重开和音效。PortQuarry 无法载入仍有 App Store 加密的可执行文件。

```sh
mkdir -p build
tools/build-lights-off.py /path/to/iPhoneOS5.0.sdk build/LightsOffTouch.app
make app-simulator FIRMWARE_ROOT=/path/to/10A403/mount APP=build/LightsOffTouch.app

tools/build-inethack.py /path/to/iPhoneOS5.0.sdk build/iNetHack.app
uv run --script window.py --root /path/to/10A403/mount --frame build/ios6-inethack.png \
  --run-app build/iNetHack.app --guest-env='NETHACKOPTIONS=!legacy'

uv run --script window.py --root /path/to/10A403/mount --frame build/ios6-touch-and-go.png \
  --run-app /path/to/TouchAndGo.ipa --host-gles1 --host-openal --host-audioqueue
make firmware-gles1-test FIRMWARE_ROOT=/path/to/10A403/mount
make firmware-openal-test FIRMWARE_ROOT=/path/to/10A403/mount
make firmware-audioqueue-test FIRMWARE_ROOT=/path/to/10A403/mount
```

Flypaper 名称有歧义。Andrea Pace 的 2011 年版是让苍蝇躲障碍的游戏。LU3G 的纸飞机版《FlyPaper! Throw! Fly! Win!》是 2014 年作品，最低要求 iOS 6.1。此次没有找到可验证来源的合适安装包，未实测这两款。 [2011 年版同期报道](https://www.iphoneitalia.com/254981/flypaper-un-simpatico-gioco-gratuito-per-iphone-ed-ipod-touch) · [纸飞机版作者资料](https://it.linkedin.com/in/giordano-vinci-63817970) · [LU3G 演示](https://vimeo.com/84308549)

## iOS 6 已知缺口

| 功能 | 当前边界 |
| --- | --- |
| 锁屏、主屏和应用切换 | 可单独启动并显示带原版图标和 Dock 的主屏。冷启动自然进入锁屏、滑动解锁、点按主屏图标启动应用的连续流程尚未验收。 |
| 照片、相机和墙纸 | 原版「照片」通过了虚拟图库权限预检，后续的原版图库初始化仍在适配。「相机」拍摄和「亮度与墙纸」面板尚不可用。 [设置实测](ios6-settings.md) |
| 网络与服务 | Safari 已加载公网 HTTPS。使用新 TLS、证书或 WebKit 特性的网页需逐站验证。真实 Wi-Fi 选网、蓝牙、蜂窝及 Bonjour 尚未实现。 [来宾联网](../README.md#来宾联网) |
| 系统设置和在线服务 | 通知列表、自动锁定、邮件账户仍缺相应服务。VPN 连接、软件更新和密码锁定仅验证到各自的页面或初始化。App Store 下载和 Game Center 登录未验收。 [设置实测](ios6-settings.md) |
| 游戏存档和设置保留 | 来宾写入和导入应用的数据使用临时容器，退出后清理。游戏存档和设置目前无法跨次启动保留。 |
| 安装和分发 | Apple Silicon DMG 可在本机挂载并安装，仍需 Apple 公证、Gatekeeper 和另一台 Mac 上的首次启动验收。 [安装包说明](macos-install.md) |
