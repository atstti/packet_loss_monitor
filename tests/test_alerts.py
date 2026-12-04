import base64

import pytest

from plmon import alerts
from plmon.alerts import CLEARED, RAISED, AlertMonitor


def snap(loss, n=100):
    return {"recent_loss": loss, "recent_n": n}


def test_raise_and_clear_with_hysteresis():
    m = AlertMonitor(threshold=5, min_samples=10, clear_factor=0.5)
    assert m.evaluate("a", "A", snap(4.9)) is None
    ev = m.evaluate("a", "A", snap(5.0), now=100)
    assert ev.kind == RAISED and ev.loss == 5.0 and ev.ts == 100
    assert "a" in m.active
    # 発報中は繰り返し通知しない
    assert m.evaluate("a", "A", snap(50)) is None
    # しきい値を下回っても、半分未満になるまでは復旧しない
    assert m.evaluate("a", "A", snap(3.0)) is None
    ev = m.evaluate("a", "A", snap(2.4))
    assert ev.kind == CLEARED and "a" not in m.active
    assert [e.kind for e in m.history] == [RAISED, CLEARED]


def test_min_samples():
    m = AlertMonitor(threshold=5, min_samples=10)
    assert m.evaluate("a", "A", snap(100, n=1)) is None  # 1回目のロスだけで発報しない
    assert m.evaluate("a", "A", snap(100, n=10)).kind == RAISED


def test_targets_are_independent_and_forget():
    m = AlertMonitor(threshold=10, min_samples=1)
    assert m.evaluate("a", "A", snap(20)).kind == RAISED
    assert m.evaluate("b", "B", snap(0)) is None
    m.forget("a")
    assert m.active == {}
    assert m.evaluate("a", "A", snap(20)).kind == RAISED  # 忘れた後は再発報できる


def test_describe():
    title, msg = alerts.describe(alerts.AlertEvent(RAISED, "a", "8.8.8.8", 12.0, 5, 0))
    assert "8.8.8.8" in title and "12.0%" in msg and "5%" in msg
    assert alerts.describe(alerts.AlertEvent(CLEARED, "a", "x", 0, 5, 0))[0].startswith("復旧")


EVIL = '"; rm -rf ~; echo "$(whoami)\'`'


def test_windows_command_does_not_embed_text():
    cmd, env = alerts.notification_command(EVIL, "本文", system="Windows")
    assert cmd[0] == "powershell.exe" and "-EncodedCommand" in cmd
    script = base64.b64decode(cmd[-1]).decode("utf-16-le")
    assert EVIL not in script and "本文" not in script
    assert env == {"PLM_TITLE": EVIL, "PLM_MESSAGE": "本文"}


def test_mac_command_passes_argv():
    cmd, env = alerts.notification_command(EVIL, "msg", system="Darwin")
    assert cmd[0] == "osascript" and cmd[-2:] == [EVIL, "msg"]
    assert all(EVIL not in part for part in cmd[:-2])


def test_linux_command_uses_double_dash():
    cmd, _ = alerts.notification_command("-u low", "--help", system="Linux",
                                         which=lambda n: "/usr/bin/notify-send")
    assert cmd[cmd.index("--") + 1:] == ["-u low", "--help"]


def test_linux_without_notify_send():
    assert alerts.notification_command("t", "m", system="Linux", which=lambda n: None) is None


def test_send_notification_reports_failure(monkeypatch):
    monkeypatch.setattr(alerts, "notification_command", lambda *a, **k: (["false"], {}))
    got = []
    alerts.send_notification("t", "m", on_done=got.append).join(5)
    assert got == [False]
    monkeypatch.setattr(alerts, "notification_command", lambda *a, **k: None)
    alerts.send_notification("t", "m", on_done=got.append)
    assert got == [False, False]
