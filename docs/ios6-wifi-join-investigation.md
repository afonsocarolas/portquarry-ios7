# iOS 6 原版 Wi-Fi 关联后的状态更新

2026-11-28 在 iPhone3,1 iOS 6.0 (10A403) 的原版「设置」中复测。启用 `--experimental-configd` 后，点选 `PortQuarry Host`，原版 `WiFiManager` 发出关联请求，PortQuarry 报告关联结果和链路事件，原版列表显示连接勾选。这条路径暂未默认启用。

## 定位

原版 `AirPortSettings` 的 `WiFiManager._initDynamicStoreMonitor` 进入初始化，但在服务枚举之前提前退出。它先从带授权的 `SCPreferences` 取得锁；运行日志连续出现对 `com.apple.SystemConfiguration.helper` 的 bootstrap 查找，没有进入 `SCNetworkSetCopyCurrent`、`SCNetworkSetCopyServices`，也没有订阅服务级 IPv4 键。原版动态存储只订阅 `State:/Network/Interface/[^/]+/AirPort`，关联后也只收到 AirPort 状态。

在隔离数据卷中放入含 `CurrentSet`、AirPort `NetworkServices` 和 `Sets` 链接的 `preferences.plist` 后，原版程序已实际读到该文件，关联结果仍相同。因此配置文件是后续服务发现的必要数据，单独添加它不能绕过 helper 会话失败。

Apple 的 [configd 395.11 `SCPLock.c`](https://github.com/apple-oss-distributions/configd/blob/configd-395.11/SystemConfiguration.fproj/SCPLock.c) 表明带授权的 `SCPreferencesLock` 走 `__SCPreferencesLock_helper`；[SCHelper_client.c](https://github.com/apple-oss-distributions/configd/blob/configd-395.11/SystemConfiguration.fproj/helper/SCHelper_client.c) 会先查找 `com.apple.SystemConfiguration.helper`，建立会话、发送授权，再执行锁请求。[SCNetworkSet.c](https://github.com/apple-oss-distributions/configd/blob/configd-395.11/SystemConfiguration.fproj/SCNetworkSet.c) 定义了当前网络集与其服务链接的读取路径。这些源码解释了日志中的调用顺序；具体失败点由原版二进制运行探针确认。

## 修复与验收

为 iOS 6 联网会话补上 SystemConfiguration helper 的最小 Mach 会话，并在来宾写时复制数据卷中生成 `en0` AirPort 服务。原版 `WiFiManager` 因此能发现服务并订阅 `State:/Network/Service/PortQuarry/IPv4`。关联完成后 configd 发布地址、路由器和 `ARPResolvedHardwareAddress`；原版检查该字段后结束转圈并绘制勾选。还补上了 `Setup:/Network/Service/PortQuarry/Interface` 与 IPv4 配置，供原版状态回调读取。

从空数据卷启动原版「设置」的勾选测试通过；实验性路径下，同一进程的 Wi-Fi ON→OFF→ON 测试曾通过一次。启用 helper 后，原版 Safari 仍通过本地 HTTP 请求、WebKit 脚本和页面绘制测试。Helper 当前只实现这些读取与锁会话需要的命令；修改系统网络配置、真实物理 Wi-Fi 选网仍未验收。

![原版 iOS 6 设置中的 PortQuarry Host 连接勾选](ios6-wifi-joined.png)

## 待办：同进程快速恢复 Wi-Fi

连续复测发现 ON→OFF→ON 偶发停在 OFF。失败时原版已经调用 `setEnabled(0)`，`MobileWiFi` 已关闭并送出电源事件，原版 `_powerChanged` 也把缓存的开关状态改为 OFF；第二次触摸事件进入原版进程，但没有触发 `setEnabled(1)`。触摸开关轨道与 OFF 状态的圆形按钮中心都复现过，尚不能归因于触点位置。需检查 UIKit 交互屏蔽、原版开关的触摸目标和动画完成时序，并让 `tests/check_settings_wifi.py --experimental-configd` 连续通过后再考虑默认启用。当前默认联网路径及跨三次启动的 OFF→ON 验证保持原状。
