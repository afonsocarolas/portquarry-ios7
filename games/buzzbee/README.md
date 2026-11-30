# BuzzBee

BuzzBee 是随 PortQuarry 附带的一个小游戏：点屏幕让蜜蜂往上飞，从蜂巢柱子之间的空隙穿过去，碰到柱子或地面就结束。它是本项目原创的，名字、玩法细节、画面和代码都是自己的，所以可以和应用一起公开发布。

iOS 应用里它出现在 iOS 6 主屏的第二页，也列在设置页的 `Your apps` 下（不能移除）。

## 怎么构建

```sh
games/buzzbee/build.sh build/BuzzBee.ipa
```

产物是一个未加密的 iOS 6 应用（armv7），和导入的游戏一样由原版 iOS 6 运行。iOS 应用在打包时会自动构建它。构建需要 `rustc`、macOS 自带的 zlib，以及 Xcode 命令行工具里的 `clang` 和 `ld`。

| 文件 | 内容 |
| --- | --- |
| `BuzzBee.m` | 游戏本身：物理、碰撞、计分、画面。用 OpenGL ES 1.1 画，所有图都来自一张纹理图集，一帧一次绘制调用 |
| `art.rs` | 用代码画出所有像素画（蜜蜂、翅膀、蜂巢柱、蜡盖、草地、山丘、云、5 × 7 点阵字体），写出图集、图标和启动图，不引用任何外部图片 |
| `ios6.h` | 游戏用到的 iOS 6 接口，手写声明：只有名字和参数类型 |
| `stubs/*.tbd` | 链接用的文本桩：列出游戏从固件各个库里用到的符号名，不含任何代码。运行时由来宾里原版的 dyld 去固件里找到真正的实现 |
| `Info.plist` | 应用信息，最低系统 iOS 6.0 |

不需要 Apple 的 SDK：现在的 Xcode 早已不能面向 armv7，但 `clang` 仍能编译 `armv7-apple-ios6.0`，系统的 `ld` 仍能链接它。两个细节：

- 代码编成 ARM 指令而不是 Thumb：这个链接器给旧目标写入口地址和 Objective-C 方法地址时不带 Thumb 位，来宾会把 Thumb 代码当 ARM 代码执行。
- 画面按 320 × 480 点画，由 PortQuarry 放大一倍，像素画正好保持清晰。

## 自动驾驶

来宾环境变量 `BUZZBEE_AUTOPLAY=1` 让蜜蜂自己飞：总是瞄准下一个空隙的下半部分。每过一根柱子，日志里出现一行 `BuzzBee: score N`。测试用它：

- `make buzzbee-smoke FIRMWARE_ROOT=…`：Mac 上从源码构建，自动飞过十根柱子，最后一帧要画出草地；再开一局，由宿主点三下，蜜蜂掉下去后要显示游戏结束。
- `make rust-buzzbee-smoke FIRMWARE_ROOT=…`：用 Rust 运行时重复同样的飞行、绘图和触摸检查，结果写入 `build/rust-buzzbee/`。
- 真机检查的 `buzzbee` 场景（`PQ_AUTORUN=buzzbee PQ_AUTOPLAY=buzzbee`）：单独打开它，要求每秒至少 30 帧、得分到 5。

最高分保存在游戏自己的 `NSUserDefaults` 里。
