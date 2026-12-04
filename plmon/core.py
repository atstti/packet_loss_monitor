"""測定コア: 入力検証・ICMP/TCP 測定・統計・ワーカースレッド。

GUI に依存しないので単体テストできる。標準ライブラリのみ使用。
"""

import bisect
import ipaddress
import itertools
import locale
import math
import os
import platform
import re
import socket
import subprocess
import threading
import time
from collections import deque, namedtuple

SYSTEM = platform.system()
IS_WINDOWS = SYSTEM == "Windows"
IS_MAC = SYSTEM == "Darwin"

MODES = ("ICMP", "TCP")
MIN_INTERVAL, MAX_INTERVAL = 0.2, 3600.0
MIN_TIMEOUT, MAX_TIMEOUT = 100, 10000

# ホスト名: 英数字で始まり英数字で終わる。':' '[' ']' はここでは許可せず IP リテラルとして別判定する
HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.\-_]*[A-Za-z0-9])?$")
RTT_RE = re.compile(r"(?:time|時間)\s*([=<])\s*([\d.,]+)\s*ms", re.IGNORECASE)
PORT_RE = re.compile(r"^[0-9]{1,5}$")

# ping 出力からロス理由を推定するキーワード（英語 / 日本語Windows）
_ERROR_PATTERNS = (
    ("dns", ("could not find host", "unknown host", "name or service not known",
             "cannot resolve", "temporary failure in name resolution",
             "見つかりませんでした", "見つけられませんでした")),
    ("unreachable", ("unreachable", "到達できません")),
    ("ttl_expired", ("ttl expired", "time to live exceeded", "ttl 期限切れ")),
    ("timeout", ("timed out", "タイムアウト")),
)

ProbeResult = namedtuple("ProbeResult", "rtt error")  # rtt: ms or None, error: str or None


# --------------------------------------------------------------------------
# 入力検証
# --------------------------------------------------------------------------
def ip_literal(host):
    """IP アドレスとして解釈できれば ip_address オブジェクト、できなければ None。"""
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def valid_host(host) -> bool:
    """ホスト名または IP アドレスなら True。

    先頭が '-' のものはコマンドオプションと誤認されるため必ず拒否する。
    """
    if not isinstance(host, str) or not host or len(host) > 253:
        return False
    if host[0] == "-" or any(ch.isspace() for ch in host):
        return False
    if ip_literal(host) is not None:
        return True
    if not HOST_RE.match(host):
        return False
    return all(0 < len(label) <= 63 for label in host.split("."))


def parse_port(text) -> int:
    text = str(text).strip()
    if not PORT_RE.match(text) or not 1 <= int(text) <= 65535:
        raise ValueError("ポート番号は 1〜65535 で入力してください")
    return int(text)


def parse_target(text, mode, default_port=443):
    """入力文字列 -> (host, port)。不正なら ValueError。

    受け付ける形式: host / host:port / IPv4 / IPv6 / [IPv6] / [IPv6]:port
    ポート指定は TCP モードのみ有効。
    """
    if mode not in MODES:
        raise ValueError(f"測定方式が不正です: {mode}")
    text = (text or "").strip()
    port_text = None
    m = re.fullmatch(r"\[([^\]]+)\](?::(.*))?", text)
    if m:
        host, port_text = m.group(1), m.group(2)
        if not isinstance(ip_literal(host), ipaddress.IPv6Address):
            raise ValueError("[ ] で囲めるのは IPv6 アドレスだけです")
    elif text.count(":") == 1:
        host, port_text = text.split(":")
    else:
        host = text  # IPv6 アドレス（コロン複数）もここ

    port = parse_port(default_port)
    if port_text is not None:
        if mode == "ICMP":
            raise ValueError("ICMP ではポートを指定できません（TCP を選択してください）")
        port = parse_port(port_text)
    if not valid_host(host):
        raise ValueError("ホスト名／IPアドレスが不正です")
    return host, port


