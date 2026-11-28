# iOS 6 虚拟 Wi-Fi 网络行

目标是让原版「设置 → Wi-Fi」准确显示 PortQuarry 提供的 Mac 网络路由。现有 Wi-Fi 开关和 Safari 联网已实测；这里讨论的是原版页面中的网络列表。

## 已确认的协议和时序

使用 iPhone 4 GSM iOS 6.0（10A403）原版 `Preferences`、`MobileWiFi` 和 `AirPortSettings` 调查。原版页面依次调用 `WiFiDeviceClientCopyCurrentNetwork`（Mach ID 69728）、`WiFiDeviceClientScanAsync`（69730）和事件掩码设置。扫描请求有两个 OOL 二进制 plist 描述符，分别是接口名 `en0` 和选项字典。扫描请求成功回复为 40 字节，含 NDR、状态 0 和输出 0。异步结果事件 ID 为 96961，含接口名与网络记录数组两个 OOL plist 描述符。

实验回调已经进入原版 `MobileWiFi` 的 `WiFiDeviceClientDispatchScanResults`，并触发原版 `AirPortSettings` 的 `_scanCompletedWithResults:`、`scanComplete:` 和 `setNetworks:animated:scanComplete:`。立即发送回调时，`setNetworks:` 因 `_scanning` 为 0 提前返回；延后约 0.5 秒发送后，它越过这道检查并进入网络处理分支。因此实现时必须在扫描 RPC 返回后再投递结果。

## 界面验证与剩余边界

延后回调后，原版页面为 `PortQuarry Host` 创建了设置项并调用 `insertSpecifier:atIndex:animated:`，但没有提交新显示帧。原因是窗口抓取只在客体提交显示表面后触发；这个原版列表更新没有该提交。针对已校验哈希的 iOS 6 `Preferences`，在原版 `setNetworks:animated:scanComplete:` 完成列表更新时安排下一次 UIKit 窗口抓取。原版设置页现在会自动显示 `PortQuarry Host`。一次完整自动测试得到 ON 时显示、OFF 时消失、恢复 ON 后重新显示的三张原版截图。

截图：[开启](ios6-wifi-host-on.png) · [关闭](ios6-wifi-host-off.png) · [重新开启](ios6-wifi-host-restored.png)。

虚拟网络行表示 PortQuarry 提供的 Mac 路由，不是真实无线接入点。关闭 Wi-Fi 会取消待发送的扫描结果并断开客体 TCP、UDP 和 DNS；重新开启后列表恢复。不要把 Mac 的真实无线网络列表伪装成可在客体中逐个连接的物理接入点。

## 点选网络后的关联进展

点击原版列表中的 `PortQuarry Host` 后，`Preferences` 发送 Mach ID 69731 的 `WiFiDeviceClientJoinNetwork` 单向消息，带 `en0` 和目标网络两个 OOL 二进制 plist。模拟器现在校验目标 SSID，延后发送 88 字节的关联结果消息（ID 96962），再向注册了链路事件的客户端发送 72 字节的链路事件（ID 96965）。两个消息分别带三个和两个 OOL plist；链路事件末尾字段的顺序为接口长度、事件类型 1、详情长度。`WiFiDeviceClientCopyCurrentNetwork` 在加入后返回目标网络。

原版日志出现 `WiFi: Joined PortQuarry Host`。对原版 `WiFiManager` 的临时只读探针确认：关联前 `connected=0, associating=1`，链路事件后 `connected=1, associating=0`，且当前网络对象非空。原版 Wi-Fi 页面仍在该行左侧显示转圈，尚未出现勾选标记：[当前状态截图](ios6-wifi-join-pending.png)。因此协议关联成功不等于设置页已完成连接展示。

实验性的虚拟 `configd` 服务已支持会话、通知登记、通知端口、变化键读取，以及单键和批量动态存储查询。原版客户端实际发送 `configopen`（ID 20000）、`notifyset`（20025）、`notifyviaport`（20021）、`notifychanges`（20020）和 `configget`（20010）；消息编号与 Apple 开源的 [configd MIG 定义](https://github.com/apple-oss-distributions/configd/blob/configd-395.11/SystemConfiguration.fproj/config.defs) 相符。`notifyset` 成功回复必须为 40 字节，含 MIG 返回码和服务状态；误用 36 字节会使原版客户端清空会话端口，并在后续添加空 run loop source 时崩溃。

服务提供虚拟 `en0`、AirPort 状态和入网后的 IPv4 元数据；原版设置页订阅 `State:/Network/Interface/[^/]+/AirPort`，关联及链路事件完成后会收到变化通知，并重新读取 `State:/Network/Interface/en0/AirPort`。另外为虚拟 `en0` 响应原版调用的 `SIOCGIFEFLAGS`；请求号来自 Apple 的 [XNU 私有 socket ioctl 定义](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/sys/sockio_private.h)。虚拟服务没有公布一个实际不可用的 DNS 服务器地址，DNS 仍由 PortQuarry 的 mDNSResponder 路由处理。新增服务后，原版 Safari 的本地 HTTP 加载、JavaScript 执行和绘制回归通过；默认运行路径也再次通过这项回归：[本地 HTTP 截图](ios6-safari-http.png)。默认路径还实际打开并绘制了公网 HTTPS 页面：[HTTPS 截图](ios6-safari-https.png)。

实验服务目前只在显式传入 `--experimental-configd` 时启用。完整原版 Wi-Fi 开关回归发现，服务启用后可以关闭无线电，但重新点击开关时原版控件不再发送打开请求；试过保留接口记录、撤掉断电通知及空扫描回调，问题仍在。因此默认运行路径保留已通过 ON→OFF→ON 的实现，不把实验服务带进日常使用。

启用实验服务后界面仍转圈。原版 `WiFiManager` 的临时只读探针显示 `connected=1`、`associating=0`、当前网络对象非空，但路由可用标志为 0；`APNetworksController` 的 `joining` 已清零，待加入设置项仍保留。单纯在扫描记录中增加 `IPv4` 字典没有改善，已撤回。下一步需要追踪原版网络对象的 `router` 属性及配置字典来源，令其在真正可用的虚拟路由上获得正确值，并复测勾选、断线和重新连接。

临时重建二进制和详细探针日志不属于交付物；保留自动回归截图作为验证依据。
