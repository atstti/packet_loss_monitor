"""設定の保存と復元（JSON）。読み込み時はすべての値を検証する。"""

import copy
import json
import os
import tempfile

from . import core
from .csvlog import default_log_dir

CONFIG_VERSION = 1
APP_DIR_NAME = "PacketLossMonitor"

GRAPH_UNITS = ("count", "minutes")
SPAN_CHOICES = {"count": (60, 120, 300, 600), "minutes": (1, 5, 15, 30, 60, 180)}


def defaults():
    return {
        "version": CONFIG_VERSION,
        "targets": [
            {"host": "8.8.8.8", "mode": "ICMP", "port": 443, "interval": 1.0, "timeout_ms": 1000},
            {"host": "1.1.1.1", "mode": "ICMP", "port": 443, "interval": 1.0, "timeout_ms": 1000},
        ],
        "window": 100,
        "autostart": False,
        "alert": {"threshold": 5.0, "notify": True, "sound": False},
        "log": {"enabled": False, "dir": default_log_dir(), "retention_days": 0},
        "graph": {"unit": "count", "span": 120, "overlay": False},
    }


def config_dir():
    if core.IS_WINDOWS:
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, APP_DIR_NAME)
    if core.IS_MAC:
        return os.path.join(os.path.expanduser("~"), "Library", "Application Support", APP_DIR_NAME)
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "packet-loss-monitor")


def default_config_path():
    return os.path.join(config_dir(), "config.json")


def target_to_dict(t):
    return {"host": t.host, "mode": t.mode, "port": t.port,
            "interval": t.interval, "timeout_ms": t.timeout_ms}


# --------------------------------------------------------------------------
# 検証
# --------------------------------------------------------------------------
def _num(value, default, lo, hi, cast=float):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if v != v or isinstance(value, bool):  # NaN / bool は不正
        return default
    return cast(min(hi, max(lo, v)))


def _bool(value, default):
    return value if isinstance(value, bool) else default


def validate_target(d):
    """dict -> 正規化した dict。不正なら ValueError。"""
    if not isinstance(d, dict):
        raise ValueError("ターゲットの形式が不正です")
    host, mode = d.get("host"), d.get("mode", "ICMP")
    if mode not in core.MODES:
        raise ValueError(f"測定方式が不正です: {mode!r}")
    if not isinstance(host, str) or not core.valid_host(host):
        raise ValueError(f"ホスト名／IPアドレスが不正です: {host!r}")
    port = core.parse_port(d.get("port", 443))  # bool / 文字列 / 範囲外は ValueError
    return {
        "host": host,
        "mode": mode,
        "port": port,
        "interval": _num(d.get("interval"), 1.0, core.MIN_INTERVAL, core.MAX_INTERVAL),
        "timeout_ms": _num(d.get("timeout_ms"), 1000, core.MIN_TIMEOUT, core.MAX_TIMEOUT, int),
    }


def validate(data):
    """読み込んだ JSON -> (正規化した設定, 警告メッセージのリスト)。"""
    if not isinstance(data, dict):
        raise ValueError("設定ファイルの形式が不正です")
    cfg, warnings = defaults(), []

    targets, seen = [], set()
    raw_targets = data.get("targets", [])
    if not isinstance(raw_targets, list):
        warnings.append("targets がリストではないため無視しました")
        raw_targets = []
    for i, raw in enumerate(raw_targets, 1):
        try:
            t = validate_target(raw)
        except ValueError as e:
            warnings.append(f"ターゲット{i}: {e}（読み飛ばしました）")
            continue
        key = (t["host"], t["mode"], t["port"] if t["mode"] == "TCP" else None)
        if key in seen:
            warnings.append(f"ターゲット{i}: {t['host']} が重複しているため読み飛ばしました")
            continue
        seen.add(key)
        targets.append(t)
    cfg["targets"] = targets

    cfg["window"] = _num(data.get("window"), 100, 10, 5000, int)
    cfg["autostart"] = _bool(data.get("autostart"), False)

    a = data.get("alert") if isinstance(data.get("alert"), dict) else {}
    cfg["alert"] = {"threshold": _num(a.get("threshold"), 5.0, 0.1, 100.0),
                    "notify": _bool(a.get("notify"), True),
                    "sound": _bool(a.get("sound"), False)}

    lg = data.get("log") if isinstance(data.get("log"), dict) else {}
    log_dir = lg.get("dir")
    cfg["log"] = {"enabled": _bool(lg.get("enabled"), False),
                  "dir": log_dir if isinstance(log_dir, str) and log_dir.strip() else default_log_dir(),
                  "retention_days": _num(lg.get("retention_days"), 0, 0, 3650, int)}

    g = data.get("graph") if isinstance(data.get("graph"), dict) else {}
    unit = g.get("unit") if g.get("unit") in GRAPH_UNITS else "count"
    span = g.get("span")
    if span not in SPAN_CHOICES[unit]:
        span = SPAN_CHOICES[unit][1]
    cfg["graph"] = {"unit": unit, "span": span, "overlay": _bool(g.get("overlay"), False)}
    return cfg, warnings


# --------------------------------------------------------------------------
# 入出力
# --------------------------------------------------------------------------
def load(path):
    """-> (設定, 警告)。ファイルが無ければ既定値。壊れていれば ValueError。"""
    if not os.path.exists(path):
        return defaults(), []
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        raise ValueError(f"JSON を読み込めません: {e}") from e
    return validate(data)


def save(path, cfg):
    """一時ファイルに書いてから置き換える（書き込み途中で落ちても壊れない）。"""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    data = copy.deepcopy(cfg)
    data["version"] = CONFIG_VERSION
    fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
