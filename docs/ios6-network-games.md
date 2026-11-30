# iOS 6 联网与游戏

## Safari

在齿轮菜单打开原版 Safari 可以直接访问网页。从主屏图标打开 Safari 时，先在齿轮菜单打开 **Guest network access**，再重启来宾系统。来宾使用宿主网络，原版 Wi-Fi 页面代表虚拟连接。

0.2.4 已在 iPhone 14 和 Pixel 6 上通过 `https://example.com/` 加载测试。网页兼容性取决于固件自带的 iOS 6 WebKit。 [真机复测与已知限制](compatibility.md)

## 游戏

从主屏向左翻页即可打开内置的原创游戏 [BuzzBee](../games/buzzbee/README.md)。iOS 齿轮菜单的 **Your apps** 支持添加用户自备、可由 iOS 6 运行的未加密 IPA。 [导入应用](ios-app.md#提供固件和应用)

```sh
make rust-buzzbee-smoke FIRMWARE_ROOT=/path/to/10A403/mount
make firmware-openal-test FIRMWARE_ROOT=/path/to/10A403/mount
```

第一条检查原版绘图和触摸，第二条用 ARM 测试程序检查 OpenAL 播放。早期第三方应用的实测见 [移除前的记录](https://github.com/atomsprout/portquarry/tree/5ea6006/docs/ios6-network-games.md)。
