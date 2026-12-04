import socket
import threading

import pytest

from plmon import core
from plmon.core import ProbeResult


# ---- ホスト検証 ----
@pytest.mark.parametrize("host", [
    "8.8.8.8", "example.com", "a", "my-host_01.local", "::1", "2001:db8::1",
    "fe80::1%eth0", "x" * 63 + ".com",
])
def test_valid_host_accepts(host):
    assert core.valid_host(host)


@pytest.mark.parametrize("host", [
    "", "-c", "-n 100", "--help", "-1.2.3.4", "a b", "host;rm", "a..b", ".a", "a.",
    "x" * 64 + ".com", "a" * 254, "[::1]", "exa$mple.com", None, 123,
])
def test_valid_host_rejects(host):
    assert not core.valid_host(host)


def test_build_ping_cmd_rejects_option_injection():
    with pytest.raises(ValueError):
        core.build_ping_cmd("-c100", 1000)


# ---- 入力解析 ----
@pytest.mark.parametrize("text,mode,expected", [
    ("8.8.8.8", "ICMP", ("8.8.8.8", 443)),
    (" example.com ", "ICMP", ("example.com", 443)),
    ("example.com:8080", "TCP", ("example.com", 8080)),
    ("example.com", "TCP", ("example.com", 443)),
    ("::1", "ICMP", ("::1", 443)),
    ("[::1]", "ICMP", ("::1", 443)),
    ("[2001:db8::1]:22", "TCP", ("2001:db8::1", 22)),
    ("2001:db8::1", "TCP", ("2001:db8::1", 443)),
])
def test_parse_target_ok(text, mode, expected):
    assert core.parse_target(text, mode, 443) == expected


@pytest.mark.parametrize("text,mode", [
    ("example.com:443", "ICMP"),   # ICMP にポートは無い
    ("[::1]:22", "ICMP"),
    ("example.com:0", "TCP"),
    ("example.com:65536", "TCP"),
    ("example.com:", "TCP"),
    ("example.com:abc", "TCP"),
    ("example.com:²", "TCP"),
    ("[example.com]:80", "TCP"),
    ("-oProxy=x", "ICMP"),
    ("", "ICMP"),
    ("8.8.8.8", "UDP"),
])
def test_parse_target_rejects(text, mode):
    with pytest.raises(ValueError):
        core.parse_target(text, mode, 443)


def test_clamps():
    assert core.clamp_interval(0.01) == core.MIN_INTERVAL
    assert core.clamp_interval(float("inf")) == core.MAX_INTERVAL
    assert core.clamp_timeout(50) == core.MIN_TIMEOUT
    with pytest.raises(ValueError):
        core.clamp_interval(float("nan"))


# ---- ping コマンドと出力解析 ----
def test_build_ping_cmd_per_os():
    assert core.build_ping_cmd("h", 800, "Windows") == ["ping", "-n", "1", "-w", "800", "h"]
    assert core.build_ping_cmd("h", 800, "Darwin") == ["ping", "-c", "1", "-W", "800", "h"]
    assert core.build_ping_cmd("::1", 800, "Darwin")[0] == "ping6"
    # Linux の -W は秒。切り上げる（2500ms -> 3秒、偶数丸めで 2 にしない）
    assert core.build_ping_cmd("h", 2500, "Linux")[-2] == "3"
    assert core.build_ping_cmd("h", 300, "Linux")[-2] == "1"


PING_SAMPLES = [
    # Linux
    ("64 bytes from 8.8.8.8: icmp_seq=1 ttl=117 time=12.3 ms", 12.3, None),
    ("From 10.0.0.1 icmp_seq=1 Destination Host Unreachable", None, "unreachable"),
    ("ping: unknownhost: Name or service not known", None, "dns"),
    ("1 packets transmitted, 0 received, 100% packet loss, time 0ms", None, "no_reply"),
    # macOS
    ("64 bytes from 1.1.1.1: icmp_seq=0 ttl=57 time=9.874 ms", 9.874, None),
    ("ping: cannot resolve foo: Unknown host", None, "dns"),
    # Windows 英語
    ("Reply from 8.8.8.8: bytes=32 time=15ms TTL=117", 15.0, None),
    ("Reply from 127.0.0.1: bytes=32 time<1ms TTL=128", 0.5, None),
    ("Reply from 192.168.1.10: Destination host unreachable.", None, "unreachable"),
    ("Request timed out.", None, "timeout"),
    ("Reply from 10.0.0.1: TTL expired in transit.", None, "ttl_expired"),
    # Windows 日本語
    ("8.8.8.8 からの応答: バイト数 =32 時間 =15ms TTL=117", 15.0, None),
    ("127.0.0.1 からの応答: バイト数 =32 時間 <1ms TTL=128", 0.5, None),
    ("192.168.1.10 からの応答: 宛先ホストに到達できません。", None, "unreachable"),
    ("要求がタイムアウトしました。", None, "timeout"),
    ("ping 要求ではホスト foo が見つかりませんでした。", None, "dns"),
    # 小数点がカンマのロケール
    ("64 bytes from x: time=1,5 ms", 1.5, None),
]


