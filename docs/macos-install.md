# macOS 本地测试包

在 Apple Silicon Mac 上构建，再从磁盘映像安装到「应用程序」。测试包采用临时签名，当前还没有经过 Developer ID 签名、Apple 公证或另一台 Mac 的首次运行验证。

```sh
make macos-package
make macos-package-smoke
make macos-package-smoke FIRMWARE_ROOT=/path/to/10A403/mount
```

构建需要 `uv` 和网络访问，用于下载固定版本的构建依赖、第三方许可和 Unicorn 对应源码。输出为 `build/dist/PortQuarry-0.2.0-macOS-arm64.dmg` 和配套 SHA-256 文件。测试会在临时目录挂载磁盘映像，把 App 复制到独立的「应用程序」目录，用空白主目录和系统 PATH 启动，执行 ARM 指令、AES 测试向量和 Tcl 运行检查。提供 10A403 根文件系统时，测试还会执行原版 iOS 6 设置并验证 640 × 960 画面。也可以给 `FIRMWARE_ROOT` 传尚未挂载的根 DMG。

## 打开来宾

1. 打开 DMG，把 `PortQuarry.app` 拖进「应用程序」，然后启动 App。
2. 选择 iPhone 4 GSM 的已挂载固件文件夹，或选择尚未挂载的根 DMG。也可用 `Prepare IPSW` 从自己下载的原版恢复包生成根 DMG。该入口需要对应的根文件系统 key。支持 9A334 和 10A403。 [原版恢复包与校验](../README.md#准备固件)
3. 选择 `Settings`、`Home Screen` 或 `Local App`，点按 `Launch`。iOS 5 主屏已验证，iOS 6 主屏仍在适配。选择 `Local App` 时使用可导入的 ARMv6／ARMv7 `.ipa` 或 `.app`。运行重建的 iNetHack 时可将 `NETHACKOPTIONS=!legacy` 填入 `Guest environment`。
4. 来宾需要联网时，勾选使用 Mac 网络的选项。原版 iOS 6 设置的 Wi-Fi 开关可控制当前来宾的虚拟网络。 [iOS 6 联网实测](ios6-network-games.md)

在 10A403 上运行原版 Touch & Go 1.1 时，在 `Local App` 下勾选 `Experimental iOS 6 OpenGL ES 1`。 [iOS 6 游戏实测](ios6-network-games.md)

固件、固件 key 和 iOS 应用均由测试者自行提供。程序临时挂载的根镜像只读，关掉模拟器窗口后自动卸载。会话日志位于 `~/Library/Logs/PortQuarry`，可在启动器中点按 `Show Log` 打开。