def clamp_interval(value) -> float:
    v = float(value)
    if math.isnan(v):
        raise ValueError("interval is NaN")
    return min(MAX_INTERVAL, max(MIN_INTERVAL, v))


def clamp_timeout(value) -> int:
    v = float(value)
    if math.isnan(v):
        raise ValueError("timeout is NaN")
    return int(min(MAX_TIMEOUT, max(MIN_TIMEOUT, v)))


# --------------------------------------------------------------------------
# ICMP (OS の ping コマンド)
# --------------------------------------------------------------------------
def build_ping_cmd(host, timeout_ms, system=SYSTEM):
    if not valid_host(host):  # 最終防衛線: オプション注入を防ぐ
        raise ValueError(f"invalid host: {host!r}")
    is_v6 = isinstance(ip_literal(host), ipaddress.IPv6Address)
    if system == "Windows":
        return ["ping", "-n", "1", "-w", str(int(timeout_ms)), host]
    if system == "Darwin":
        if is_v6:  # macOS の ping は IPv6 非対応。ping6 には -W が無いので外側のタイムアウトで打ち切る
            return ["ping6", "-c", "1", host]
        return ["ping", "-c", "1", "-W", str(int(timeout_ms)), host]  # macOS の -W はミリ秒
    # Linux (iputils / busybox): -W は秒単位。切り上げて、超過分は Python 側で判定する
    return ["ping", "-c", "1", "-W", str(max(1, math.ceil(timeout_ms / 1000))), host]


def _candidate_encodings():
    encs = []
    if IS_WINDOWS:
        try:
            import ctypes
            encs.append("cp%d" % ctypes.windll.kernel32.GetOEMCP())  # 日本語版なら cp932
        except Exception:
            pass
    encs += [locale.getpreferredencoding(False), "utf-8", "cp932"]
    return list(dict.fromkeys(e for e in encs if e))


def decode_output(data: bytes, encodings=None) -> str:
    """ping 出力をデコード。Windows は OEM コードページ（日本語版なら cp932）を優先。"""
    for enc in encodings or _candidate_encodings():
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="ignore")


def parse_ping_output(text, timeout_ms=None):
    """ping 1回分の出力 -> ProbeResult。"""
    m = RTT_RE.search(text)
    if m:
        val = float(m.group(2).replace(",", "."))
        rtt = 0.5 if m.group(1) == "<" and val <= 1 else val
        if timeout_ms is not None and rtt > timeout_ms:
            return ProbeResult(None, "timeout")  # Linux の -W は秒単位なので超過分をここで落とす
        return ProbeResult(rtt, None)
    low = text.lower()
    for name, words in _ERROR_PATTERNS:
        if any(w in low for w in words):
            return ProbeResult(None, name)
    return ProbeResult(None, "no_reply")


def ping_once(host, timeout_ms) -> ProbeResult:
    """ICMP ping を1回実行する。"""
    try:
        cmd = build_ping_cmd(host, timeout_ms)
    except ValueError:
        return ProbeResult(None, "invalid_host")
    kwargs = {"stdin": subprocess.DEVNULL, "capture_output": True,
              "timeout": timeout_ms / 1000 + 3}
    if IS_WINDOWS:
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    else:
        kwargs["env"] = dict(os.environ, LC_ALL="C", LANG="C")  # 出力を英語に固定
    try:
        out = subprocess.run(cmd, **kwargs)
    except subprocess.TimeoutExpired:
        return ProbeResult(None, "timeout")
    except FileNotFoundError:
        return ProbeResult(None, "no_ping_command")
    except OSError:
        return ProbeResult(None, "os_error")
    return parse_ping_output(decode_output(out.stdout + out.stderr), timeout_ms)


# --------------------------------------------------------------------------
# TCP 接続
# --------------------------------------------------------------------------
def resolve_tcp(host, port):
    """(family, sockaddr)。失敗時は OSError。"""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    family, _, _, _, sockaddr = infos[0]
    return family, sockaddr


