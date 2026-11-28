# iOS 6 虚拟 Wi-Fi 网络行

目标是让原版「设置 → Wi-Fi」准确显示 PortQuarry 提供的 Mac 网络路由。现有 Wi-Fi 开关和 Safari 联网已实测；这里讨论的是原版页面中的网络列表。

## 已确认的协议和时序

使用 iPhone 4 GSM iOS 6.0（10A403）原版 `Preferences`、`MobileWiFi` 和 `AirPortSettings` 调查。原版页面依次调用 `WiFiDeviceClientCopyCurrentNetwork`（Mach ID 69728）、`WiFiDeviceClientScanAsync`（69730）和事件掩码设置。扫描请求有两个 OOL 二进制 plist 描述符，分别是接口名 `en0` 和选项字典。扫描请求成功回复为 40 字节，含 NDR、状态 0 和输出 0。异步结果事件 ID 为 96961，含接口名与网络记录数组两个 OOL plist 描述符。

实验回调已经进入原版 `MobileWiFi` 的 `WiFiDeviceClientDispatchScanResults`，并触发原版 `AirPortSettings` 的 `_scanCompletedWithResults:`、`scanComplete:` 和 `setNetworks:animated:scanComplete:`。立即发送回调时，`setNetworks:` 因 `_scanning` 为 0 提前返回；延后约 0.5 秒发送后，它越过这道检查并进入网络处理分支。因此实现时必须在扫描 RPC 返回后再投递结果。

## 界面验证与剩余边界

延后回调后，原版页面为 `PortQuarry Host` 创建了设置项并调用 `insertSpecifier:atIndex:animated:`，但没有提交新显示帧。原因是窗口抓取只在客体提交显示表面后触发；这个原版列表更新没有该提交。针对已校验哈希的 iOS 6 `Preferences`，在原版 `setNetworks:animated:scanComplete:` 完成列表更新时安排下一次 UIKit 窗口抓取。原版设置页现在会自动显示 `PortQuarry Host`。一次完整自动测试得到 ON 时显示、OFF 时消失、恢复 ON 后重新显示的三张原版截图。

截图：[开启](ios6-wifi-host-on.png) · [关闭](ios6-wifi-host-off.png) · [重新开启](ios6-wifi-host-restored.png)。

虚拟网络行表示 PortQuarry 提供的 Mac 路由，不是可扫描、入网的真实无线接入点。关闭 Wi-Fi 会取消待发送的扫描结果并断开客体 TCP、UDP 和 DNS；重新开启后列表恢复。当前列表可见不等于原版“点选网络并建立关联”已跑通：这条交互仍需继续实现和验收。不要把 Mac 的真实无线网络列表伪装成可在客体中逐个连接的物理接入点。

临时重建二进制和详细探针日志不属于交付物；保留自动回归的三张状态截图作为验证依据。
