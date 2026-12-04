# coding: utf-8
"""Local microphone and system-loopback audio or desktop video recording."""
from __future__ import annotations

import ctypes
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from bookworm.book_sources.gui import default_download_folder

SAMPLE_RATE = 48000
ES_SYSTEM_REQUIRED = 0x00000001
SCREEN_MODES = ("screen_mic", "screen_system")


def ffmpeg_path():
    if getattr(sys, "frozen", False):
        path = Path(sys._MEIPASS) / "download_converter" / "tools" / "ffmpeg.exe"
    else:
        path = Path(__file__).resolve().parents[1] / "download_converter" / "publish" / "tools" / "ffmpeg.exe"
    if not path.is_file():
        raise FileNotFoundError("录音编码器缺失，请使用完整绿色版。")
    return path


def input_devices(mode):
    import soundcard as sc
    loopback = mode in ("system", "screen_system")
    devices = sc.all_microphones(include_loopback=loopback)
    return [device for device in devices if bool(device.isloopback) == loopback]


def suggested_path(folder=None, mode="mic"):
    folder = Path(folder) if folder else default_download_folder() / "飞船录音"
    # Windows strftime encodes its format with the process locale. Keep the
    # format ASCII-only; append the Chinese filename prefix as Unicode.
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return folder / (f"录屏-{timestamp}.mp4" if mode in SCREEN_MODES
                     else f"录音-{timestamp}.mp3")


def _screen_video_input_args():
    """Capture the Windows desktop, including all visible monitors."""
    return ["-f", "gdigrab", "-framerate", "15", "-draw_mouse", "1", "-i", "desktop"]