@pytest.mark.parametrize("text,rtt,err", PING_SAMPLES)
def test_parse_ping_output(text, rtt, err):
    res = core.parse_ping_output(text)
    assert res == ProbeResult(rtt, err)


def test_parse_ping_output_over_timeout_is_loss():
    # Linux は -W が秒単位なので 1000ms 設定でも 1.4 秒の応答が返り得る
    assert core.parse_ping_output("time=1400 ms", timeout_ms=1000) == ProbeResult(None, "timeout")
    assert core.parse_ping_output("time=900 ms", timeout_ms=1000).rtt == 900


def test_decode_output_japanese_cp932():
    raw = "8.8.8.8 からの応答: バイト数 =32 時間 =15ms TTL=117".encode("cp932")
    # 日本語版 Windows の OEM コードページ
    assert core.parse_ping_output(core.decode_output(raw, ["cp932"])).rtt == 15.0
    # UTF-8 で読めなければ cp932 にフォールバック
    assert core.parse_ping_output(core.decode_output(raw, ["utf-8", "cp932"])).rtt == 15.0


def test_candidate_encodings_prefer_oem_on_windows(monkeypatch):
    if not core.IS_WINDOWS:
        pytest.skip("Windows only")
    import ctypes
    assert core._candidate_encodings()[0] == "cp%d" % ctypes.windll.kernel32.GetOEMCP()


def test_ping_once_localhost():
    res = core.ping_once("127.0.0.1", 1000)
    if res.error == "no_ping_command":
        pytest.skip("ping not installed")
    assert res.rtt is not None and res.rtt >= 0


def test_ping_once_invalid_host_does_not_execute(monkeypatch):
    called = []
    monkeypatch.setattr(core.subprocess, "run", lambda *a, **k: called.append(a))
    assert core.ping_once("-c 9999", 1000) == ProbeResult(None, "invalid_host")
    assert not called


# ---- TCP ----
@pytest.fixture
def tcp_server():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(16)
    stop = threading.Event()

    def loop():
        srv.settimeout(0.2)
        while not stop.is_set():
            try:
                c, _ = srv.accept()
                c.close()
            except OSError:
                pass

    th = threading.Thread(target=loop, daemon=True)
    th.start()
    yield srv.getsockname()[1]
    stop.set()
    th.join()
    srv.close()


def closed_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_tcp_once_open(tcp_server):
    res = core.tcp_once("127.0.0.1", tcp_server, 1000)
    assert res.error is None and 0 <= res.rtt < 1000


def test_tcp_once_refused():
    # Windows は閉じたポートでも SYN を再送するため拒否まで約2秒かかる
    assert core.tcp_once("127.0.0.1", closed_port(), 3000) == ProbeResult(None, "refused")


def test_tcp_once_dns_failure(monkeypatch):
    def fail(*a, **k):
        raise socket.gaierror("nope")
    monkeypatch.setattr(core.socket, "getaddrinfo", fail)
    assert core.tcp_once("nonexistent.invalid", 80, 500) == ProbeResult(None, "dns")


def test_target_tcp_resolves_once(tcp_server, monkeypatch):
    calls = []
    real = core.resolve_tcp
    monkeypatch.setattr(core, "resolve_tcp", lambda h, p: calls.append(h) or real(h, p))
    t = core.Target("127.0.0.1", "TCP", tcp_server)
    for _ in range(3):
        assert t.probe().rtt is not None
    assert len(calls) == 1  # 測定値に DNS 解決時間を含めない


def test_target_label():
    assert core.Target("example.com", "TCP", 8443).label == "example.com:8443"
    assert core.Target("::1", "TCP", 22).label == "[::1]:22"
    assert core.Target("::1", "ICMP").label == "::1"


def test_target_rejects_bad_host():
    with pytest.raises(ValueError):
        core.Target("-c1", "ICMP")
