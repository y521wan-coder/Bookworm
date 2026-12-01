# 自定义全局热键接入

共用底层在 `bookworm/global_hotkeys.py`，共用设置窗口在
`bookworm/global_hotkeys_gui.py`。录音机是首个调用方，旧的
`recorder_hotkeys` 配置节保持兼容。

新增功能只需要提供独立配置节、操作名称和无参数处理函数：

```python
from bookworm.global_hotkeys import GlobalHotkeys
from bookworm.global_hotkeys_gui import GlobalHotkeySettingsDialog

self.hotkeys = GlobalHotkeys(
    main_window,
    config_section="my_feature_hotkeys",
    actions={"toggle": "切换播放"},
    handlers={"toggle": self.toggle_playback},
    title="播放器",
)

with GlobalHotkeySettingsDialog(self, self.hotkeys) as dialog:
    dialog.ShowModal()
```

所有调用和动作回调均在 wx 主线程执行。配置节自动创建，保存后随主配置持久化；
操作标识和配置节名应保持稳定，不与其他功能重复。
热键默认未设置，启动时自动读取保存值并注册；Windows 占用检查覆盖其它功能和程序。
标识集中分配，关闭一个功能不会注销其他功能的热键。

管理器必须由主窗口或服务持有，窗口隐藏、切到其它应用时不要 `close()`。
仅在真正退出或卸载该功能时调用 `close()`。
`startup_errors` 提供启动时冲突信息；`current` 保留已保存的选择，
不能把注册失败显示成用户未设置。

设置窗口统一使用单选主键列表，选中项即保存项；Tab 切走不会重置选择。
多个操作的修改保存在窗口草稿中，确认时一起检查、注册和保存，失败恢复原绑定。
操作列表会读出已保存的热键；取消仅放弃草稿。