def tcp_connect(family, sockaddr, timeout_ms) -> ProbeResult:
    """解決済みアドレスに接続し、接続（3-way handshake）だけの時間を測る。"""
    s = socket.socket(family, socket.SOCK_STREAM)
    try:
        s.settimeout(timeout_ms / 1000)
        start = time.perf_counter()
        s.connect(sockaddr)
        return ProbeResult((time.perf_counter() - start) * 1000, None)
    except socket.timeout:
        return ProbeResult(None, "timeout")
    except ConnectionRefusedError:
        return ProbeResult(None, "refused")
    except OSError:
        return ProbeResult(None, "unreachable")
    finally:
        s.close()


def tcp_once(host, port, timeout_ms) -> ProbeResult:
    try:
        family, sockaddr = resolve_tcp(host, port)
    except OSError:
        return ProbeResult(None, "dns")
    return tcp_connect(family, sockaddr, timeout_ms)


# --------------------------------------------------------------------------
# 統計
# --------------------------------------------------------------------------
class Stats:
    """1ターゲット分の統計。ワーカースレッドからの更新と UI からの参照を Lock で保護。"""

    MAX_HISTORY = 60000  # 0.2秒間隔でも約3時間分
    TRIM = 10000

    def __init__(self, window: int = 100):
        self.lock = threading.Lock()
        self.window = max(1, int(window))
        self.reset()

    def reset(self):
        with self.lock:
            self.sent = 0
            self.lost = 0
            self.history = []  # (timestamp, rtt or None) 時刻順
            self.recent = deque(maxlen=self.window)  # 直近N回の成否
            self.rtt_sum = 0.0
            self.rtt_min = None
            self.rtt_max = None
            self.last_rtt = None
            self.last_ok = None  # 直近1回の成否（未測定なら None）
            self.jitter_sum = 0.0
            self.jitter_n = 0
            self._prev_rtt = None
            self.consecutive_lost = 0
            self.max_consecutive_lost = 0

    def set_window(self, window: int):
        window = max(1, int(window))
        with self.lock:
            if window == self.window:
                return
            self.window = window
            self.recent = deque(list(self.recent)[-window:], maxlen=window)

    def add(self, rtt, ts=None):
        ts = time.time() if ts is None else ts
        with self.lock:
            self.sent += 1
            self.history.append((ts, rtt))
            if len(self.history) > self.MAX_HISTORY:
                del self.history[:self.TRIM]
            ok = rtt is not None
            self.recent.append(ok)
            self.last_ok = ok
            if not ok:
                self.lost += 1
                self.consecutive_lost += 1
                self.max_consecutive_lost = max(self.max_consecutive_lost, self.consecutive_lost)
                self.last_rtt = None
            else:
                self.consecutive_lost = 0
                self.rtt_sum += rtt
                self.rtt_min = rtt if self.rtt_min is None else min(self.rtt_min, rtt)
                self.rtt_max = rtt if self.rtt_max is None else max(self.rtt_max, rtt)
                if self._prev_rtt is not None:
                    self.jitter_sum += abs(rtt - self._prev_rtt)
                    self.jitter_n += 1
                self._prev_rtt = rtt
                self.last_rtt = rtt

    def snapshot(self):
        with self.lock:
            ok = self.sent - self.lost
            recent_n = len(self.recent)
            recent_lost = recent_n - sum(self.recent)
            return {
                "sent": self.sent,
                "lost": self.lost,
                "loss": (self.lost / self.sent * 100) if self.sent else 0.0,
                "recent_n": recent_n,
                "recent_lost": recent_lost,
                "recent_loss": (recent_lost / recent_n * 100) if recent_n else 0.0,
                "avg": (self.rtt_sum / ok) if ok else None,
                "min": self.rtt_min,
                "max": self.rtt_max,
                "last": self.last_rtt,
                "last_ok": self.last_ok,
                "jitter": (self.jitter_sum / self.jitter_n) if self.jitter_n else None,
                "consecutive_lost": self.consecutive_lost,
                "max_burst": self.max_consecutive_lost,
            }

    def history_copy(self, n=None):
        """直近 n 件（None なら全件）。n=0 は空。"""
        with self.lock:
            if n is None:
                return list(self.history)
            return list(self.history[-n:]) if n > 0 else []

    def history_since(self, t0):
        """timestamp >= t0 の履歴（二分探索）。"""
        with self.lock:
            i = bisect.bisect_left(self.history, (t0,))
            return self.history[i:]


