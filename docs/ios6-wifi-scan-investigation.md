# iOS 6 Wi-Fi 扫描界面调查（未完成）

目标是让原版「设置 → Wi-Fi」准确显示 PortQuarry 提供的 Mac 网络路由。现有 Wi-Fi 开关和 Safari 联网已实测；这里讨论的是原版页面中的网络列表。

## 已确认的协议和时序

使用 iPhone 4 GSM iOS 6.0（10A403）原版 `Preferences`、`MobileWiFi` 和 `AirPortSettings` 调查。原版页面依次调用 `WiFiDeviceClientCopyCurrentNetwork`（Mach ID 69728）、`WiFiDeviceClientScanAsync`（69730）和事件掩码设置。扫描请求有两个 OOL 二进制 plist 描述符，分别是接口名 `en0` 和选项字典。扫描请求成功回复为 40 字节，含 NDR、状态 0 和输出 0。异步结果事件 ID 为 96961，含接口名与网络记录数组两个 OOL plist 描述符。

实验回调已经进入原版 `MobileWiFi` 的 `WiFiDeviceClientDispatchScanResults`，并触发原版 `AirPortSettings` 的 `_scanCompletedWithResults:`、`scanComplete:` 和 `setNetworks:animated:scanComplete:`。立即发送回调时，`setNetworks:` 因 `_scanning` 为 0 提前返回；延后约 0.5 秒发送后，它越过这道检查并进入网络处理分支。因此实现时必须在扫描 RPC 返回后再投递结果。

## 尚未通过的界面验证

即使回调延后，原版页面仍显示 `Choose a Network…` 和 `Other…`，没有显示虚拟网络行。分别试过含 `SSID_STR`、`BSSID`、`RSSI`、`CHANNEL` 的网络记录，以及再添加 `SSID` 原始字节和 `CAPABILITIES` 的记录；也试过当前网络返回空字典。原版界面都没有显示网络行。不能据此声称原版 Wi-Fi 选网已实现。

下一步应追踪 `setNetworks:` 中扫描数组的数量及其过滤条件，确认 `WiFiNetworkCreate` 对记录字段的要求，并在原版设置页显示网络行后，再测试 Wi-Fi 关闭、恢复和 Safari 路由一致性。回调还应在客户端关闭或 Wi-Fi 关闭时取消。不要把 Mac 的真实无线网络列表伪装成可在来宾中逐个连接的物理接入点；PortQuarry 当前提供的是宿主路由。

本次实验的临时重建二进制、详细日志和探针截图已清理；此文保留可复现的协议线索。
