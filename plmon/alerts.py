"""ロス率しきい値の判定とデスクトップ通知。"""

import base64
import os
import shutil
import subprocess
import threading
import time
from collections import deque, namedtuple

from . import core

AlertEvent = namedtuple("AlertEvent", "kind target_id label loss threshold ts")
RAISED, CLEARED = "raised", "cleared"


class AlertMonitor:
    """ターゲットごとのアラート状態を管理する（UI スレッドから呼ぶ想定）。

    - 直近N回の損失率がしきい値以上になったら RAISED
    - しきい値 × clear_factor 未満まで下がったら CLEARED（しきい値付近でのバタつき防止）
    - 直近のサンプル数が min_samples 未満のうちは判定しない（1回目のロスで 100% にならないように）
    """

    def __init__(self, threshold=5.0, min_samples=10, clear_factor=0.5, history=500):
        self.threshold = threshold
        self.min_samples = min_samples
        self.clear_factor = clear_factor
        self.active = {}  # target_id -> 発生時の AlertEvent
        self.history = deque(maxlen=history)

    def evaluate(self, target_id, label, snap, now=None):
        """統計スナップショットを評価し、状態が変われば AlertEvent を返す。"""
        now = time.time() if now is None else now
        loss = snap["recent_loss"]
        if target_id not in self.active:
            if snap["recent_n"] >= self.min_samples and loss >= self.threshold:
                ev = AlertEvent(RAISED, target_id, label, loss, self.threshold, now)
                self.active[target_id] = ev
                self.history.append(ev)
                return ev
        elif loss < self.threshold * self.clear_factor:
            del self.active[target_id]
            ev = AlertEvent(CLEARED, target_id, label, loss, self.threshold, now)
            self.history.append(ev)
            return ev
        return None

    def forget(self, target_id):
        """ターゲット削除・統計リセット時。通知は出さない。"""
        self.active.pop(target_id, None)

    def clear(self):
        self.active.clear()


def describe(ev):
    if ev.kind == RAISED:
        return (f"パケットロス警告: {ev.label}",
                f"直近の損失率が {ev.loss:.1f}% になりました（しきい値 {ev.threshold:g}%）")
    return (f"復旧: {ev.label}", f"直近の損失率が {ev.loss:.1f}% に下がりました")


# --------------------------------------------------------------------------
# デスクトップ通知（タイトル・本文はコマンド文字列に埋め込まず、環境変数 / argv で渡す）
# --------------------------------------------------------------------------
_PS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
try {
  [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
  $xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
  $texts = $xml.GetElementsByTagName('text')
  $texts.Item(0).AppendChild($xml.CreateTextNode($env:PLM_TITLE)) > $null
  $texts.Item(1).AppendChild($xml.CreateTextNode($env:PLM_MESSAGE)) > $null
  $appId = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
  [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show([Windows.UI.Notifications.ToastNotification]::new($xml))
} catch {
  Add-Type -AssemblyName System.Windows.Forms, System.Drawing
  $icon = New-Object System.Windows.Forms.NotifyIcon
  $icon.Icon = [System.Drawing.SystemIcons]::Warning
  $icon.Visible = $true
  $icon.ShowBalloonTip(10000, $env:PLM_TITLE, $env:PLM_MESSAGE, 'Warning')
  Start-Sleep -Seconds 8
  $icon.Dispose()
}
"""

_OSA_SCRIPT = ["-e", "on run argv",
               "-e", "display notification (item 2 of argv) with title (item 1 of argv) sound name \"Basso\"",
               "-e", "end run"]


def notification_command(title, message, system=core.SYSTEM, which=shutil.which):
    """(cmd, extra_env) を返す。通知手段が無ければ None。"""
    title, message = str(title)[:200], str(message)[:500]
    if system == "Windows":
        encoded = base64.b64encode(_PS_SCRIPT.encode("utf-16-le")).decode("ascii")
        cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
               "-WindowStyle", "Hidden", "-EncodedCommand", encoded]
        return cmd, {"PLM_TITLE": title, "PLM_MESSAGE": message}
    if system == "Darwin":
        return ["osascript", *_OSA_SCRIPT, title, message], {}
    if which("notify-send"):
        return ["notify-send", "-a", "Packet Loss Monitor", "-u", "critical", "--",
                title, message], {}
    return None


def send_notification(title, message, on_done=None):
    """バックグラウンドで通知を送る（UI スレッドをブロックしない）。on_done(ok: bool)。"""
    spec = notification_command(title, message)
    if spec is None:
        if on_done:
            on_done(False)
        return None
    cmd, extra_env = spec

    def work():
        kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                  "stderr": subprocess.DEVNULL, "timeout": 20,
                  "env": dict(os.environ, **extra_env)}
        if core.IS_WINDOWS:
            kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
        try:
            ok = subprocess.run(cmd, **kwargs).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        if on_done:
            on_done(ok)

    th = threading.Thread(target=work, name="notify", daemon=True)
    th.start()
    return th