# --------------------------------------------------------------------------
# 測定ターゲット
# --------------------------------------------------------------------------
class Target:
    """測定対象 + 専用ワーカースレッド。"""

    _ids = itertools.count(1)
    DNS_TTL = 300.0  # TCP の名前解決結果を使い回す秒数

    def __init__(self, host, mode="ICMP", port=443, interval=1.0, timeout_ms=1000, window=100):
        if mode not in MODES:
            raise ValueError(f"invalid mode: {mode}")
        if not valid_host(host):
            raise ValueError(f"invalid host: {host!r}")
        self.id = f"t{next(Target._ids)}"
        self.host = host
        self.mode = mode
        self.port = parse_port(port)
        self.interval = clamp_interval(interval)
        self.timeout_ms = clamp_timeout(timeout_ms)
        self.stats = Stats(window)
        self._stop_event = None
        self._thread = None
        self._on_result = None
        self._addr = None
        self._addr_time = 0.0

    @property
    def label(self):
        if self.mode != "TCP":
            return self.host
        h = f"[{self.host}]" if ":" in self.host else self.host
        return f"{h}:{self.port}"

    def same_endpoint(self, host, mode, port):
        return self.host == host and self.mode == mode and (mode == "ICMP" or self.port == port)

    @property
    def running(self):
        return (self._thread is not None and self._thread.is_alive()
                and not self._stop_event.is_set())

    def start(self, on_result=None):
        """測定開始。停止直後で旧スレッドが応答待ちでも、新しいスレッドを起動する。"""
        if self.running:
            return
        self._on_result = on_result
        stop = threading.Event()  # 実行ごとに専用の停止フラグ（旧スレッドは自分のフラグで終了）
        self._stop_event = stop
        self._thread = threading.Thread(target=self._run, args=(stop, on_result),
                                        name=f"probe-{self.label}", daemon=True)
        self._thread.start()

    def stop(self):
        if self._stop_event is not None:
            self._stop_event.set()

    def update_settings(self, interval=None, timeout_ms=None):
        """間隔・タイムアウトを変更。測定中なら新しい値ですぐ再始動する。"""
        if interval is not None:
            self.interval = clamp_interval(interval)
        if timeout_ms is not None:
            self.timeout_ms = clamp_timeout(timeout_ms)
        if self.running:
            self.stop()
            self.start(self._on_result)

    def probe(self) -> ProbeResult:
        if self.mode == "TCP":
            now = time.monotonic()
            if self._addr is None or now - self._addr_time > self.DNS_TTL:
                try:
                    self._addr = resolve_tcp(self.host, self.port)
                    self._addr_time = now
                except OSError:
                    self._addr = None
                    return ProbeResult(None, "dns")
            res = tcp_connect(*self._addr, self.timeout_ms)
            if res.rtt is None:
                self._addr = None  # 失敗時は次回に再解決（DNS 変更への追従）
            return res
        return ping_once(self.host, self.timeout_ms)

    def _run(self, stop, on_result):
        next_t = time.perf_counter()
        while not stop.is_set():
            ts = time.time()
            try:
                res = self.probe()
            except Exception:  # 想定外の例外でもスレッドを落とさない
                res = ProbeResult(None, "error")
            if stop.is_set():
                break
            self.stats.add(res.rtt, ts)
            if on_result:
                try:
                    on_result(self, ts, res)
                except Exception:
                    pass
            next_t += self.interval
            wait = next_t - time.perf_counter()
            if wait < 0:  # 応答待ちで遅れた場合は基準を引き直す
                next_t = time.perf_counter()
            else:
                stop.wait(wait)
