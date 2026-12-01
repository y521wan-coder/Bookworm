# coding: utf-8
"""Local audio recording. No microphone is opened for either internal mode."""
from __future__ import annotations

import ctypes
import os
import secrets
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from bookworm.book_sources.gui import default_download_folder

SAMPLE_RATE = 48000
ES_SYSTEM_REQUIRED = 0x00000001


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
    devices = sc.all_microphones(include_loopback=(mode == "system"))
    return [device for device in devices if bool(device.isloopback) == (mode == "system")]


def suggested_path(folder=None):
    folder = Path(folder) if folder else default_download_folder() / "飞船录音"
    # Windows strftime encodes its format with the process locale. Keep the
    # format ASCII-only; append the Chinese filename prefix as Unicode.
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return folder / f"录音-{timestamp}.mp3"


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
        self.server = None
        self.token = secrets.token_urlsafe(24)
        self.part = self.output.with_name(self.output.name + ".part")
        self._thread = None
        self._timer = None
        self._lock = threading.Lock()
        self._finished = False
        self._browser_ready = False
        self._conversion_started = False
        self._browser_encoder = None
        self._received_bytes = 0
        self._awake_thread = None
        self._timing_lock = threading.RLock()
        self._timer_generation = 0
        self._active_seconds = 0.0
        self._segment_started = None
        self.paused = False

    def start(self):
        if self.output.suffix.lower() != ".mp3":
            raise ValueError("录音文件必须使用 .mp3 扩展名。")
        if self.output.exists() or self.part.exists():
            raise FileExistsError("目标文件或未完成录音已存在，请换一个文件名。")
        self.output.parent.mkdir(parents=True, exist_ok=True)
        ffmpeg_path()
        try:
            if self.mode == "tab":
                self._start_browser()
            else:
                self._arm_timer()
                self._thread = threading.Thread(target=self._capture_device, daemon=True)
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
        if self.mode == "tab":
            if not self._browser_ready:
                self._finish(RuntimeError("尚未选择录音标签页。"))
            else:
                timer = threading.Timer(15, self._browser_stop_timeout)
                timer.daemon = True
                timer.start()

    def _browser_stop_timeout(self):
        if not self.done_event.is_set():
            self._convert_browser()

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
        self.error = error
        if error and self._browser_encoder and self._browser_encoder.poll() is None:
            self._browser_encoder.kill()
        self.done_event.set()
        self.on_update("error" if error else "done", str(error or self.output))
        if self.server:
            threading.Thread(target=self.server.shutdown, daemon=True).start()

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

    def _start_browser(self):
        session = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def _authorized(self):
                return self.headers.get("X-Recorder-Token") == session.token

            def do_GET(self):
                if self.path == "/":
                    page = BROWSER_PAGE.replace("__TOKEN__", session.token).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(page)
                elif self.path == "/state" and self._authorized():
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"stop" if session.stop_event.is_set() else b"pause" if session.paused else b"run")
                else:
                    self.send_error(404)

            def do_POST(self):
                if not self._authorized() or self.path not in ("/chunk", "/finish", "/error", "/ready"):
                    self.send_error(403)
                    return
                size = int(self.headers.get("Content-Length", "0"))
                if size > 16 * 1024 * 1024:
                    self.send_error(413)
                    return
                data = self.rfile.read(size)
                try:
                    if self.path == "/ready":
                        session._browser_ready = True
                        session._arm_timer()
                        session.on_update("recording", "正在录制选中的浏览器标签页")
                    elif self.path == "/chunk":
                        with session._lock:
                            session._browser_encoder.stdin.write(data)
                            session._received_bytes += len(data)
                    elif self.path == "/finish":
                        threading.Thread(target=session._convert_browser, daemon=True).start()
                    else:
                        session._finish(RuntimeError(data.decode("utf-8", errors="replace")))
                    self.send_response(204)
                    self.end_headers()
                except Exception as exc:
                    session._finish(exc)
                    self.send_error(500)

        self._browser_encoder = subprocess.Popen(
            [str(ffmpeg_path()), "-hide_banner", "-loglevel", "error", "-f", "webm",
             "-i", "pipe:0", "-vn", "-codec:a", "libmp3lame", "-qscale:a", "3",
             "-f", "mp3", "-y", str(self.part)],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        port = self.server.server_address[1]
        url = f"http://127.0.0.1:{port}/"
        self._open_browser(url)
        self.on_update("waiting", "请在浏览器中选择要录制的标签页，并勾选分享音频。")

    def _open_browser(self, url):
        chrome = Path(os.environ.get("PROGRAMFILES", "C:\\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if chrome.is_file():
            subprocess.Popen([str(chrome), url])
        else:
            webbrowser.open(url)

    def _convert_browser(self):
        with self._lock:
            if self._conversion_started or self._finished:
                return
            self._conversion_started = True
        try:
            with self._lock:
                if not self._browser_ready or self._received_bytes == 0:
                    raise RuntimeError("未收到标签页音频。")
                self._browser_encoder.stdin.close()
            error_text = self._browser_encoder.stderr.read().decode("utf-8", errors="replace")
            if self._browser_encoder.wait(timeout=30) != 0 or not self.part.is_file() or self.part.stat().st_size == 0:
                raise RuntimeError(error_text or "录音编码失败。")
            self.part.replace(self.output)
            self._finish()
        except Exception as exc:
            self._finish(exc)


BROWSER_PAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>飞船工具箱：标签页内录</title>
<h1>飞船工具箱：标签页内录</h1><p>按“选择标签页并开始”，选择正在播放节目的标签页，勾选分享标签页音频。录音期间保持此页面打开。</p>
<button id="start">选择标签页并开始</button> <button id="stop" disabled>停止并保存</button>
<p id="status" role="status" aria-live="polite">等待选择标签页</p>
<script>
const token='__TOKEN__', status=document.querySelector('#status');
 const send=async(path,data=new Blob())=>{const response=await fetch(path,{method:'POST',headers:{'X-Recorder-Token':token},body:data});if(!response.ok)throw Error('录音数据写入失败');};
 let stream, recorder, pending=Promise.resolve(), stopping=false;
 async function hasSound(audio){
   const context=new AudioContext(), source=context.createMediaStreamSource(new MediaStream([audio]));
   const analyser=context.createAnalyser();source.connect(analyser);
   const samples=new Uint8Array(analyser.fftSize), until=Date.now()+15000;
   try{while(Date.now()<until){analyser.getByteTimeDomainData(samples);
     if(samples.some(value=>Math.abs(value-128)>3))return true;
     await new Promise(resolve=>setTimeout(resolve,100));}
     return false;
   }finally{source.disconnect();await context.close();}
 }
async function stop(){if(stopping)return;stopping=true;if(recorder&&recorder.state!=='inactive')recorder.stop();else if(stream)stream.getTracks().forEach(t=>t.stop());}
document.querySelector('#start').onclick=async()=>{try{
 stream=await navigator.mediaDevices.getDisplayMedia({video:true,audio:{suppressLocalAudioPlayback:true},systemAudio:'exclude'});
 const audio=stream.getAudioTracks()[0], video=stream.getVideoTracks()[0];
 if(!audio||video.getSettings().displaySurface!=='browser')throw Error('请选择浏览器标签页并勾选分享标签页音频。');
 if(audio.getSettings().suppressLocalAudioPlayback!==true)throw Error('此浏览器未确认已停止本机播放，请勿在睡觉时录制。');
 status.textContent='正在确认所选标签页有声音，请先播放节目...';
 if(!await hasSound(audio))throw Error('15 秒内没有收到标签页声音，请先播放节目后重试。');
 const audioOnly=new MediaStream([audio]);
 recorder=new MediaRecorder(audioOnly,{mimeType:'audio/webm;codecs=opus'});
 recorder.ondataavailable=e=>{if(e.data.size)pending=pending.then(()=>send('/chunk',e.data));};
 recorder.onstop=async()=>{try{await pending;await send('/finish');status.textContent='已停止，正在保存 MP3。';}catch(e){status.textContent='保存失败：'+e.message;}stream.getTracks().forEach(t=>t.stop());};
 video.onended=stop;
 await send('/ready');recorder.start(1000);
 document.querySelector('#start').disabled=true;document.querySelector('#stop').disabled=false;
 status.textContent='录音中；此标签页已停止向喇叭播放声音。';
 setInterval(async()=>{try{const r=await fetch('/state',{headers:{'X-Recorder-Token':token}});const desired=await r.text();
   if(desired==='stop')stop();
   else if(desired==='pause'&&recorder.state==='recording'){recorder.pause();status.textContent='录音已暂停';}
   else if(desired==='run'&&recorder.state==='paused'){recorder.resume();status.textContent='录音已继续';}
 }catch(e){}},1000);
 }catch(e){if(stream)stream.getTracks().forEach(t=>t.stop());status.textContent='未开始录音：'+e.message;await send('/error',new Blob([e.message]));}};
document.querySelector('#stop').onclick=stop;
</script></html>"""
