# iOS 6 联网与游戏实测

使用 iPhone 4 GSM 原版固件 6.0（10A403）。以下命令都在 PortQuarry 仓库运行。

## 联网

```sh
make settings-simulator FIRMWARE_ROOT=/path/to/10A403/mount NETWORK=1
make settings-wifi-smoke FIRMWARE_ROOT=/path/to/10A403/mount
make firmware-wifi-persistence-smoke FIRMWARE_ROOT=/path/to/10A403/mount
uv run --offline --script tests/check_settings_wifi_join.py \
  --root /path/to/10A403/mount --output build/ios6-wifi-join
```

原版「设置」的 Wi-Fi 开关实测开启、关闭、恢复开启。`NETWORK=1` 授权来宾使用 Mac 的网络，原版列表显示 `PortQuarry Host`；持久化设备首次启动时 Wi-Fi 默认开启，之后开关状态保存在设备数据目录中。关闭开关会移除虚拟网络行，断开来宾路由使用的 TCP、UDP 和 DNS 套接字；恢复后重新扫描并显示。独立启动的应用会读到同一设备目录中保存的状态。使用 `--experimental-configd` 时，点选 `PortQuarry Host` 后原版 `WiFiManager` 已能完成关联并在网络行显示原版勾选；同一进程内快速 OFF→ON 偶发忽略第二次触摸，因此这条增强路径暂未默认启用。虚拟网络代表 Mac 宿主路由；物理 Wi-Fi 选网尚未实现。 [连接状态排查](ios6-wifi-join-investigation.md)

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
| Touch & Go 1.1（2009，发布商授权存档） | 启用 `--host-gles` 后可点按新游戏、进入第 1 关并暂停。`--host-openal` 播放原版游戏音效，`--host-audioqueue` 播放和循环原版 MP3 背景音乐。已验证实际播放时钟和原版 ARM 回调。 [授权存档](https://touchhle.org/app-archive/) |
| Flappy Bird 1.2（董阮，第三方存档） | 已通过原版标题、起飞、Game Over 和重新开始的本地测试。测试副本中的 46 项签名资源与保留商店加密的存档逐字节相符。隔离测试卷中预置最高分 `7` 后，原版游戏第二次启动在 Game Over 画面显示 `BEST 7`，退出后的分数文件仍保留 `7`。在线榜单尚未验收。 [苹果 App Store 历史页面](https://web.archive.org/web/20140208222610/https://itunes.apple.com/us/app/flappy-bird/id642099621?mt=8) · [测试副本](https://archive.org/download/ios-ipa-collection/FlappyBird%201.2.ipa) |

Flappy Bird 使用 OpenGL ES 2 着色器、纹理帧缓冲和有索引绘制。`--host-gles` 把这些调用交给 macOS CGL，并向来宾的原版 `CADisplayLink` 发送虚拟显示同步通知。PortQuarry 无法载入仍有 App Store 加密的可执行文件。

```sh
mkdir -p build
tools/build-lights-off.py /path/to/iPhoneOS5.0.sdk build/LightsOffTouch.app
make app-simulator FIRMWARE_ROOT=/path/to/10A403/mount APP=build/LightsOffTouch.app

tools/build-inethack.py /path/to/iPhoneOS5.0.sdk build/iNetHack.app
uv run --script window.py --root /path/to/10A403/mount --frame build/ios6-inethack.png \
  --run-app build/iNetHack.app --guest-env='NETHACKOPTIONS=!legacy'

uv run --script window.py --root /path/to/10A403/mount --frame build/ios6-touch-and-go.png \
  --run-app /path/to/TouchAndGo.ipa --host-gles --host-openal --host-audioqueue
uv run --script tests/check_flappy_bird.py --root /path/to/10A403/mount \
  --app /path/to/FlappyBird.ipa --output build/ios6-flappy-test
make firmware-gles1-test FIRMWARE_ROOT=/path/to/10A403/mount
make firmware-gles2-test FIRMWARE_ROOT=/path/to/10A403/mount
make firmware-openal-test FIRMWARE_ROOT=/path/to/10A403/mount
make firmware-audioqueue-test FIRMWARE_ROOT=/path/to/10A403/mount
```

Flypaper 名称有歧义。Andrea Pace 的 2011 年版是让苍蝇躲障碍的游戏。LU3G 的纸飞机版《FlyPaper! Throw! Fly! Win!》是 2014 年作品，最低要求 iOS 6.1。此次没有找到可验证来源的合适安装包，未实测这两款。 [2011 年版同期报道](https://www.iphoneitalia.com/254981/flypaper-un-simpatico-gioco-gratuito-per-iphone-ed-ipod-touch) · [纸飞机版作者资料](https://it.linkedin.com/in/giordano-vinci-63817970) · [LU3G 演示](https://vimeo.com/84308549)

## iOS 6 已知缺口

| 功能 | 当前边界 |
| --- | --- |
| 主屏启动应用 | 原版锁屏可滑动解锁。已实测从主屏打开「设置」，按 Home 返回，再次打开时保留 Wi-Fi 页面；在此页面关闭 Wi-Fi 并退出主屏后，独立启动的「设置」从同一数据目录读到 OFF。原版 Safari 和「照片」均已从各自桌面图标打开并显示原版界面；从「设置」返回桌面再打开 Safari 时，前一个进程正常退出，共享设备目录仍保留 Wi-Fi OFF。主屏里的 Wi-Fi 合成点击改为点开关滑块中心、等待画面稳定后，安装包连续两次完整复测均观察到 MobileWiFi 关闭请求及重启后的 OFF；此前点击开关轨道并很快结束测试时结果不稳定。其他系统应用的主屏启动仍待逐项验证。 |
| 照片、相机和墙纸 | 独立启动的原版「照片」能打开新建相簿对话框，用原版键盘输入相簿名，并在隔离图库数据库中保存新相簿。使用持久化数据卷重启后，相簿列表显示保存的 `Q`；点入后显示原版空相簿画面。取消新建对话框后一次重开、输入和保存的严格测试在源码运行连续三次通过，DMG 内程序也通过一次；相簿重启后打开和安装包基础冒烟测试通过。窗口抓取现在等 UIKit 解除交互屏蔽，避免把无法操作的过渡画面显示给用户。原版「亮度与墙纸」面板、系统缩略图和单张预览已可操作；分别选择「设为锁定屏幕」和「设为主屏幕」后，持久化设备目录写出对应壁纸。运行中的原版 SpringBoard 已实测即时刷新锁屏与主屏背景。亮度滑块数值可保存，macOS 窗口会调暗模拟画面。预先把 JPEG 放入 DCIM 的隔离测试没有导入照片，仍需接通原版图库写入 API；其他相册操作与拍摄照片仍需验证。 [相册触摸排查](ios6-photos-cancel-investigation.md) · [照片导入测试](ios6-photo-import-investigation.md) · [设置实测](ios6-settings.md) |
| 网络与服务 | Safari 已加载公网 HTTPS。同一持久化设备目录中的 Wi-Fi OFF/ON 跨三次原版「设置」启动得到验证，恢复 ON 后原版 Safari 从该目录完成本地 HTTP 请求、JavaScript 执行和页面绘制。原版网络列表显示 `PortQuarry Host` 宿主路由，随 ON/OFF/ON 出现、消失和恢复。实验性 SystemConfiguration helper 下，点选后可完成关联并显示连接勾选，Safari 仍通过本地 HTTP、JavaScript 和绘制测试；同进程快速 OFF→ON 的触摸稳定性待修复。使用新 TLS、证书或 WebKit 特性的网页需逐站验证。真实 Wi-Fi 选网、蓝牙、蜂窝及 Bonjour 尚未实现。 [来宾联网](../README.md#来宾联网) |
| 系统设置和在线服务 | 通知列表、自动锁定、邮件账户仍缺相应服务。VPN 连接、软件更新和密码锁定仅验证到各自的页面或初始化。App Store 下载和 Game Center 登录未验收。 [设置实测](ios6-settings.md) |
| 游戏存档和设置保留 | 独立启动时可用 `--data-dir` 保留来宾应用容器。原版 Flappy Bird 两次运行均在同一容器写入 `Documents/score.dat` 和偏好文件；隔离测试卷预置的最高分 `7` 已验证跨次显示与落盘。启动器的独立模式及主屏拉起的应用默认保留数据；共享设备目录只允许一个应用写入，切换时前一个应用会先保存退出。SpringBoard 本身仍使用临时容器。 |
| 安装和分发 | Apple Silicon DMG 可在本机挂载并安装，仍需 Apple 公证、Gatekeeper 和另一台 Mac 上的首次启动验收。 [安装包说明](macos-install.md) |
