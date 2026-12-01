"""Play the user-approved short cues without changing an operation's result."""

import winsound

from bookworm.paths import app_path


CUES = {
    "ebook_success": "01_电子书下载成功.wav",
    "ebook_failure": "02_电子书下载失败.wav",
    "music_success": "03_音乐下载成功.wav",
    "music_failure": "04_音乐下载失败.wav",
    "downloader_complete": "05_下载工具任务完成.wav",
    "task_failure": "06_通用任务失败.wav",
    "forum_post_success": "07_论坛发帖成功.wav",
    "forum_post_failure": "08_论坛发帖失败.wav",
    "forum_reply_success": "09_论坛回帖成功.wav",
    "forum_reply_failure": "10_论坛回帖失败.wav",
    "forum_checkin_success": "11_论坛签到成功.wav",
    "recording_start": "12_录音开始.wav",
    "recording_pause": "13_录音暂停.wav",
    "recording_resume": "14_录音继续.wav",
    "recording_saved": "15_录音停止保存.wav",
    "ai_answer": "16_AI回答完成.wav",
    "ai_timeout": "17_AI搜索超时.wav",
    "update_available": "18_发现新版本.wav",
    "update_downloaded": "19_软件更新完成.wav",
    "wechat_started": "20_微信助手已启动.wav",
    "book_sources_imported": "21_书源导入完成.wav",
}

_FLAGS = winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT


def cue_path(name):
    return app_path("resources", "feedback", CUES[name])


def play_cue(name, *, wait=False):
    try:
        flags = _FLAGS & ~winsound.SND_ASYNC if wait else _FLAGS
        winsound.PlaySound(str(cue_path(name)), flags)
    except (OSError, RuntimeError):
        # A missing or unavailable sound must never turn success into failure.
        pass


def play_success():
    play_cue("ebook_success")


def play_failure():
    play_cue("task_failure")
