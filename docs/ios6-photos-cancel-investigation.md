# iOS 6「照片」取消新建相簿后的第一次触摸

## 可复现结果

运行 `tests/check_photos.py --cancel-reopen`：新建相簿对话框的「取消」能回到相簿列表，但第一次再点左上角「+」没有打开对话框；第二次点击能打开。等待 1、5、15 秒后再点，首次点击仍失败。原有的创建、保存、重启后打开相簿流程通过。

把测试触摸的按下时间从 0.25 秒增加到 1 秒，源码运行曾通过一次；当前安装包在另一轮测试中首次打开对话框失败，在后续一轮测试中取消后的首次重开仍失败。因此延长按下时间不是已验证的修复，不能据此修改所有应用的输入时序。游戏仍需要快速触摸。

同一源码版本的另一轮对照中，取消后先点相簿列表的空白处，再点一次「+」，对话框成功打开并完成相簿保存。触摸跟踪显示，在不点空白处的失败运行中，两次「+」都按 `down(23,42)`、`up(23,42)` 送到相同的 GraphicsServices 端口，来宾主线程也分别收到四个事件。因此传输层没有丢掉第一次点击；是哪一个 UIKit 窗口或控件消费它仍未确定。

尝试把「照片」窗口重绘限到每 0.5 秒一次，第一次点击依旧无效，已撤回。临时窗口数量钩子改变了首次弹框的表现，其结果不能作为窗口状态证据，也已撤回。

截图、通过和失败的运行摘要，以及压缩后的来宾日志保存在本机 `~/Library/Application Support/PortQuarry/Builds/0.2.0-home-system-apps-321/Evidence/Photos Cancel Reopen/`。测试完成后已删除 `build/` 内重复输出。

## 静态检查边界

原版 `MobileSlideShow`（iOS 6.0 10A403，SHA-256 `0f8ee34d952491514437b7463a9d3410f065ece26ad954a831fb7dc5fc53db2f`）中，`WAlbumViewController::_addSelectionToNewAlbum:` 调用 `PLCreateAlbumAlertView::albumCreationAlertView` 和 `showWithCompletionHandler:`；该方法的调用者是动作菜单回调，并不能证明它就是相簿列表「+」的入口。对应的照片库框架代码位于旧版 dyld 共享缓存中。当前 `ipsw dyld extract` 无法解析这份缓存（`failed to parse cache ... EOF`），因此尚未静态确认该按钮和取消后的 UIKit 命中测试路径。REA 证据：`ev_772b1e4e0b54c1582f8526f46150f59d886e4ba875cb819a21156cf38c47311c`。

下一步要观察 UIKit 命中测试和取消后窗口的生命周期，区分是否有透明窗口先消费触摸。不要仅因按下时长或重绘频率的单次通过就修改全局输入层。
