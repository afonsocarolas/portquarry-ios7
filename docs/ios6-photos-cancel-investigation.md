# iOS 6「照片」取消新建相簿后的第一次触摸

## 可复现结果

运行 `tests/check_photos.py --cancel-reopen`：新建相簿对话框的「取消」能回到相簿列表，但第一次再点左上角「+」没有打开对话框；第二次点击能打开。等待 1、5、15 秒后再点，首次点击仍失败。原有的创建、保存、重启后打开相簿流程通过。

把测试触摸的按下时间从 0.25 秒增加到 1 秒，源码运行曾通过一次；当前安装包在另一轮测试中首次打开对话框失败，在后续一轮测试中取消后的首次重开仍失败。因此延长按下时间不是已验证的修复，不能据此修改所有应用的输入时序。游戏仍需要快速触摸。

同一源码版本的另一轮对照中，取消后先点相簿列表的空白处，再点一次「+」，对话框成功打开并完成相簿保存。触摸跟踪显示，在不点空白处的失败运行中，两次「+」都按 `down(23,42)`、`up(23,42)` 送到相同的 GraphicsServices 端口，来宾主线程也分别收到四个事件。因此传输层没有丢掉第一次点击；是哪一个 UIKit 窗口或控件消费它仍未确定。

尝试把「照片」窗口重绘限到每 0.5 秒一次，第一次点击依旧无效，已撤回。临时窗口数量钩子改变了首次弹框的表现，其结果不能作为窗口状态证据，也已撤回。

