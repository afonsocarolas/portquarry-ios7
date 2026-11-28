# iOS 6 原版 Wi-Fi 关联后的状态更新

2026-11-28 在 iPhone3,1 iOS 6.0 (10A403) 的原版「设置」中复测。点选 `PortQuarry Host` 后，原版 `WiFiManager` 发出关联请求，PortQuarry 报告关联结果、链路事件和 `connected=True`。原版列表仍显示转圈，没有稳定出现连接勾选。Safari 的宿主路由与这个显示问题分开，已通过本地 HTTP 和公网 HTTPS 验收。

## 定位

原版 `AirPortSettings` 的 `WiFiManager._initDynamicStoreMonitor` 进入初始化，但在服务枚举之前提前退出。它先从带授权的 `SCPreferences` 取得锁；运行日志连续出现对 `com.apple.SystemConfiguration.helper` 的 bootstrap 查找，没有进入 `SCNetworkSetCopyCurrent`、`SCNetworkSetCopyServices`，也没有订阅服务级 IPv4 键。原版动态存储只订阅 `State:/Network/Interface/[^/]+/AirPort`，关联后也只收到 AirPort 状态。

在隔离数据卷中放入含 `CurrentSet`、AirPort `NetworkServices` 和 `Sets` 链接的 `preferences.plist` 后，原版程序已实际读到该文件，关联结果仍相同。因此配置文件是后续服务发现的必要数据，单独添加它不能绕过 helper 会话失败。

Apple 的 [configd 395.11 `SCPLock.c`](https://github.com/apple-oss-distributions/configd/blob/configd-395.11/SystemConfiguration.fproj/SCPLock.c) 表明带授权的 `SCPreferencesLock` 走 `__SCPreferencesLock_helper`；[SCHelper_client.c](https://github.com/apple-oss-distributions/configd/blob/configd-395.11/SystemConfiguration.fproj/helper/SCHelper_client.c) 会先查找 `com.apple.SystemConfiguration.helper`，建立会话、发送授权，再执行锁请求。[SCNetworkSet.c](https://github.com/apple-oss-distributions/configd/blob/configd-395.11/SystemConfiguration.fproj/SCNetworkSet.c) 定义了当前网络集与其服务链接的读取路径。这些源码解释了日志中的调用顺序；具体失败点由原版二进制运行探针确认。

## 下一步

为实验性 configd 路径补齐 SystemConfiguration helper 的最小 Mach 服务及授权、锁、解锁会话；让原版网络集发现 `en0` 的 AirPort 服务，再观察服务级 IPv4 订阅与路由地址回填。验证原版 Wi-Fi 行出现勾选、关闭与恢复、Safari 实际联网后，才能将实验性路径改为默认。虚拟网络只代表 Mac 宿主路由，不应声称可选择真实物理 Wi-Fi。
