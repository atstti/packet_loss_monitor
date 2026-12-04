import threading
import time

from plmon import core
from plmon.core import ProbeResult, Stats, Target


def test_stats_basic():
    s = Stats(window=4)
    for r in [10, None, 20, None, None, 30]:
        s.add(r)
    snap = s.snapshot()
    assert snap["sent"] == 6 and snap["lost"] == 3
    assert snap["loss"] == 50.0
    assert snap["avg"] == 20.0 and snap["min"] == 10 and snap["max"] == 30
    assert snap["max_burst"] == 2 and snap["consecutive_lost"] == 0
    assert snap["recent_n"] == 4 and snap["recent_loss"] == 50.0  # 直近4回: 20, None, None, 30
    assert snap["last"] == 30 and snap["last_ok"] is True
    assert snap["jitter"] == (10 + 10) / 2  # 10->20, 20->30（ロスをまたいで連続値の差）


def test_stats_empty_and_reset():
    s = Stats()
    snap = s.snapshot()
    assert snap["sent"] == 0 and snap["loss"] == 0 and snap["avg"] is None
    assert snap["last_ok"] is None
    s.add(None)
    assert s.snapshot()["last_ok"] is False
    s.reset()
    assert s.snapshot()["sent"] == 0 and s.history_copy() == []


def test_set_window_keeps_latest():
    s = Stats(window=10)
    for r in [None] * 5 + [1] * 5:
        s.add(r)
    s.set_window(5)
    assert s.snapshot()["recent_loss"] == 0.0
    s.set_window(10)
    s.add(None)
    assert s.snapshot()["recent_n"] == 6


def test_history_copy_and_since():
    s = Stats()
    for i in range(10):
        s.add(i, ts=1000 + i)
    assert [ts for ts, _ in s.history_copy(3)] == [1007, 1008, 1009]
    assert s.history_copy(0) == []
    assert len(s.history_copy()) == 10
    assert [ts for ts, _ in s.history_since(1005.5)] == [1006, 1007, 1008, 1009]
    assert len(s.history_since(0)) == 10 and s.history_since(2000) == []


def test_history_is_bounded():
    s = Stats()
    for i in range(Stats.MAX_HISTORY + 1):
        s.add(1, ts=i)
    assert len(s.history_copy()) == Stats.MAX_HISTORY + 1 - Stats.TRIM
    assert s.snapshot()["sent"] == Stats.MAX_HISTORY + 1


def test_stats_thread_safety():
    s = Stats(window=50)

    def writer():
        for i in range(2000):
            s.add(None if i % 7 == 0 else 1.0)

    ths = [threading.Thread(target=writer) for _ in range(4)]
    for th in ths:
        th.start()
    for _ in range(200):
        s.snapshot()
        s.history_copy(10)
    for th in ths:
        th.join()
    assert s.snapshot()["sent"] == 8000


# ---- Target のスレッド制御 ----
def wait_until(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_target_runs_and_calls_back(monkeypatch):
    monkeypatch.setattr(core, "ping_once", lambda h, t: ProbeResult(5.0, None))
    got = []
    t = Target("example.com", interval=0.2)
    t.start(on_result=lambda tgt, ts, res: got.append(res))
    assert wait_until(lambda: len(got) >= 2)
    t.stop()
    assert t.stats.snapshot()["sent"] >= 2


def test_restart_while_probe_in_flight(monkeypatch):
    """不具合修正: 応答待ち中に停止→即再開しても測定が止まらない。"""
    def slow(h, timeout):
        time.sleep(0.5)
        return ProbeResult(None, "timeout")
    monkeypatch.setattr(core, "ping_once", slow)
    t = Target("example.com", interval=0.2)
    t.start()
    time.sleep(0.1)
    t.stop()
    t.start()
    assert t.running
    assert wait_until(lambda: t.stats.snapshot()["sent"] >= 2)
    t.stop()


def test_stopped_thread_does_not_record(monkeypatch):
    def slow(h, timeout):
        time.sleep(0.3)
        return ProbeResult(1.0, None)
    monkeypatch.setattr(core, "ping_once", slow)
    t = Target("example.com", interval=0.2)
    t.start()
    time.sleep(0.1)
    t.stop()
    time.sleep(0.5)
    assert t.stats.snapshot()["sent"] == 0  # 停止後に返ってきた結果は捨てる


def test_probe_exception_does_not_kill_thread(monkeypatch):
    n = []

    def boom(h, timeout):
        n.append(1)
        raise RuntimeError("x")
    monkeypatch.setattr(core, "ping_once", boom)
    t = Target("example.com", interval=0.2)
    t.start()
    assert wait_until(lambda: t.stats.snapshot()["lost"] >= 2)
    assert t.running
    t.stop()


def test_update_settings_restarts(monkeypatch):
    monkeypatch.setattr(core, "ping_once", lambda h, t: ProbeResult(1.0, None))
    t = Target("example.com", interval=60)
    t.start()
    assert wait_until(lambda: t.stats.snapshot()["sent"] == 1)
    t.update_settings(interval=0.2, timeout_ms=500)  # 60秒待ちのままにならない
    assert t.interval == 0.2 and t.timeout_ms == 500
    assert wait_until(lambda: t.stats.snapshot()["sent"] >= 3)
    t.stop()
