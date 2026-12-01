# 飞船下载工具组件

飞船工具箱首页按需打开独立的“飞船下载转换工具”窗口。此目录保存从独立项目 `D:\FeichuanDownloadConverterDev` 的 `b26d475` 版本导入的可维护源码和测试；下载、转换、腾讯云流程和原数据目录保持原实现。

运行 `scripts/build_download_converter.ps1` 生成 `publish/`，然后重新构建飞船工具箱绿色版。构建脚本使用项目 `Build_Tools/download_converter` 中的 .NET 10 SDK、NuGet 缓存和已校验的 FFmpeg、ffprobe、yt-dlp；这些大型工具不进入 Git。`publish/` 也不进入 Git。

下载工具仍使用 `%LOCALAPPDATA%\FeichuanDownloader` 与 `%LOCALAPPDATA%\AccessibleVideoToText`，不会迁移或读取用户凭据。飞船工具箱退出时不会中断正在运行的下载任务。