后续又按 GraphicsServices 头文件把 iOS 6 按下/抬起阶段从 `1/6` 改成 `0/5`，以及把单指身份固定为 `2`，分别运行了原版「照片」。两项实验都未消除首次失效，已撤回；不能仅凭外部头文件或一次成功就修改所有来宾应用的触摸协议。[GraphicsServices 头文件](https://github.com/theos/headers/blob/master/GraphicsServices/GSEvent.h) · [2013 年 iOS 触摸注入示例](https://blog.lazerwalker.com/objective-c/code/2013/10/16/faking-touch-events-on-ios-for-fun-and-profit.html)

取消后再补发同一触点的终止事件（`cancel`）也被 GraphicsServices 收到，但下一次「+」仍失效；该实验改动已撤回。

又对照了 `GSEventRecord` 的屏幕坐标、窗口坐标以及「路由到最前方」标志。分别在 iOS 6 合成触摸中设置路由标志、把屏幕坐标也写成实际触点后，原版「照片」都能完成首次弹框和取消，但取消后仍要点两次「+」；两项实验已撤回。[GraphicsServices 事件结构](https://github.com/theos/headers/blob/master/GraphicsServices/GSEvent.h)

另有一类独立的首次弹框不稳定：按钮触摸按下和抬起均送达 `UIWindow sendEvent:`，并实测进入 `UIControl sendAction:to:forEvent:` 和原版 `PLAbstractLibraryViewController addAlbum:`，但截图在 45 秒后仍可能停留在约九成大小的弹框和键盘（输入框左缘约为 87 像素，正常静止画面约为 60 像素）。另一轮截图仍是相簿列表。放宽测试的弹框尺寸判断后，有一次点「取消」只隐藏键盘、弹框变成完整尺寸；因此这种过渡画面不能当作已稳定的弹框来操作，正式测试判断已恢复原来的严格条件。持续每 0.5 秒尝试重绘可在一轮中得到完整弹框，但取消后的首次「+」仍失效，已撤回。静态解析原版 UIKit 类方法表定位到 `UIControl sendAction:to:forEvent:` 为 `0x34e78010`；动态追踪只证明成功的首次点击进入了该方法及 `addAlbum:`，尚未拿到取消后失效点击的相同动作轨迹。

在原版 UIKit 的 `UIApplication sendEvent:`（`0x34d8d68c`）和 `UIWindow sendEvent:`（`0x34d9fd60`）入口做只读跟踪：正常的首个「+」和「取消」均在按下、抬起时送达相应窗口。取消后的失败点击有一次直到抬起后才到 `UIApplication`，且没有送达任何 `UIWindow`；下一次点击则正常送达窗口。另一轮把触点身份固定后，失败点击也送达了窗口但没有打开对话框。两种轨迹都支持“输入已经进入来宾，失败发生在 UIKit 处理阶段”，但尚不足以证明是同一个窗口状态故障。等待按下事件被 `UIWindow` 处理后再发送抬起的实验也超时，不能据此实现事件握手。

进一步解析 iOS 6 原版 UIKit 的 `UIApplication` 交互屏蔽标志：对象偏移 `0x58` 的第 17–20 位是 `beginIgnoringInteractionEvents`／`endIgnoringInteractionEvents` 管理的计数。一次失败运行中，取消后的首次「+」按下事件送达 GraphicsServices 时计数仍为 `1`，直到该次按下以后 UIKit 才调用 `endIgnoringInteractionEvents`；其抬起事件进入 `UIApplication sendEvent:`，但未进入 `UIWindow sendEvent:`。第二次「+」在计数归零后正常进入 `UIControl sendAction:` 和 `addAlbum:`。因此至少有一类失败是原版 UIKit 在弹窗过渡期间拒绝触摸，画面回到相簿列表不等于交互已恢复。

曾试验在 UIKit 屏蔽交互时暂缓注入触摸，单次诊断能在取消后一次重开，但完整 `--cancel-reopen` 回归仍失败；另一轮取消触摸在暂缓五秒后仍落入屏蔽期。自动补发空白触摸也只在少数诊断中通过，严格回归失败。两种试验均已撤回，未纳入产品。后续需弄清动画计时、交互屏蔽计数与窗口显示为何偶尔不同步，再考虑修复；仅靠延长等待或合成额外触摸会让用户操作不可预测。

把暂缓时间延长至屏蔽计数归零后再等 0.5 秒，两轮测试中取消后的第一次「+」已打开新建相簿弹窗，但画面停在不同的放大比例，25 秒后仍未达到静止位置；第三轮在首次弹框时就停在过渡画面。把相册窗口截图限到每秒一次也没有消除卡顿。`check_photos.py` 现在会单独报告“首次点击无弹窗”和“首次点击已打开弹窗但动画未完成”，不再把两种故障都称为需要点击两次。分类已用上述运行截图和原先真正没有弹窗的截图校对。暂缓输入和截图降频仍已撤回。

撤回实验代码后，用原始运行时重新执行严格测试：首次「+」、取消均成功，取消后的第一次「+」仍只有相簿列表，第二次才出现已稳定的弹窗；新诊断报告“需要点击两次”，与截图一致。这证实两类失败确实不同，不能通过放宽弹窗截图判断来掩盖。

截图、通过和失败的运行摘要，以及压缩后的来宾日志保存在本机 `~/Library/Application Support/PortQuarry/Builds/0.2.0-home-system-apps-321/Evidence/Photos Cancel Reopen/`。测试完成后已删除 `build/` 内重复输出。

## 当前处理与验证

原版 UIKit 在弹窗过渡时调用 `beginIgnoringInteractionEvents`，此时相簿列表可能已经被渲染出来，但仍不能接收触摸。PortQuarry 以前会在这一阶段调用原版 `CALayer renderInContext:` 抓取整个窗口栈，导致用户和自动测试看见尚不可操作的过渡画面。现在只对已校验的 iOS 6 原版「照片」进程，在屏蔽交互计数不为零时跳过这次窗口栈抓取；UIKit 自己仍继续运行，计数归零后正常提交画面。输入事件、动画时长和其他应用的窗口抓取均未更改。

该处理下，`tests/check_photos.py --cancel-reopen` 在源码启动连续三次通过：首次打开、取消、一次重开、输入 `Q`、保存到原版图库数据库。`tests/check_photos_persistence.py` 通过创建、重启并打开保存的相簿。新构建的 macOS DMG 通过设置电池、Safari HTTP、主屏及照片冒烟测试；直接从 DMG 启动的原版「照片」也通过 `--cancel-reopen`。安装到本机的版本还通过从原版主屏图标打开「照片」的测试。这些结果证明本机 10A403 的所测流程可用，其他相册操作和长期稳定性仍需继续检查。

## 静态检查边界

原版 `MobileSlideShow`（iOS 6.0 10A403，SHA-256 `0f8ee34d952491514437b7463a9d3410f065ece26ad954a831fb7dc5fc53db2f`）中，`WAlbumViewController::_addSelectionToNewAlbum:` 调用 `PLCreateAlbumAlertView::albumCreationAlertView` 和 `showWithCompletionHandler:`；该方法的调用者是动作菜单回调，并不能证明它就是相簿列表「+」的入口。对应的照片库框架代码位于旧版 dyld 共享缓存中。`ipsw dyld extract` 无法解析这份缓存（`failed to parse cache ... EOF`），后续改用缓存映射表检查其代码和数据。REA 证据：`ev_772b1e4e0b54c1582f8526f46150f59d886e4ba875cb819a21156cf38c47311c`。

按旧缓存映射表定位 `PhotoLibrary` 的代码和数据后，静态检查到 `PLAbstractLibraryViewController::addAlbum:`（`0x31eb8dc8`）把本地相簿交给 `_addLocalAlbum:`（`0x31eb902c`），后者创建 `PLCreateAlbumAlertView`。该对话框的 `alertView:didDismissWithButtonIndex:`（`0x31eb598c`）在取消时以空标题调用完成回调，随后清除完成回调引用；本地相簿的完成块也清除自身保存的对话框引用。这是代码路径证据，不代表这些调用在失败运行中都执行。REA 证据：`ev_154d5974f26cfbb4eb532dc4204197763e76e78563b33cae2dc710cd06b103f8`、`ev_86a48c52b43c1f5375eb2a1c20c94a922ed55680629fd02213dae190657720c6`、`ev_cefa8da7a8c4edb8552a2dc601bcfa7ba20ae670215f853c710c4125649c904c`。`UIApplication sendEvent:` 的静态代码先执行 `handleEvent:withNewEvent:`，再遍历事件关联的窗口调用 `sendEvent:`；失败轨迹只到应用入口时，可能是事件没有关联窗口，也可能在此前分支被消费，当前记录不能再细分。REA 证据：`ev_147afdf002b309d4ad78debe7eb8d76a26a90fac2ab37c5ab78cfa674fc73acd`。

后续若再次出现首次触摸失效，要同时记录屏蔽交互计数、UIKit 窗口生命周期和画面抓取时序，区分未解除屏蔽与透明窗口消费事件。还需要覆盖相册删除、照片导入和从主屏启动后的取消重开流程。
