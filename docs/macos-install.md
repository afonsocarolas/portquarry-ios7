# macOS 本地测试包

DMG 面向 Apple Silicon Mac，启动器声明的最低系统版本为 macOS 13.0。安装与原版固件测试已在 macOS 27.2 的 Mac 上运行，macOS 13 和第二台 Mac 的首次启动仍待验收。打包环境固定为 Python 3.14.7。原版「照片」的相簿创建、取消后一次重开和保存流程已在本机源码及新 DMG 中通过，重启后打开已保存相簿也通过；长期稳定性仍需观察，详见 [iOS 6 已知缺口](ios6-network-games.md#ios-6-已知缺口)。`make macos-package` 生成供本机测试的临时签名 App。实测开启 Gatekeeper 时，`spctl` 拒绝了该 App 和 DMG。Developer ID 签名包的构建方法见下文。

```sh
make macos-package
make macos-package-with-ios6
make macos-package-smoke
make macos-package-smoke IOS5_ROOT=/path/to/9A334/mount FIRMWARE_ROOT=/path/to/10A403/mount
```

构建需要 Xcode 命令行工具、Rust 和 `uv`。包内不带 Unicorn：打包脚本用 `cargo` 构建 [ARMv7 解释器](interpreter.md)，并把它的 Python 前端当作 `unicorn` 模块打进应用。同一场景下解释器比 Unicorn 快约三倍，合成器的原生例程也只有它有。源码里用 `uv run --script` 直接运行的入口和 `make test` 仍然使用 Unicorn 作为参照。默认构建允许 `uv` 下载依赖，打包脚本会从网络读取第三方声明文件。普通包输出为 `build/dist/PortQuarry-0.1.6-macOS-arm64.dmg`。本机运行 `make macos-package-with-ios6` 会把 `artifacts/firmware/ios6/iPhone3,1_6.0_10A403-root.dmg` 装入 App，输出 `build/dist/PortQuarry-0.1.6-macOS-arm64-with-ios6.dmg`；启动器会自动选中该镜像和主屏模式。两种包都带配套 SHA-256 文件。内置原版固件的包只供持有该固件的本机测试，勿上传公开下载地址。测试会挂载磁盘映像，把 App 复制到临时「应用程序」目录，用空白主目录和系统 PATH 通过原生启动器运行 ARM 指令、AES 测试向量和 Tcl 运行检查。提供 9A334 后会验证原版 iOS 5「设置」及其状态栏。提供 10A403 后会另外验证 iOS 6「设置」、Safari、「照片」和主屏的 640 × 960 画面。两个固件参数也接受尚未挂载的根 DMG。画面和日志保存在 `build/macos-package-smoke/` 下的独立运行目录。

## 离线打包

如果 `uv` 已缓存所需的 Python 版本及依赖，可以用旧版 `PortQuarry.app` 里的 `Contents/Resources/Third-Party Notices` 目录构建本机测试包。

```sh
uv run --offline --managed-python --python 3.14.7 --script tools/package-macos.py \
  --version 0.1.6 --notices-dir '/path/to/PortQuarry.app/Contents/Resources/Third-Party Notices'
```

指定 `--notices-dir` 后，打包脚本只从该目录读取 `Tcl-license.terms` 和 `Tk-license.terms`。构建会按原有的 SHA-256 逐项核对，缺失或不符时立即退出。Python、PyInstaller 和 PyCryptodome 的声明仍从本次构建使用的依赖中读取。

## 打开来宾

1. 打开 DMG，把 `PortQuarry.app` 拖进「应用程序」，然后启动 App。
2. 使用内置 iOS 6 包时，固件路径和主屏模式已自动选好，直接点 `Launch`。使用普通包时，选择 iPhone 4 GSM 的已挂载固件文件夹，或选择尚未挂载的根 DMG。也可用 `Prepare IPSW` 从自己下载的原版恢复包生成根 DMG。该入口需要对应的根文件系统 key。支持 9A334 和 10A403。 [原版恢复包与校验](../README.md#准备固件)
3. 选择 `Settings`、`Home Screen`、`Safari (iOS 6)`、`Photos (iOS 6)` 或 `Local App`，点按 `Launch`。`Home Screen` 显示原版 SpringBoard，可拖动锁屏滑块进入主屏。iOS 6 主屏支持打开「设置」，按 Home 返回后可重新打开同一页面。打开 Safari 时可填写初始 HTTP 或 HTTPS 地址。`Photos (iOS 6)` 使用原版后台服务建立图库；重启后可继续打开先前保存的空相簿。选择 `Local App` 时使用可导入的 ARMv6／ARMv7 `.ipa` 或 `.app`。运行重建的 iNetHack 时可将 `NETHACKOPTIONS=!legacy` 填入 `Guest environment`。
4. 启动器默认允许来宾使用 Mac 网络，并会记住你对 `Allow guest network access` 的选择；关闭后，下次启动仍保持关闭。原版 iOS 6 设置的 Wi-Fi 开关可控制当前来宾的虚拟网络。 [iOS 6 联网实测](ios6-network-games.md)
5. 启动前用 `Battery level` 设置 0–100% 的虚拟电量，用 `Battery state` 选择未接电、充电中或接电但不充电。勾选 `Show battery percentage` 可在原版状态栏显示数字百分比。启动器会记住上次选择，改动在下次启动来宾时生效。原版充电图标会显示闪电。SpringBoard 保留原版的取整规则，最低显示 1%。

启动器的 `Open` 菜单里选 `BuzzBee` 可以直接玩随包附带的原创小游戏（需要 10A403 固件）。在 10A403 上运行 Flappy Bird 1.2 或 Touch & Go 1.1 时，在 `Local App` 下勾选 `Experimental iOS 6 OpenGL ES`。另外可启用 OpenAL 音效，Touch & Go 可启用 AudioQueue 背景音乐。 [iOS 6 游戏实测](ios6-network-games.md)

固件、固件 key 和 iOS 应用均由测试者自行提供。程序临时挂载的根镜像只读，关掉模拟器窗口后自动卸载。独立启动的设置、Safari、照片和本地 App 会按所选固件路径保存来宾数据到 `~/Library/Application Support/PortQuarry/Devices/`；主屏模式仍使用临时数据。会话日志位于 `~/Library/Logs/PortQuarry`，可在启动器中点按 `Show Log` 打开。

## 构建 Developer ID 签名包

本机钥匙串已有 Developer ID Application 签名身份时，可以单独构建一份带安全时间戳的 DMG。

```sh
uv run --managed-python --python 3.14.7 --script tools/package-macos.py \
  --version 0.1.6 --sign-identity 'Developer ID Application: 你的签名身份'
make macos-package-smoke \
  MACOS_PACKAGE=build/dist-signed/PortQuarry-0.1.6-macOS-arm64.dmg \
  FIRMWARE_ROOT=/path/to/10A403/mount
```

签名包写入 `build/dist-signed/`。主程序和模拟器使用 Hardened Runtime。包内的 CPU 是项目自己的解释器（`cpu/`），不生成代码，也就不再需要 JIT 权限。向其他 Mac 分发前还需提交 Apple 公证并验证 Gatekeeper 能接受该包。 [Apple 公证说明](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution/)