class RecorderSession:
    def __init__(self, mode, output, duration_minutes, device_id=None, on_update=None):
        self.mode = mode
        self.output = Path(output)
        self.duration = int(duration_minutes) * 60
        self.device_id = device_id
        self.on_update = on_update or (lambda *_: None)
        self.stop_event = threading.Event()
        self.done_event = threading.Event()
        self.started = None
        self.error = None
        self.part = self.output.with_name(self.output.name + ".part")
        self._thread = None
        self._timer = None
        self._lock = threading.Lock()
        self._finished = False
        self._awake_thread = None
        self._timing_lock = threading.RLock()
        self._timer_generation = 0
        self._active_seconds = 0.0
        self._segment_started = None
        self.paused = False
        self._resume_event = threading.Event()
        self._resume_event.set()
        self._capture_generation = 0
        self._segments_dir = self.output.with_name(self.output.name + ".part.segments")

    def start(self):
        if self.mode not in ("mic", "system", *SCREEN_MODES):
            raise ValueError("不支持的录音来源。")
        suffix = ".mp4" if self.mode in SCREEN_MODES else ".mp3"
        if self.output.suffix.lower() != suffix:
            raise ValueError(f"录制文件必须使用 {suffix} 扩展名。")
        if (self.output.exists() or self.part.exists()
                or (self.mode in SCREEN_MODES and self._segments_dir.exists())):
            raise FileExistsError("目标文件或未完成录音已存在，请换一个文件名。")
        self.output.parent.mkdir(parents=True, exist_ok=True)
        ffmpeg_path()
        try:
            self._arm_timer()
            capture = self._capture_screen if self.mode in SCREEN_MODES else self._capture_device
            self._thread = threading.Thread(target=capture, daemon=True)
            self._thread.start()
        except Exception as exc:
            self._finish(exc)
            raise

    def _arm_timer(self):
        with self._timing_lock:
            self.started = self._segment_started = time.monotonic()
            self._start_timer(self.duration)
        self._awake_thread = threading.Thread(target=self._keep_awake, daemon=True)
        self._awake_thread.start()

    def _start_timer(self, seconds):
        self._timer_generation += 1
        generation = self._timer_generation
        self._timer = threading.Timer(max(0.01, seconds), self._timer_expired, args=(generation,))
        self._timer.daemon = True
        self._timer.start()

    def _timer_expired(self, generation):
        with self._timing_lock:
            if generation != self._timer_generation or self.paused:
                return
            self.stop()

    def active_elapsed(self):
        with self._timing_lock:
            elapsed = self._active_seconds
            if self._segment_started is not None:
                elapsed += time.monotonic() - self._segment_started
            return elapsed

    def pause(self):
        with self._timing_lock:
            if self.started is None or self.stop_event.is_set() or self.done_event.is_set() or self.paused:
                return False
            self._active_seconds += time.monotonic() - self._segment_started
            self._segment_started = None
            self.paused = True
            self._capture_generation += 1
            self._resume_event.clear()
            self._timer_generation += 1
            if self._timer:
                self._timer.cancel()
        self.on_update("paused", "录音已暂停")
        return True

    def resume(self):
        with self._timing_lock:
            if not self.paused or self.stop_event.is_set() or self.done_event.is_set():
                return False
            self._segment_started = time.monotonic()
            self.paused = False
            self._resume_event.set()
            self._start_timer(self.duration - self._active_seconds)
        self.on_update("recording", "录音已继续")
        return True

    def stop(self):
        with self._timing_lock:
            if self.stop_event.is_set():
                return
            if self._segment_started is not None:
                self._active_seconds += time.monotonic() - self._segment_started
                self._segment_started = None
            if self._timer:
                self._timer.cancel()
            self._timer_generation += 1
            self.stop_event.set()
            self._resume_event.set()

    def wait(self, timeout=None):
        return self.done_event.wait(timeout)

    def _keep_awake(self):
        while not self.done_event.is_set():
            if sys.platform == "win32":
                ctypes.windll.kernel32.SetThreadExecutionState(ES_SYSTEM_REQUIRED)
            self.done_event.wait(30)

    def _finish(self, error=None):
        with self._lock:
            if self._finished:
                return
            self._finished = True
        with self._timing_lock:
            if self._segment_started is not None:
                self._active_seconds += time.monotonic() - self._segment_started
                self._segment_started = None
            self._timer_generation += 1
            if self._timer:
                self._timer.cancel()
            self.stop_event.set()
            self._resume_event.set()
        self.error = error
        self.done_event.set()
        self.on_update("error" if error else "done", str(error or self.output))

    def _capture_device(self):
        process = None
        try:
            import soundcard as sc
            device = sc.get_microphone(self.device_id, include_loopback=self.mode == "system")
            if device is None or bool(device.isloopback) != (self.mode == "system"):
                raise RuntimeError("选中的录音设备已断开。")
            channels = min(2, device.channels) if self.mode == "system" else 1
            process = subprocess.Popen(
                [str(ffmpeg_path()), "-hide_banner", "-loglevel", "error", "-f", "f32le",
                 "-ar", str(SAMPLE_RATE), "-ac", str(channels), "-i", "pipe:0",
                 "-codec:a", "libmp3lame", "-qscale:a", "3", "-f", "mp3", "-y", str(self.part)],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self.on_update("recording", "正在录音")
            with device.recorder(samplerate=SAMPLE_RATE, channels=channels, blocksize=4800) as recorder:
                while not self.stop_event.is_set():
                    frames = recorder.record(numframes=4800)
                    if not self.paused:
                        process.stdin.write(frames.astype("float32").tobytes())
            process.stdin.close()
            error_text = process.stderr.read().decode("utf-8", errors="replace")
            if process.wait(timeout=30) != 0:
                raise RuntimeError(error_text or "MP3 编码失败。")
            if not self.part.is_file() or self.part.stat().st_size == 0:
                raise RuntimeError("没有收到可保存的音频。")
            self.part.replace(self.output)
            self._finish()
        except Exception as exc:
            if process and process.poll() is None:
                process.kill()
            self._finish(exc)

    def _capture_screen(self):
        process = None
        try:
            import soundcard as sc

            loopback = self.mode == "screen_system"
            device = sc.get_microphone(self.device_id, include_loopback=loopback)
            if device is None or bool(device.isloopback) != loopback:
                raise RuntimeError("选中的录音设备已断开。")
            channels = min(2, device.channels) if loopback else 1
            self._segments_dir.mkdir()
            segments = []
            while not self.stop_event.is_set():
                self._resume_event.wait()
                if self.stop_event.is_set():
                    break
                generation = self._capture_generation
                segment = self._segments_dir / f"{len(segments) + 1:04d}.mp4"
                command = [
                    str(ffmpeg_path()), "-hide_banner", "-loglevel", "error",
                    *_screen_video_input_args(),
                    "-f", "f32le", "-ar", str(SAMPLE_RATE), "-ac", str(channels),
                    "-i", "pipe:0", "-map", "0:v:0", "-map", "1:a:0",
                    "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                    # The bundled FFmpeg provides MPEG-4 video and AAC, but no libx264.
                    "-c:v", "mpeg4", "-q:v", "5", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "160k", "-shortest",
                    "-f", "mp4", "-y", str(segment),
                ]
                process = subprocess.Popen(
                    command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                self.on_update("recording", "正在录屏")
                wrote_audio = False
                with device.recorder(samplerate=SAMPLE_RATE, channels=channels,
                                     blocksize=4800) as capture:
                    while not self.stop_event.is_set() and generation == self._capture_generation:
                        frames = capture.record(numframes=4800)
                        if not self.paused and generation == self._capture_generation:
                            try:
                                process.stdin.write(frames.astype("float32").tobytes())
                            except BrokenPipeError as exc:
                                detail = process.stderr.read().decode("utf-8", errors="replace")
                                raise RuntimeError(detail or "MP4 编码失败。") from exc
                            wrote_audio = True
                process.stdin.close()
                detail = process.stderr.read().decode("utf-8", errors="replace")
                if process.wait(timeout=30) != 0 and wrote_audio:
                    raise RuntimeError(detail or "MP4 编码失败。")
                process = None
                if wrote_audio:
                    if not segment.is_file() or segment.stat().st_size == 0:
                        raise RuntimeError("没有收到可保存的屏幕画面和声音。")
                    segments.append(segment)
                elif segment.exists():
                    segment.unlink()
            if not segments:
                raise RuntimeError("没有收到可保存的屏幕画面和声音。")
            if len(segments) == 1:
                segments[0].replace(self.part)
            else:
                manifest = self._segments_dir / "segments.txt"
                manifest.write_text("".join(f"file '{item.name}'\n" for item in segments),
                                    encoding="utf-8")
                merged = subprocess.run(
                    [str(ffmpeg_path()), "-hide_banner", "-loglevel", "error",
                     "-f", "concat", "-safe", "0", "-i", str(manifest),
                     "-c", "copy", "-movflags", "+faststart", "-f", "mp4",
                     "-y", str(self.part)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if merged.returncode != 0:
                    raise RuntimeError(merged.stderr.decode("utf-8", errors="replace")
                                       or "录屏片段合并失败。")
            if not self.part.is_file() or self.part.stat().st_size == 0:
                raise RuntimeError("录屏文件为空。")
            self.part.rename(self.output)
            try:
                for segment in segments:
                    segment.unlink(missing_ok=True)
                if len(segments) > 1:
                    manifest.unlink(missing_ok=True)
                self._segments_dir.rmdir()
            except OSError:
                # The completed MP4 is already safe; only known temporary files are removed.
                pass
            self._finish()
        except Exception as exc:
            if process and process.poll() is None:
                process.kill()
                process.wait()
            self._finish(exc)
