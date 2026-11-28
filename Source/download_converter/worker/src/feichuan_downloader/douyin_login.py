"""Live verification in the dedicated profile; protocol carries only booleans/text."""
from __future__ import annotations

import time
from typing import Any

from .chromium_session import ChromiumSession
from .douyin_session import DouyinSessionProvider
from .douyin_enumerator import _OPEN_LOGIN_EXPRESSION

_SELF_PAGE = "https://www.douyin.com/user/self"
# Let the official page make its own same-origin request. No cookie export,
# signing implementation, account data, or raw response crosses this boundary.
_STATUS_EXPRESSION = r"""
(async () => {
  if (location.origin !== 'https://www.douyin.com') return 'unknown';
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), 8000);
  try {
    const response = await fetch('/aweme/v1/web/user/profile/self/?aid=6383', {
      credentials: 'include', cache: 'no-store', signal: abort.signal
    });
    if (!response.ok) return 'unknown';
    const data = await response.json();
    if (data.status_code === 0 && data.user && data.user.sec_uid) return 'logged_in';
    if (data.status_code === 8 && !data.user) return 'logged_out';
    return 'unknown';
  } catch (_) { return 'unknown'; }
  finally { clearTimeout(timer); }
})()
"""


class DouyinLoginChecker:
    def __init__(self, *, quiet_provider=None, login_provider=None,
                 check_timeout=20.0, login_timeout=600.0):
        self.quiet_provider = quiet_provider or DouyinSessionProvider(
            chromium_factory=lambda: ChromiumSession(
                headless=True, incognito=False, persistent_douyin_profile=True))
        self.login_provider = login_provider or DouyinSessionProvider(interactive_login=True)
        self.check_timeout = check_timeout
        self.login_timeout = login_timeout

    @staticmethod
    def _cancel(cancel_event):
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("抖音登录检查已取消。")

    @staticmethod
    def _probe(client: Any) -> str:
        try:
            result = client.command("Runtime.evaluate", {
                "expression": _STATUS_EXPRESSION, "awaitPromise": True,
                "returnByValue": True}, timeout=10)
            value = result.get("result", {}).get("value")
            return value if value in {"logged_in", "logged_out"} else "unknown"
        except Exception:
            return "unknown"

    def _wait(self, cancel_event, seconds=2.0):
        if cancel_event is not None:
            cancel_event.wait(seconds)
        else:
            time.sleep(seconds)
        self._cancel(cancel_event)

    def check(self, *, cancel_event=None, on_progress=None):
        notify = on_progress or (lambda _message: None)
        self._cancel(cancel_event)
        notify("正在实时检查抖音专用登录状态。")
        state = "unknown"
        with self.quiet_provider.open(_SELF_PAGE, cancel_event=cancel_event) as session:
            deadline = time.monotonic() + self.check_timeout
            while time.monotonic() < deadline:
                self._cancel(cancel_event)
                state = self._probe(session.client)
                if state != "unknown":
                    break
                self._wait(cancel_event)
        self._cancel(cancel_event)
        if state == "logged_in":
            return {"logged_in": True, "message": "抖音已登录，专用登录状态有效。"}
        if state != "logged_out":
            raise RuntimeError("暂时无法确认抖音登录状态，请检查网络后重试；未将网络错误判断为登录过期。")
        notify("抖音未登录或登录已过期，请在打开的官方窗口完成登录。")
        with self.login_provider.open(_SELF_PAGE, cancel_event=cancel_event) as session:
            deadline = time.monotonic() + self.login_timeout
            opened = False
            while time.monotonic() < deadline:
                self._cancel(cancel_event)
                if bool(getattr(session.client, "closed", False)):
                    raise RuntimeError("登录窗口已关闭，尚未确认登录，请重新点击检查抖音登录状态。")
                state = self._probe(session.client)
                if state == "logged_in":
                    return {"logged_in": True, "message": "抖音登录成功，已实时确认专用登录状态有效。"}
                if state == "logged_out" and not opened:
                    response = session.client.command("Runtime.evaluate", {
                        "expression": _OPEN_LOGIN_EXPRESSION, "returnByValue": True}, timeout=5)
                    opened = bool(response.get("result", {}).get("value"))
                self._wait(cancel_event)
        raise RuntimeError("等待抖音登录超时，尚未确认登录，请重新点击检查抖音登录状态。")
