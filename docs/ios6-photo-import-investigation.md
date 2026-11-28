# iOS 6「照片」导入测试

## 已验证的边界

在隔离的持久化来宾数据目录中，预先放入一张有效的 640 × 960 JPEG：`private/var/mobile/Media/DCIM/100APPLE/IMG_0001.JPG`。随后启动 iPhone 4 GSM 原版 iOS 6.0（10A403）的「照片」和原版 `assetsd`。首次运行中，`assetsd` 建立了 `PhotoData/Photos.sqlite`；第二次启动成功提交相簿首帧，但画面仍是 **No Photos or Videos**。数据库中 `ZGENERICASSET` 与 `ZADDITIONALASSETATTRIBUTES` 均为 0，来宾跟踪只有访问 `DCIM/.MISC/Incoming`，没有读取预置的 `IMG_0001.JPG`。

这项测试说明：仅把文件复制到 DCIM 目录，至少在当前的独立启动路径上不会让原版图库登记照片。它不能证明所有导入路径都不可用，也不能作为向用户提供的导入实现。测试截图、日志、JPEG 和数据库快照保存在本机 `~/Library/Application Support/PortQuarry/Builds/0.2.0-photo-import-probe/Evidence/`。

## 下一条实现路径

苹果提供的 [UIImageWriteToSavedPhotosAlbum](https://developer.apple.com/documentation/uikit/uiimagewritetosavedphotosalbum%28_%3A_%3A_%3A_%3A%29?language=objc) 会把图像写入相机胶卷；[ALAssetsLibrary](https://developer.apple.com/documentation/assetslibrary/alassetslibrary) 也提供向已存储照片相簿写入图像的接口。10A403 的 dyld 共享缓存中可见 `ALAssetsLibrary` 与 `writeImageDataToSavedPhotosAlbum:metadata:completionBlock:` 字符串，但尚未在 PortQuarry 中运行该调用。下一步应让一个原版来宾应用或受控测试程序经原版图库 API 写入测试图像，同时让原版 `assetsd` 处理请求，再验证数据库、缩略图、相册列表和重启后的图像显示。不能仅插入 SQLite 行就认定导入可用。
