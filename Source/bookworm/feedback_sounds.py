"""Play the user-approved short cues without changing an operation's result."""

import os
import subprocess
import tempfile
import wave
import winsound
from pathlib import Path

from bookworm.paths import app_path, data_path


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
    "ai_sent": "22_DeepSeek发送成功.wav",
}

_FLAGS = winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT


READING_CUES = {
    "ready": "就绪", "close_document": "关闭文档", "navigation": "阅读导航",
    "structured_navigation": "结构导航", "pagination": "翻页", "image": "图片",
    "section_start": "章节开始", "section_end": "章节结束", "pinning": "固定文档",
    "has_note": "发现注释", "clipboard": "复制到剪贴板", "invalid": "操作无效",
    "ocr_start": "文字识别开始", "ocr_end": "文字识别结束",
}
CUE_LABELS = {
    **{key: Path(filename).stem.split("_", 1)[1] for key, filename in CUES.items()},
    "downloader_failure": "下载工具任务失败",
    **READING_CUES,
}


def default_path(name):
    if name in READING_CUES:
        return app_path("resources", "soundfiles", f"{name}.wav")
    if name in ("downloader_complete", "downloader_failure"):
        from bookworm.download_converter import downloader_executable

        success = name == "downloader_complete"
        bundled = downloader_executable().with_name("任务结束.wav" if success else "任务失败.wav")
        if bundled.is_file():
            return bundled
        name = "downloader_complete" if success else "task_failure"
    return app_path("resources", "feedback", CUES[name])


def custom_path(name):
    if name not in CUE_LABELS:
        raise KeyError(name)
    return data_path("custom_sounds", f"{name}.wav")


def cue_path(name):
    custom = custom_path(name)
    return custom if custom.is_file() else default_path(name)


def import_cue(name, source):
    """Decode into a separate file and replace the active cue only after validation."""
    from bookworm.recorder import ffmpeg_path

    destination = custom_path(name)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, suffix=".wav", delete=False) as tmp:
        temporary = Path(tmp.name)
    try:
        result = subprocess.run(
            [str(ffmpeg_path()), "-nostdin", "-loglevel", "error", "-xerror", "-y",
             "-protocol_whitelist", "file", "-format_whitelist", "wav,ogg,mp3,flac,mov,aac,asf,aiff",
             "-i", str(Path(source).resolve()), "-map", "0:a:0", "-map_metadata", "-1",
             "-ac", "1", "-ar", "22050", "-c:a", "pcm_s16le", str(temporary)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if result.returncode:
            raise ValueError("无法读取音频，请选择有效的音频文件。")
        with wave.open(str(temporary), "rb") as sound:
            if not sound.getnframes():
                raise ValueError("音频文件没有可播放的声音数据。")
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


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
