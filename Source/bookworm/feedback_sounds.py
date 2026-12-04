"""Play the user-approved short cues without changing an operation's result."""

import os
import json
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
    "wechat_started": "20_微信助手已启动.wav",
    "book_sources_imported": "21_书源导入完成.wav",
    "ai_sent": "22_DeepSeek发送成功.wav",
    "downloader_failure": "23_下载工具任务失败.wav",
    "application_exit": "24_飞船工具箱退出.wav",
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
    **READING_CUES,
}
CUE_LABELS = {name: CUE_LABELS[name] for name in (
    "ebook_success", "ebook_failure", "music_success", "music_failure",
    "downloader_complete", "task_failure", "forum_post_success",
    "forum_post_failure", "forum_reply_success", "forum_reply_failure",
    "forum_checkin_success", "recording_start", "recording_pause",
    "recording_resume", "recording_saved", "ai_answer", "ai_timeout",
    "wechat_started", "book_sources_imported", "ai_sent",
    "downloader_failure", "ready", "close_document", "navigation",
    "structured_navigation", "pagination", "image", "section_start",
    "section_end", "pinning", "has_note", "clipboard", "invalid",
    "ocr_start", "ocr_end", "application_exit",
)}


def default_path(name):
    if name in READING_CUES:
        return app_path("resources", "soundfiles", f"{name}.wav")
    return app_path("resources", "feedback", CUES[name])


def enabled_settings_path():
    return data_path("config", "sound_effects_enabled.json")


def _enabled_names(*, strict=False):
    path = enabled_settings_path()
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or any(
            key not in CUE_LABELS or flag is not True for key, flag in value.items()
        ):
            raise ValueError("音效启用设置格式无效")
        return set(value)
    except FileNotFoundError:
        return set()
    except (OSError, ValueError) as error:
        if strict:
            raise ValueError(f"无法读取音效启用设置：{error}") from error
        return set()


def is_enabled(name):
    if name not in CUE_LABELS:
        raise KeyError(name)
    return name in _enabled_names()


def set_enabled(name, enabled):
    if name not in CUE_LABELS:
        raise KeyError(name)
    names = _enabled_names(strict=True)
    if enabled:
        names.add(name)
    else:
        names.discard(name)
    destination = enabled_settings_path()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=destination.parent, suffix=".json",
        delete=False,
    ) as stream:
        temporary = Path(stream.name)
        json.dump({key: True for key in CUE_LABELS if key in names}, stream)
    try:
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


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


def play_cue(name, *, wait=False, force=False):
    try:
        if not force and not is_enabled(name):
            return
        path = cue_path(name)
        if path is None:
            return
        flags = _FLAGS & ~winsound.SND_ASYNC if wait else _FLAGS
        winsound.PlaySound(str(path), flags)
    except (OSError, RuntimeError):
        # A missing or unavailable sound must never turn success into failure.
        pass


def play_success():
    play_cue("ebook_success")


def play_failure():
    play_cue("task_failure")
