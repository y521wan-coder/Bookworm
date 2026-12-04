# 飞船消息朗读助手

这里保存完整的微信 UIA 朗读功能源码及读屏接口文件。即使旧项目 `D:\WeChatMessageReaderAssistant` 消失，也可以仅凭本目录继续修改、构建和发布。

## 构建

在 `D:\Bookworm_Development_Project\Source` 运行 `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build_wechat_reader.ps1`。脚本使用系统 .NET SDK；若系统没有 SDK，则使用 `D:\Bookworm_Development_Project\Build_Tools\dotnet\dotnet.exe`。发布文件输出到 `Source\wechat_reader\publish`。随后按飞船工具箱交接说明完整冻结绿色版，`Bookworm.spec` 会把整个发布目录纳入 `_internal\wechat_reader`。第三方接口许可见 `THIRD_PARTY_NOTICES.md`。

## 行为和数据

飞船工具箱启动时不会启动本组件。空白首页选择“微信消息朗读”并按回车后立即开始微信监听，显示“飞船消息朗读助手已在后台运行”通知，组件自动隐藏到通知区域，键盘焦点回到飞船工具箱。再次选择首页入口时保持后台运行。需要设置时到通知区域打开组件窗口；Alt+M 可在组件窗口切换监听，全局 Ctrl+Shift+M 暂停或恢复微信监听。组件设置窗口中，可编辑输入框内退格只删文字，其他位置按退格收起窗口并回飞船工具箱，监听继续。工具箱功能窗口按 Alt+F4 先返回首页，首页再按一次才隐藏到通知区域；从首页或通知区域菜单选择“退出飞船工具箱”会真正退出飞船工具箱，并自动退出由它启动的微信组件。

配置及已读历史放在 `%LOCALAPPDATA%\Bookworm\wechat_reader`，首次运行可从原用户安装目录的配置与已读历史迁移，不改动原文件。运行时读屏 DLL 位于 `_internal\wechat_reader`。不要把用户配置或已读历史纳入源码及绿色版。

本组件是飞船工具箱绿色版中自带的独立窗口和子进程，目的是隔离 WPF/UIA 消息扫描与 wx 阅读主线程。修改微信朗读逻辑只改本目录的源码并重新构建，不依赖旧助手项目。飞船工具箱与组件在同一电脑上运行；为避免重复朗读，组件沿用原助手的单实例互斥名，若原独立版仍运行，先通过其 Ctrl+Q 退出。
