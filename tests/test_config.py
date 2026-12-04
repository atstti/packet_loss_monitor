import json
import os

import pytest

from plmon import config
from plmon.core import Target


def test_roundtrip(tmp_path):
    cfg = config.defaults()
    cfg["targets"] = [
        config.target_to_dict(Target("8.8.8.8", "ICMP", interval=0.5, timeout_ms=800)),
        config.target_to_dict(Target("::1", "TCP", 22, interval=2, timeout_ms=3000)),
    ]
    cfg["alert"]["threshold"] = 2.5
    cfg["log"].update(enabled=True, dir=str(tmp_path / "ログ"), retention_days=30)
    cfg["graph"] = {"unit": "minutes", "span": 15, "overlay": True}
    p = tmp_path / "sub" / "config.json"
    config.save(p, cfg)
    loaded, warnings = config.load(p)
    assert warnings == []
    assert loaded == cfg
    assert "ログ" in p.read_text(encoding="utf-8")  # 日本語パスをそのまま保存
    assert [f for f in os.listdir(p.parent) if f.startswith(".config-")] == []  # 一時ファイルが残らない


def test_missing_file_gives_defaults(tmp_path):
    cfg, warnings = config.load(tmp_path / "none.json")
    assert cfg == config.defaults() and warnings == []


def test_broken_json(tmp_path):
    p = tmp_path / "c.json"
    p.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        config.load(p)


def test_invalid_targets_are_skipped_with_warnings():
    cfg, warnings = config.validate({"targets": [
        {"host": "-c 100", "mode": "ICMP"},            # オプション注入
        {"host": "--help", "mode": "TCP", "port": 80},
        {"host": "ok.example", "mode": "UDP"},
        {"host": "ok.example", "mode": "TCP", "port": 70000},
        {"host": "ok.example", "mode": "TCP", "port": True},
        {"host": 123},
        "not a dict",
        {"host": "ok.example", "mode": "TCP", "port": 80, "interval": 0.01, "timeout_ms": 99999},
        {"host": "ok.example", "mode": "TCP", "port": 80},  # 重複
        {"host": "ok.example", "mode": "TCP", "port": 81},  # ポート違いは別物
    ]})
    assert cfg["targets"] == [
        {"host": "ok.example", "mode": "TCP", "port": 80, "interval": 0.2, "timeout_ms": 10000},
        {"host": "ok.example", "mode": "TCP", "port": 81, "interval": 1.0, "timeout_ms": 1000},
    ]
    assert len(warnings) == 8


def test_bad_types_fall_back_to_defaults():
    cfg, _ = config.validate({
        "targets": "x", "window": "abc", "autostart": "yes",
        "alert": {"threshold": float("nan"), "notify": 1},
        "log": {"dir": "", "retention_days": -5},
        "graph": {"unit": "hours", "span": 999},
    })
    d = config.defaults()
    assert cfg["targets"] == [] and cfg["window"] == 100 and cfg["autostart"] is False
    assert cfg["alert"] == d["alert"]
    assert cfg["log"]["dir"] == d["log"]["dir"] and cfg["log"]["retention_days"] == 0
    assert cfg["graph"] == {"unit": "count", "span": 120, "overlay": False}


def test_span_must_match_unit():
    cfg, _ = config.validate({"graph": {"unit": "minutes", "span": 600}})
    assert cfg["graph"]["span"] in config.SPAN_CHOICES["minutes"]


def test_not_a_dict():
    with pytest.raises(ValueError):
        config.validate([1, 2])


def test_bom_tolerated(tmp_path):
    p = tmp_path / "c.json"
    p.write_bytes(b"\xef\xbb\xbf" + json.dumps({"window": 50}).encode())
    assert config.load(p)[0]["window"] == 50


def test_config_dir_per_os(monkeypatch):
    monkeypatch.setattr(config.core, "IS_WINDOWS", True)
    monkeypatch.setenv("APPDATA", r"C:\Users\u\AppData\Roaming")
    assert config.config_dir().endswith("PacketLossMonitor")
    assert config.config_dir().startswith(r"C:\Users\u\AppData\Roaming")
