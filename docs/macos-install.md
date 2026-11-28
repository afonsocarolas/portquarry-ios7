# macOS 本地测试包

在配有 Apple Silicon 芯片、运行 macOS 13 或更新版本的 Mac 上，从磁盘映像安装到「应用程序」。`make macos-package` 生成供本机测试的临时签名包。Developer ID 签名包的构建方法见下文。

```sh
make macos-package
make macos-package-smoke
make macos-package-smoke IOS5_ROOT=/path/to/9A334/mount FIRMWARE_ROOT=/path/to/10A403/mount
```

构建需要 Xcode 命令行工具、`uv` 和网络访问。输出为 `build/dist/PortQuarry-0.2.0-macOS-arm64.dmg` 和配套 SHA-256 文件。测试会挂载磁盘映像，把 App 复制到临时「应用程序」目录，用空白主目录和系统 PATH 通过原生启动器运行 ARM 指令、AES 测试向量和 Tcl 运行检查。提供 9A334 后会验证原版 iOS 5「设置」及其状态栏。提供 10A403 后会另外验证 iOS 6「设置」、Safari、「照片」和主屏的 640 × 960 画面。两个固件参数也接受尚未挂载的根 DMG。画面和日志保存在 `build/macos-package-smoke/` 下的独立运行目录。

GitHub Actions 可以在独立的 Apple Silicon runner 运行构建和安装检查。仓库变量 `PORTQUARRY_PACKAGE_RUNNER` 指定该 runner，默认沿用现有的 `PORTQUARRY_RUNNER` 或 GitHub 托管的 `macos-26`。配置原版固件目录后，独立的原版固件任务会运行指定版本的完整测试。

## 打开来宾

1. 打开 DMG，把 `PortQuarry.app` 拖进「应用程序」，然后启动 App。
2. 选择 iPhone 4 GSM 的已挂载固件文件夹，或选择尚未挂载的根 DMG。也可用 `Prepare IPSW` 从自己下载的原版恢复包生成根 DMG。该入口需要对应的根文件系统 key。支持 9A334 和 10A403。 [原版恢复包与校验](../README.md#准备固件)
3. 选择 `Settings`、`Home Screen`、`Safari (iOS 6)`、`Photos (iOS 6)` 或 `Local App`，点按 `Launch`。`Home Screen` 显示原版 SpringBoard，可拖动锁屏滑块进入主屏。iOS 6 主屏支持打开「设置」，按 Home 返回后可重新打开同一页面。打开 Safari 时可填写初始 HTTP 或 HTTPS 地址。`Photos (iOS 6)` 会启动原版「照片」，图库由原版后台服务在临时来宾数据卷中建立。选择 `Local App` 时使用可导入的 ARMv6／ARMv7 `.ipa` 或 `.app`。运行重建的 iNetHack 时可将 `NETHACKOPTIONS=!legacy` 填入 `Guest environment`。
4. 来宾需要联网时，勾选使用 Mac 网络的选项。原版 iOS 6 设置的 Wi-Fi 开关可控制当前来宾的虚拟网络。 [iOS 6 联网实测](ios6-network-games.md)
5. 启动前用 `Battery level` 设置 0–100% 的虚拟电量，用 `Battery state` 选择未接电、充电中或接电但不充电。勾选 `Show battery percentage` 可在原版状态栏显示数字百分比。启动器会记住上次选择，改动在下次启动来宾时生效。原版充电图标会显示闪电。SpringBoard 保留原版的取整规则，最低显示 1%。

在 10A403 上运行 Flappy Bird 1.2 或 Touch & Go 1.1 时，在 `Local App` 下勾选 `Experimental iOS 6 OpenGL ES`。另外可启用 OpenAL 音效，Touch & Go 可启用 AudioQueue 背景音乐。 [iOS 6 游戏实测](ios6-network-games.md)

固件、固件 key 和 iOS 应用均由测试者自行提供。程序临时挂载的根镜像只读，关掉模拟器窗口后自动卸载。会话日志位于 `~/Library/Logs/PortQuarry`，可在启动器中点按 `Show Log` 打开。

## 构建 Developer ID 签名包

本机钥匙串已有 Developer ID Application 签名身份时，可以单独构建一份带安全时间戳的 DMG。

```sh
uv run --managed-python --python 3.12.14 --script tools/package-macos.py \
  --version 0.2.0 --sign-identity 'Developer ID Application: 你的签名身份'
make macos-package-smoke \
  MACOS_PACKAGE=build/dist-signed/PortQuarry-0.2.0-macOS-arm64.dmg \
  FIRMWARE_ROOT=/path/to/10A403/mount
```

签名包写入 `build/dist-signed/`。主程序和模拟器使用 Hardened Runtime，只有运行 Unicorn 的进程启用 JIT 权限。向其他 Mac 分发前还需提交 Apple 公证并验证 Gatekeeper 能接受该包。 [Apple 公证说明](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution/)
