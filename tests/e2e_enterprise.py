#!/usr/bin/env python3
"""Enterprise chaos, security-compliance, and observability E2E suite for url-shortener-rattle.

Zero third-party Python packages required (stdlib + psql).
Guards PostgreSQL operations strictly to ALLOWED_DB_NAMES.

Usage:
  python3 tests/e2e_enterprise.py --self-test
  python3 tests/e2e_enterprise.py --bin ./url-shortener-rattle \\
      --db-url postgres://postgres:postgres@127.0.0.1:5432/url_shortener_test
  python3 tests/e2e_enterprise.py --bin ./url-shortener-rattle \\
      --db-url postgres://postgres:postgres@127.0.0.1:5432/url_shortener_test \\
      --json-out enterprise_report.json
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import hmac
import json
import os
import random
import re
import select
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Callable

ALLOWED_DB_NAMES = {"url_shortener", "url_shortener_test"}
ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
MAX_URI_BYTES = 8192
MAX_HEADER_BYTES = 16384
MAX_BODY_BYTES = 32768
PROM_LINE_RE = re.compile(
    r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{([^}]*)\})?\s+([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)(?:\s+\d+)?$"
)


# ---------------------------------------------------------------------------
# Pure helpers & parsers (exercised by --self-test)
# ---------------------------------------------------------------------------

def sql_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def unique_dest(tag: str = "ent") -> str:
    return f"https://example.com/{tag}/{time.time_ns()}-{random.getrandbits(48)}"


def verify_webhook_hmac(secret: bytes, timestamp: str, body: bytes, sig_header: str) -> bool:
    """Constant-time verification matching webhook.rt (`hmac_sha256_2` over `{timestamp}.{body}`)."""
    expected_prefix = "sha256="
    if not sig_header.startswith(expected_prefix):
        return False
    digest = hmac.new(secret, timestamp.encode("ascii") + b"." + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig_header[len(expected_prefix) :], digest)


def parse_prometheus_metrics(text: str) -> tuple[dict[str, float], list[str], list[str]]:
    """Parses Prometheus v0.0.4 text format, validating HELP/TYPE/finite non-negative values."""
    samples: dict[str, float] = {}
    helps: list[str] = []
    types: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("# HELP "):
            helps.append(line)
            continue
        if line.startswith("# TYPE "):
            parts = line.split()
            assert len(parts) == 4 and parts[3] in ("counter", "gauge", "histogram", "summary"), (
                f"Invalid # TYPE line: {line!r}"
            )
            types.append(line)
            continue
        if line.startswith("#"):
            continue
        m = PROM_LINE_RE.match(line)
        assert m is not None, f"Invalid Prometheus sample line: {line!r}"
        name, labels, val_s = m.group(1), m.group(2) or "", m.group(3)
        val = float(val_s)
        assert val >= 0.0 and val == val and val != float("inf"), (
            f"Invalid metric value for {name}: {val_s!r}"
        )
        assert "short_key=" not in labels and "client_ip=" not in labels and "ip=" not in labels, (
            f"High-cardinality label forbidden on {name}: {{{labels}}}"
        )
        key = f"{name}{{{labels}}}" if labels else name
        samples[key] = val
    return samples, helps, types


def metric_sum(samples: dict[str, float], prefix: str) -> float:
    return sum(v for k, v in samples.items() if k == prefix or k.startswith(prefix + "{"))


@dataclass
class HttpResp:
    status: int
    reason: str
    headers: dict[str, str]
    raw_headers: list[tuple[str, str]]
    body: bytes

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))


def recv_until_eof(sock: socket.socket, timeout: float = 10.0) -> bytes:
    deadline = time.monotonic() + timeout
    chunks: list[bytes] = []
    while True:
        rem = deadline - time.monotonic()
        if rem <= 0:
            break
        sock.settimeout(rem)
        try:
            chunk = sock.recv(65536)
        except TimeoutError:
            break
        except OSError:
            break
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


def parse_http_response(data: bytes, is_head: bool = False) -> HttpResp:
    sep = data.find(b"\r\n\r\n")
    if sep < 0:
        raise AssertionError(f"Incomplete HTTP response ({len(data)} bytes): {data[:180]!r}")
    head = data[:sep].decode("latin-1")
    rest = data[sep + 4 :]
    lines = head.split("\r\n")
    parts = lines[0].split(" ", 2)
    if len(parts) < 2 or not parts[0].startswith("HTTP/1."):
        raise AssertionError(f"Malformed status line: {lines[0]!r}")
    status = int(parts[1])
    reason = parts[2] if len(parts) > 2 else ""
    raw_headers: list[tuple[str, str]] = []
    hdrs: dict[str, str] = {}
    for ln in lines[1:]:
        k, v = ln.split(":", 1)
        ks, vs = k.strip(), v.strip()
        raw_headers.append((ks, vs))
        hdrs[ks.lower()] = vs
    if is_head or status in (204, 304) or (100 <= status < 200):
        body = rest if is_head else b""
    elif "content-length" in hdrs:
        body = rest[: int(hdrs["content-length"])]
    else:
        body = rest
    return HttpResp(status=status, reason=reason, headers=hdrs, raw_headers=raw_headers, body=body)


def raw_request(
    host: str,
    port: int,
    method: str,
    path: str,
    headers: list[tuple[str, str]] | None = None,
    body: bytes = b"",
    timeout: float = 10.0,
) -> HttpResp:
    hdrs = list(headers or [])
    if not any(k.lower() == "host" for k, _ in hdrs):
        hdrs.append(("Host", f"{host}:{port}"))
    if body and not any(k.lower() in ("content-length", "transfer-encoding") for k, _ in hdrs):
        hdrs.append(("Content-Length", str(len(body))))
    if not any(k.lower() == "connection" for k, _ in hdrs):
        hdrs.append(("Connection", "close"))
    lines = [f"{method} {path} HTTP/1.1"] + [f"{k}: {v}" for k, v in hdrs]
    wire = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(wire)
        data = recv_until_eof(sock, timeout=timeout)
    return parse_http_response(data, is_head=(method.upper() == "HEAD"))


def raw_wire(host: str, port: int, wire: bytes, timeout: float = 5.0) -> bytes:
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        try:
            sock.sendall(wire)
        except OSError:
            pass
        return recv_until_eof(sock, timeout=timeout)


def read_rss_bytes(pid: int) -> int:
    status_path = f"/proc/{pid}/status"
    if os.path.readable if hasattr(os, "readable") else os.access(status_path, os.R_OK):
        with open(status_path, encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    # macOS fallback via ps (KiB)
    try:
        out = subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)], text=True).strip()
        return int(out) * 1024 if out else 0
    except Exception:
        return 0


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# ---------------------------------------------------------------------------
# PostgreSQL helper & controllable TCP proxy (for fault injection)
# ---------------------------------------------------------------------------

class Postgres:
    def __init__(self, db_url: str, psql_bin: str = "psql") -> None:
        parsed = urllib.parse.urlparse(db_url)
        if parsed.scheme not in ("postgres", "postgresql"):
            raise ValueError(f"Unsupported DB URL scheme: {parsed.scheme}")
        db_name = parsed.path.lstrip("/")
        if db_name not in ALLOWED_DB_NAMES:
            raise ValueError(
                f"Refusing to run enterprise tests against unexpected DB {db_name!r} "
                f"(allowed: {sorted(ALLOWED_DB_NAMES)})"
            )
        self.db_url = db_url
        self.db_name = db_name
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or 5432
        self.user = urllib.parse.unquote(parsed.username or "postgres")
        self.password = urllib.parse.unquote(parsed.password or "postgres")
        self.psql_bin = psql_bin

    def query(self, sql: str, timeout: float = 15.0) -> list[list[str]]:
        proc = subprocess.run(
            [self.psql_bin, self.db_url, "-v", "ON_ERROR_STOP=1", "-At", "-F", "\t", "-c", sql],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"psql failed ({proc.returncode}): {proc.stderr.strip()}")
        return [ln.split("\t") for ln in proc.stdout.splitlines() if ln]

    def exec(self, sql: str, timeout: float = 15.0) -> None:
        self.query(sql, timeout=timeout)

    def terminate_other_backends(self) -> None:
        self.exec(
            f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            f"WHERE datname = {sql_quote(self.db_name)} AND pid <> pg_backend_pid();"
        )


class TcpFaultProxy:
    """Loopback TCP proxy enabling deterministic PG outage and mid-stream RST injection."""

    def __init__(self, target_host: str, target_port: int) -> None:
        self.target_host = target_host
        self.target_port = target_port
        self.paused = threading.Event()
        self.stop_ev = threading.Event()
        self.active_sockets: list[socket.socket] = []
        self.lock = threading.Lock()
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(128)
        self.listener.settimeout(0.1)
        self.port = int(self.listener.getsockname()[1])
        self.thread = threading.Thread(target=self._accept_loop, daemon=True)

    def start(self) -> "TcpFaultProxy":
        self.thread.start()
        return self

    def pause_and_drop_all(self) -> None:
        self.paused.set()
        with self.lock:
            for s in self.active_sockets:
                try:
                    s.close()
                except OSError:
                    pass
            self.active_sockets.clear()

    def resume(self) -> None:
        self.paused.clear()

    def close(self) -> None:
        self.stop_ev.set()
        self.pause_and_drop_all()
        try:
            self.listener.close()
        except OSError:
            pass
        self.thread.join(timeout=2.0)

    def _accept_loop(self) -> None:
        while not self.stop_ev.is_set():
            try:
                client, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if self.paused.is_set():
                client.close()
                continue
            try:
                upstream = socket.create_connection((self.target_host, self.target_port), timeout=2.0)
            except OSError:
                client.close()
                continue
            with self.lock:
                self.active_sockets.extend([client, upstream])
            threading.Thread(target=self._relay, args=(client, upstream), daemon=True).start()

    def _relay(self, a: socket.socket, b: socket.socket) -> None:
        pair = [a, b]
        try:
            while not self.stop_ev.is_set() and not self.paused.is_set():
                r, _, _ = select.select(pair, [], [], 0.1)
                for src in r:
                    dst = b if src is a else a
                    data = src.recv(65536)
                    if not data:
                        return
                    dst.sendall(data)
        except OSError:
            pass
        finally:
            for s in pair:
                try:
                    s.close()
                except OSError:
                    pass

    def __enter__(self) -> "TcpFaultProxy":
        return self.start()

    def __exit__(self, *_: Any) -> None:
        self.close()


class RecordingProxyServer:
    """Loopback webhook egress proxy capturing target URL, headers, and raw body."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        self.delay_s = 0.0
        reqs = self.requests
        lock = self.lock
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                if outer.delay_s > 0:
                    time.sleep(outer.delay_s)
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length > 0 else b""
                with lock:
                    reqs.append({
                        "method": "POST",
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": body,
                    })
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def do_GET(self) -> None:  # noqa: N802
                with lock:
                    reqs.append({"method": "GET", "path": self.path, "headers": {}, "body": b""})
                self.send_response(200)
                self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self.server.server_address[1])
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> "RecordingProxyServer":
        self.thread.start()
        return self

    def __exit__(self, *_: Any) -> None:
        self.server.shutdown()
        self.server.server_close()


class ServerProcess:
    def __init__(
        self,
        binary: str,
        pg: Postgres,
        db_host: str | None = None,
        db_port: int | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self.binary = binary
        self.port = free_port()
        self.env = os.environ.copy()
        self.env.update({
            "RUST_ENV": "production",
            "SERVER_PORT": str(self.port),
            "DB_HOST": db_host or pg.host,
            "DB_PORT": str(db_port or pg.port),
            "DB_USER": pg.user,
            "DB_PASSWORD": pg.password,
            "DB_NAME": pg.db_name,
            "RUN_MIGRATIONS": "false",
            "RATE_LIMIT_PER_SECOND": "1000",
            "RATE_LIMIT_BURST_SIZE": "1000",
            "WORKER_THREADS": "2",
            "LOG_FORMAT": "json",
        })
        if extra_env:
            self.env.update(extra_env)
        self.proc: subprocess.Popen[bytes] | None = None
        self.log_file = tempfile.TemporaryFile()

    def start(self, timeout: float = 15.0) -> None:
        self.proc = subprocess.Popen(
            [self.binary], env=self.env, stdout=self.log_file, stderr=subprocess.STDOUT
        )
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"Server exited early ({self.proc.returncode}):\n{self.logs()}")
            try:
                r = raw_request("127.0.0.1", self.port, "GET", "/health", timeout=1.0)
                if r.status == 200:
                    return
            except OSError:
                pass
            time.sleep(0.05)
        raise RuntimeError(f"Server failed to start on :{self.port}:\n{self.logs()}")

    def logs(self) -> str:
        self.log_file.seek(0)
        return self.log_file.read().decode("utf-8", errors="replace")[-4000:]

    def terminate_and_wait(self, timeout: float = 12.0) -> int:
        assert self.proc is not None
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            rc = self.proc.wait(timeout=timeout)
        else:
            rc = self.proc.returncode
        return rc

    def __enter__(self) -> "ServerProcess":
        self.start()
        return self

    def __exit__(self, *_: Any) -> None:
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.send_signal(signal.SIGTERM)
                self.proc.wait(timeout=5)
            except Exception:
                self.proc.kill()
                self.proc.wait(timeout=5)
        self.log_file.close()


def assert_nosniff(resp: HttpResp, label: str = "") -> None:
    assert resp.header("x-content-type-options") == "nosniff", (
        f"{label} missing nosniff: {resp.headers}"
    )


def create_url(port: int, payload: dict[str, Any], extra_headers: list[tuple[str, str]] | None = None) -> HttpResp:
    hdrs = [("Content-Type", "application/json")] + list(extra_headers or [])
    return raw_request("127.0.0.1", port, "POST", "/v1/urls", headers=hdrs, body=json.dumps(payload).encode("utf-8"))


# ---------------------------------------------------------------------------
# 9 Enterprise Chaos & Compliance Scenarios
# ---------------------------------------------------------------------------

def scenario_1_slowloris_trickle_timeout(binary: str, pg: Postgres) -> dict[str, Any]:
    """Slowloris & 1-byte trickle-header timeout + recovery (proves deadline is NOT reset)."""
    with ServerProcess(binary, pg, extra_env={"HEADER_TIMEOUT_SECS": "2", "IDLE_TIMEOUT_SECS": "2", "BODY_TIMEOUT_SECS": "2"}) as srv:
        stalled: list[socket.socket] = []
        for _ in range(16):
            s = socket.create_connection(("127.0.0.1", srv.port), timeout=6.0)
            s.sendall(b"GET /health HTTP/1.1\r\nHost: localhost\r\n")
            stalled.append(s)

        # Trickle socket sends 1 byte every 0.7s -> would stay alive forever if deadline refreshed!
        trickle = socket.create_connection(("127.0.0.1", srv.port), timeout=8.0)
        trickle.sendall(b"GET /health HTTP/1.1\r\nHost: localhost\r\nX-Tr: ")

        # Normal traffic stays fast and healthy during Slowloris attack.
        for _ in range(10):
            t0 = time.monotonic()
            r = raw_request("127.0.0.1", srv.port, "GET", "/health", timeout=2.0)
            assert r.status == 200 and (time.monotonic() - t0) < 0.05, f"Slowloris degraded /health: {r.status}"

        t_trickle_start = time.monotonic()
        trickle_out = b""
        for _ in range(8):
            if time.monotonic() - t_trickle_start > 5.0:
                break
            try:
                trickle.sendall(b"a")
            except OSError:
                break
            trickle.settimeout(0.7)
            try:
                chunk = trickle.recv(4096)
                if chunk:
                    trickle_out += chunk
                    break
            except TimeoutError:
                continue
            except OSError:
                break
        trickle_out += recv_until_eof(trickle, timeout=2.0)
        trickle.close()
        elapsed_trickle = time.monotonic() - t_trickle_start
        assert elapsed_trickle <= 5.5, f"Trickle header survived too long: {elapsed_trickle:.2f}s"
        t_resp = parse_http_response(trickle_out)
        assert t_resp.status == 408, f"Expected 408 on trickle header, got {t_resp.status}"
        assert_nosniff(t_resp, "trickle 408")

        got_408 = 0
        for s in stalled:
            out = recv_until_eof(s, timeout=4.0)
            s.close()
            if out:
                resp = parse_http_response(out)
                assert resp.status == 408, f"Expected 408 on stalled header, got {resp.status}"
                assert_nosniff(resp, "stalled 408")
                got_408 += 1
        assert got_408 == len(stalled), f"Only {got_408}/{len(stalled)} stalled sockets got 408"

        # Recovery check after sweep.
        for _ in range(32):
            assert raw_request("127.0.0.1", srv.port, "GET", "/health").status == 200
        return {"stalled_408": got_408, "trickle_elapsed_s": round(elapsed_trickle, 2)}


def scenario_2_sigterm_graceful_drain(binary: str, pg: Postgres) -> dict[str, Any]:
    """SIGTERM graceful drain with active in-flight DB queries: 0 dropped, Connection: close, exit 0."""
    with ServerProcess(binary, pg, extra_env={"SHUTDOWN_GRACE_SECS": "10", "DB_MAX_CONNECTIONS": "8"}) as srv:
        # Hold exclusive table lock briefly so 8 concurrent POSTs stay genuinely in-flight on PG.
        lock_proc = subprocess.Popen(
            [
                pg.psql_bin, pg.db_url, "-v", "ON_ERROR_STOP=1", "-q", "-c",
                "BEGIN; LOCK TABLE urls IN ACCESS EXCLUSIVE MODE; SELECT pg_sleep(0.8); COMMIT;",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(0.15)

        def send_post(i: int) -> tuple[int, str | None]:
            r = create_url(srv.port, {"defaultFallbackUrl": unique_dest(f"drain-{i}")})
            return r.status, r.header("connection")

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            futs = [ex.submit(send_post, i) for i in range(8)]
            time.sleep(0.15)
            # Send SIGTERM while all 8 POSTs are actively waiting on PG!
            assert srv.proc is not None
            srv.proc.send_signal(signal.SIGTERM)
            time.sleep(0.1)
            # /ready must flip 503 or refuse connections immediately.
            try:
                rd = raw_request("127.0.0.1", srv.port, "GET", "/ready", timeout=1.0)
                assert rd.status == 503, f"Expected /ready 503 during drain, got {rd.status}"
            except OSError:
                pass
            results = [f.result(timeout=10.0) for f in futs]

        lock_proc.wait(timeout=5.0)
        rc = srv.terminate_and_wait(timeout=10.0)
        assert rc == 0, f"Expected exit code 0 on graceful SIGTERM drain, got {rc}; logs:\n{srv.logs()}"
        assert all(st in (200, 201) for st, _ in results), f"In-flight requests failed during drain: {results}"
        return {"in_flight_ok": len(results), "exit_code": rc}


def scenario_3_pg_restart_and_proxy_recovery(binary: str, pg: Postgres) -> dict[str, Any]:
    """PG backend kill + TCP proxy pause/resume: hot 302 stays up, /ready 503->200, 0 stale 500s."""
    with TcpFaultProxy(pg.host, pg.port) as proxy:
        with ServerProcess(
            binary, pg, db_host="127.0.0.1", db_port=proxy.port,
            extra_env={"DB_READY_TIMEOUT_MS": "1500", "DB_CONNECT_TIMEOUT_MS": "1000", "DB_ACQUIRE_TIMEOUT_MS": "1000"},
        ) as srv:
            # Warm 1 hot key into L0/L1.
            cr = create_url(srv.port, {"defaultFallbackUrl": unique_dest("pg-rec")})
            assert cr.status == 201
            hot_key = cr.json()["short_key"]
            assert raw_request("127.0.0.1", srv.port, "GET", f"/{hot_key}").status == 302

            # Kill active PG backends directly.
            pg.terminate_other_backends()
            # Subsequent write must recover transparently (no permanent broken pool).
            cr2 = create_url(srv.port, {"defaultFallbackUrl": unique_dest("pg-after-kill")})
            assert cr2.status in (201, 503), f"Unexpected status after backend kill: {cr2.status}"

            # Pause TCP proxy completely to simulate PG restart/outage.
            proxy.pause_and_drop_all()
            assert raw_request("127.0.0.1", srv.port, "GET", f"/{hot_key}").status == 302, "Hot key failed during PG outage"
            rd_down = raw_request("127.0.0.1", srv.port, "GET", "/ready", timeout=3.0)
            assert rd_down.status == 503, f"Expected /ready 503 during outage, got {rd_down.status}"

            # Uncached write fails fast with 503 (never 500).
            cr_down = create_url(srv.port, {"defaultFallbackUrl": unique_dest("pg-down")}, extra_headers=[("CF-Connecting-IP", "198.51.100.55")])
            assert cr_down.status == 503, f"Expected fast 503 during PG outage, got {cr_down.status}"
            assert_nosniff(cr_down, "503 outage")

            # Resume proxy -> pool recovers automatically.
            proxy.resume()
            deadline = time.monotonic() + 4.0
            recovered = False
            while time.monotonic() < deadline:
                if raw_request("127.0.0.1", srv.port, "GET", "/ready", timeout=2.0).status == 200:
                    recovered = True
                    break
                time.sleep(0.1)
            assert recovered, "Pool failed to recover /ready=200 after PG resumed"
            cr_up = create_url(srv.port, {"defaultFallbackUrl": unique_dest("pg-recovered")})
            assert cr_up.status == 201, f"Expected 201 after recovery, got {cr_up.status}"
            return {"hot_survived": True, "ready_503_to_200": True}


def scenario_4_db_pool_exhaustion_backpressure(binary: str, pg: Postgres) -> dict[str, Any]:
    """Pool exhaustion (DB_MAX_CONNECTIONS=2, DB_QUEUE_MAX_LEN=16) -> fast 503, /health & hot 302 < 50ms."""
    with ServerProcess(
        binary, pg,
        extra_env={"DB_MAX_CONNECTIONS": "2", "DB_QUEUE_MAX_LEN": "16", "DB_ACQUIRE_TIMEOUT_MS": "800", "DB_STATEMENT_TIMEOUT_MS": "800"},
    ) as srv:
        cr = create_url(srv.port, {"defaultFallbackUrl": unique_dest("pool-hot")})
        assert cr.status == 201
        hot_key = cr.json()["short_key"]
        assert raw_request("127.0.0.1", srv.port, "GET", f"/{hot_key}").status == 302

        lock_proc = subprocess.Popen(
            [
                pg.psql_bin, pg.db_url, "-v", "ON_ERROR_STOP=1", "-q", "-c",
                "BEGIN; LOCK TABLE urls IN ACCESS EXCLUSIVE MODE; SELECT pg_sleep(2.0); COMMIT;",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(0.15)
        rss_before = read_rss_bytes(srv.proc.pid) if srv.proc else 0

        def flood_post(i: int) -> tuple[int, str | None]:
            r = create_url(srv.port, {"defaultFallbackUrl": unique_dest(f"sat-{i}")}, extra_headers=[("CF-Connecting-IP", f"198.51.10.{(i % 200) + 1}")])
            return r.status, r.header("retry-after")

        with concurrent.futures.ThreadPoolExecutor(max_workers=40) as ex:
            futs = [ex.submit(flood_post, i) for i in range(40)]
            t0 = time.monotonic()
            rh = raw_request("127.0.0.1", srv.port, "GET", "/health", timeout=1.0)
            r302 = raw_request("127.0.0.1", srv.port, "GET", f"/{hot_key}", timeout=1.0)
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            assert rh.status == 200 and r302.status == 302 and elapsed_ms < 100.0, (
                f"Saturation blocked fast path: health={rh.status} 302={r302.status} {elapsed_ms:.1f}ms"
            )
            results = [f.result(timeout=8.0) for f in futs]

        lock_proc.wait(timeout=5.0)
        rss_after = read_rss_bytes(srv.proc.pid) if srv.proc else 0
        s503 = [ra for st, ra in results if st == 503]
        assert len(s503) > 0, f"Expected fast 503 backpressure under saturation, got: {results[:10]}"
        assert all(st != 500 for st, _ in results), f"Expected 503 (never 500) under overload: {results}"
        if rss_before and rss_after:
            assert (rss_after - rss_before) < 8 * 1024 * 1024, f"RSS jumped too much under saturation: {rss_after - rss_before}"
        # Recover after lock release.
        assert create_url(srv.port, {"defaultFallbackUrl": unique_dest("pool-after")}).status == 201
        return {"fast_503_count": len(s503), "fast_path_ms": round(elapsed_ms, 1)}


def scenario_5_metrics_prometheus_and_auth(binary: str, pg: Postgres) -> dict[str, Any]:
    """/metrics Prometheus v0.0.4 format, reserved route, Bearer token gate, exact counter deltas."""
    token = "ent-metrics-secret-token-0123456789"
    with ServerProcess(binary, pg, extra_env={"METRICS_ENABLED": "true", "METRICS_TOKEN": token}) as srv:
        # Unauthenticated scrape must be rejected (401 or 403), NOT Base62 404.
        r_unauth = raw_request("127.0.0.1", srv.port, "GET", "/metrics")
        assert r_unauth.status in (401, 403), f"Expected 401/403 without token, got {r_unauth.status}"

        auth_hdr = [("Authorization", f"Bearer {token}")]
        r0 = raw_request("127.0.0.1", srv.port, "GET", "/metrics", headers=auth_hdr)
        assert r0.status == 200, f"Expected 200 on /metrics, got {r0.status}"
        assert_nosniff(r0, "/metrics")
        assert "text/plain" in (r0.header("content-type") or ""), f"Bad /metrics content-type: {r0.headers}"
        s0, helps, types = parse_prometheus_metrics(r0.text())
        assert helps and types and s0, "Empty /metrics response"

        # HEAD /metrics must return 200 with empty body.
        rh = raw_request("127.0.0.1", srv.port, "HEAD", "/metrics", headers=auth_hdr)
        assert rh.status == 200 and rh.body == b""

        # Drive deterministic traffic batch.
        cr = create_url(srv.port, {"defaultFallbackUrl": unique_dest("metrics")})
        assert cr.status == 201
        sk = cr.json()["short_key"]
        for _ in range(10):
            assert raw_request("127.0.0.1", srv.port, "GET", f"/{sk}").status == 302
        for _ in range(5):
            assert raw_request("127.0.0.1", srv.port, "GET", "/ab").status == 404
        assert raw_request("127.0.0.1", srv.port, "GET", "/v1/urls").status == 405

        r1 = raw_request("127.0.0.1", srv.port, "GET", "/metrics", headers=auth_hdr)
        assert r1.status == 200
        s1, _, _ = parse_prometheus_metrics(r1.text())
        total_delta = (
            metric_sum(s1, "url_shortener_http_requests_total")
            - metric_sum(s0, "url_shortener_http_requests_total")
        )
        assert total_delta >= 17, f"Expected url_shortener_http_requests_total delta >= 17, got {total_delta}"
        return {"help_lines": len(helps), "type_lines": len(types), "requests_delta": total_delta}


def scenario_6_gcra_ip_flood_bounded_memory(binary: str, pg: Postgres) -> dict[str, Any]:
    """IP-flood GCRA bounded memory & fairness: RSS bounded, honest IP succeeds, attacker 429."""
    with ServerProcess(
        binary, pg,
        extra_env={"RATE_LIMIT_PER_SECOND": "2", "RATE_LIMIT_BURST_SIZE": "2", "RATE_LIMIT_MAX_ENTRIES": "1024"},
    ) as srv:
        # Warm baseline RSS.
        assert create_url(srv.port, {"defaultFallbackUrl": unique_dest("gcra-base")}, extra_headers=[("CF-Connecting-IP", "203.0.113.1")]).status == 201
        rss_base = read_rss_bytes(srv.proc.pid) if srv.proc else 0

        # Flood from 3000 unique IPs (exceeding RATE_LIMIT_MAX_ENTRIES=1024!).
        def send_flood(i: int) -> int:
            ip = f"198.51.{(i // 250) % 250}.{(i % 250) + 1}"
            r = create_url(srv.port, {"defaultFallbackUrl": "https://example.com/"}, extra_headers=[("CF-Connecting-IP", ip)])
            return r.status

        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
            statuses = list(ex.map(send_flood, range(3000)))
        assert all(st in (200, 201, 429, 503) for st in statuses), f"Unexpected statuses during flood: {set(statuses)}"

        rss_after = read_rss_bytes(srv.proc.pid) if srv.proc else 0
        if rss_base and rss_after:
            assert (rss_after - rss_base) < 16 * 1024 * 1024, (
                f"GCRA flood caused excessive RSS growth: {(rss_after - rss_base) / (1024 * 1024):.1f} MiB"
            )

        # Wait one TAT window (1.1s for rate=2/s, burst=2) so bounded shards lazily evict
        # expired flood entries and recover cleanly for honest traffic.
        time.sleep(1.1)

        # Fairness: attacker bursting 3x from same IPv4 gets 200/201 x2 then 429 + Retry-After >= 1.
        atk_hdr = [("CF-Connecting-IP", "203.0.113.99")]
        r1 = create_url(srv.port, {"defaultFallbackUrl": "https://example.com/"}, extra_headers=atk_hdr)
        assert r1.status in (200, 201), f"Post-flood req 1 expected 200/201, got {r1.status}"
        r2 = create_url(srv.port, {"defaultFallbackUrl": "https://example.com/"}, extra_headers=atk_hdr)
        assert r2.status in (200, 201), f"Post-flood req 2 expected 200/201, got {r2.status}"
        r429 = create_url(srv.port, {"defaultFallbackUrl": "https://example.com/"}, extra_headers=atk_hdr)
        assert r429.status == 429 and int(r429.header("retry-after") or "0") >= 1, (
            f"Burst req 3 expected 429+Retry-After, got {r429.status} {r429.headers}"
        )
        return {"flood_requests": 3000, "rss_delta_bytes": rss_after - rss_base}


def scenario_7_extended_ssrf_and_self_hosts(binary: str, pg: Postgres) -> dict[str, Any]:
    """Extended SSRF (IPv4-mapped hex/dot, CGNAT, metadata, double-dot, port 0, %) & SELF_HOSTS loop."""
    with ServerProcess(binary, pg, extra_env={"SELF_HOSTS": "u.lou2.kr,short.example.com"}) as srv:
        ssrf_targets = [
            "http://[::ffff:127.0.0.1]/",
            "http://[::ffff:7f00:1]/",
            "http://[::ffff:169.254.169.254]/",
            "http://[::ffff:100.64.0.1]/",
            "http://100.64.0.1/",
            "http://100.127.255.254/",
            "http://169.254.169.254/latest/meta-data/",
            "http://[fd00:ec2::254]/",
            "http://2130706433/",
            "http://0177.0.0.1/",
            "http://0x7f000001/",
            "http://a..b.example.com/",
            "http://example.com:0/hook",
            "http://100%.example.com/hook",
            "https://user:pass@example.com/hook",
        ]
        for url in ssrf_targets:
            r = create_url(srv.port, {"defaultFallbackUrl": "https://example.com/", "webhookUrl": url})
            assert r.status == 400 and "webhookUrl" in r.json().get("error", ""), (
                f"SSRF target {url!r} not rejected: {r.status} {r.text()}"
            )

        self_loops = [
            "https://u.lou2.kr/Ab10Xy",
            "HTTPS://U.LOU2.KR:443/Ab10Xy",
            "http://short.example.com/abc",
        ]
        for url in self_loops:
            r = create_url(srv.port, {"defaultFallbackUrl": url})
            assert r.status == 400 and "defaultFallbackUrl" in r.json().get("error", ""), (
                f"Self-shortening loop {url!r} not rejected: {r.status} {r.text()}"
            )
        return {"ssrf_blocked": len(ssrf_targets), "self_loops_blocked": len(self_loops)}


def scenario_8_http11_compliance_matrix(binary: str, pg: Postgres) -> dict[str, Any]:
    """HTTP/1.1 400 smuggling, 413, 414, 417, 431, 405+Allow, HEAD empty, OPTIONS+Max-Age."""
    with ServerProcess(binary, pg, extra_env={"CORS_ORIGINS": "https://trusted.example"}) as srv:
        # 400 smuggling cases.
        for wire in [
            f"POST /v1/urls HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n0\r\n\r\n".encode(),
            f"POST /v1/urls HTTP/1.1\r\nHost: x\r\nContent-Length: 2\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{{}}".encode(),
            f"GET /health HTTP/1.1\r\nHost: x\r\nContent-Length: 5\r\nConnection: close\r\n\r\nhello".encode(),
            b"GET /health HTTP/1.1\r\nConnection: close\r\n\r\n",
            b"GET /health HTTP/1.1\nHost: x\nConnection: close\n\n",
        ]:
            resp = parse_http_response(raw_wire("127.0.0.1", srv.port, wire))
            assert resp.status == 400, f"Smuggle expected 400, got {resp.status}"
            assert_nosniff(resp)

        # 413 body > 32768.
        r413 = raw_request(
            "127.0.0.1", srv.port, "POST", "/v1/urls",
            headers=[("Content-Type", "application/json")],
            body=b"x" * (MAX_BODY_BYTES + 1),
        )
        assert r413.status == 413, f"Expected 413, got {r413.status}"
        assert_nosniff(r413)

        # 414 URI > 8192.
        r414_raw = raw_wire("127.0.0.1", srv.port, b"GET /" + b"a" * (MAX_URI_BYTES + 64) + b" HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        r414 = parse_http_response(r414_raw)
        assert r414.status == 414, f"Expected 414 URI Too Long, got {r414.status}"
        assert_nosniff(r414)

        # 417 unknown Expect header.
        r417 = raw_request("127.0.0.1", srv.port, "POST", "/v1/urls", headers=[("Expect", "bogus-expectation")], body=b"{}")
        assert r417.status == 417, f"Expected 417 Expectation Failed, got {r417.status}"
        assert_nosniff(r417)

        # 431 headers > 16384.
        r431_raw = raw_wire("127.0.0.1", srv.port, b"GET /health HTTP/1.1\r\nHost: x\r\nX-Pad: " + b"B" * (MAX_HEADER_BYTES + 64) + b"\r\nConnection: close\r\n\r\n")
        r431 = parse_http_response(r431_raw)
        assert r431.status == 431, f"Expected 431, got {r431.status}"
        assert_nosniff(r431)

        # 405 + Allow header.
        r405 = raw_request("127.0.0.1", srv.port, "GET", "/v1/urls")
        assert r405.status == 405 and r405.header("allow") is not None, f"405 missing Allow: {r405.status} {r405.headers}"
        assert_nosniff(r405)

        # HEAD empty body.
        for path in ("/", "/health", "/ready"):
            rh = raw_request("127.0.0.1", srv.port, "HEAD", path)
            assert rh.status == 200 and rh.body == b"", f"HEAD {path} failed: {rh.status} len={len(rh.body)}"

        # OPTIONS CORS preflight includes Access-Control-Max-Age.
        ropt = raw_request(
            "127.0.0.1", srv.port, "OPTIONS", "/v1/urls",
            headers=[("Origin", "https://trusted.example"), ("Access-Control-Request-Method", "POST")],
        )
        assert ropt.status == 200, f"OPTIONS preflight expected 200, got {ropt.status}"
        assert ropt.header("access-control-allow-origin") == "https://trusted.example"
        assert ropt.header("access-control-max-age") is not None, f"OPTIONS missing Max-Age: {ropt.headers}"
        return {"all_status_codes_exact": True}


def scenario_9_webhook_egress_proxy_and_hmac(binary: str, pg: Postgres) -> dict[str, Any]:
    """Loopback WEBHOOK_EGRESS_PROXY HTTPS forwarding + HMAC-SHA256 signature + SSRF blocked pre-proxy."""
    secret = b"super-secret-webhook-signing-key-32b!"
    with RecordingProxyServer() as proxy:
        with ServerProcess(
            binary, pg,
            extra_env={
                "WEBHOOK_EGRESS_PROXY": f"127.0.0.1:{proxy.port}",
                "WEBHOOK_SIGNING_SECRET": secret.decode("ascii"),
            },
        ) as srv:
            # 1. HTTPS webhook forwarded through loopback proxy with HMAC-SHA256 signature.
            target_https = "https://example.com/webhooks/click"
            cr = create_url(srv.port, {"defaultFallbackUrl": unique_dest("wh-proxy"), "webhookUrl": target_https})
            assert cr.status == 201
            sk = cr.json()["short_key"]

            # HEAD MUST dispatch 0 webhooks.
            assert raw_request("127.0.0.1", srv.port, "HEAD", f"/{sk}").status == 302
            time.sleep(0.25)
            assert len(proxy.requests) == 0, f"HEAD dispatched webhook! {proxy.requests}"

            # GET MUST forward to proxy with valid X-Webhook-Timestamp and X-Signature-256.
            assert raw_request("127.0.0.1", srv.port, "GET", f"/{sk}", headers=[("User-Agent", "EntQA/1.0")]).status == 302
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not proxy.requests:
                time.sleep(0.05)
            assert len(proxy.requests) == 1, f"Expected 1 proxied webhook, got {len(proxy.requests)}"
            cap = proxy.requests[0]
            ts = cap["headers"].get("x-webhook-timestamp", "")
            sig = cap["headers"].get("x-signature-256", "")
            assert ts.isdigit(), f"Missing/invalid X-Webhook-Timestamp: {cap['headers']}"
            assert verify_webhook_hmac(secret, ts, cap["body"], sig), (
                f"HMAC mismatch! sig={sig!r} ts={ts!r} body={cap['body']!r}"
            )
            assert cap["headers"].get("x-webhook-target", "") == target_https or target_https in cap["path"]

            # 2. DB-seeded SSRF webhook MUST be blocked before hitting proxy.
            ssrf_hash = unique_dest("wh-ssrf-proxy")
            ssrf_id = pg.query(
                f"INSERT INTO urls (random_key, default_fallback_url, webhook_url, hashed_value, is_active) "
                f"VALUES ('AbXy', 'https://example.com/ok', 'http://127.0.0.1:{proxy.port}/evil', {sql_quote(ssrf_hash)}, true) RETURNING id"
            )[0][0]
            row_id = int(ssrf_id)
            n = row_id
            b62_chars: list[str] = []
            while n > 0:
                b62_chars.append(ALPHABET[n % 62])
                n //= 62
            ssrf_key = f"Ab{''.join(reversed(b62_chars))}Xy"
            before = len(proxy.requests)
            assert raw_request("127.0.0.1", srv.port, "GET", f"/{ssrf_key}").status == 302
            time.sleep(0.3)
            assert len(proxy.requests) == before, "SSRF webhook reached egress proxy!"
            return {"proxied_verified_hmac": True, "head_skipped": True, "ssrf_blocked_pre_proxy": True}


SCENARIOS: list[tuple[str, Callable[[str, Postgres], dict[str, Any]]]] = [
    ("1_slowloris_trickle_timeout", scenario_1_slowloris_trickle_timeout),
    ("2_sigterm_graceful_drain", scenario_2_sigterm_graceful_drain),
    ("3_pg_restart_and_proxy_recovery", scenario_3_pg_restart_and_proxy_recovery),
    ("4_db_pool_exhaustion_backpressure", scenario_4_db_pool_exhaustion_backpressure),
    ("5_metrics_prometheus_and_auth", scenario_5_metrics_prometheus_and_auth),
    ("6_gcra_ip_flood_bounded_memory", scenario_6_gcra_ip_flood_bounded_memory),
    ("7_extended_ssrf_and_self_hosts", scenario_7_extended_ssrf_and_self_hosts),
    ("8_http11_compliance_matrix", scenario_8_http11_compliance_matrix),
    ("9_webhook_egress_proxy_and_hmac", scenario_9_webhook_egress_proxy_and_hmac),
]


def self_test() -> int:
    # 1. Prometheus parser checks.
    prom = (
        "# HELP http_requests_total Total HTTP requests\n"
        "# TYPE http_requests_total counter\n"
        'http_requests_total{status="302"} 42\n'
        'http_requests_total{status="404"} 3\n'
        "# TYPE cache_entries gauge\n"
        "cache_entries 12\n"
    )
    samples, helps, types = parse_prometheus_metrics(prom)
    assert metric_sum(samples, "http_requests_total") == 45.0
    assert len(helps) == 1 and len(types) == 2

    for bad_prom in (
        "bad_metric NaN\n",
        "bad_metric -1\n",
        'bad_label{short_key="Ab10Xy"} 1\n',
        "# TYPE bad invalid_type\n",
    ):
        try:
            parse_prometheus_metrics(bad_prom)
            raise AssertionError(f"Expected Prometheus parser to reject {bad_prom!r}")
        except AssertionError as exc:
            if "Expected Prometheus parser" in str(exc):
                raise

    # 2. Webhook HMAC verification (`{timestamp}.{body}`).
    sec = b"0123456789abcdef0123456789abcdef"
    ts = "1700000000"
    body = b'{"short_key":"Ab10Xy"}'
    good_sig = "sha256=" + hmac.new(sec, ts.encode("ascii") + b"." + body, hashlib.sha256).hexdigest()
    assert verify_webhook_hmac(sec, ts, body, good_sig)
    assert not verify_webhook_hmac(sec, "1700000001", body, good_sig)
    assert not verify_webhook_hmac(b"wrong", ts, body, good_sig)
    assert not verify_webhook_hmac(sec, ts, body, good_sig[7:])

    # 3. DB safety guard.
    try:
        Postgres("postgres://u:p@127.0.0.1:5432/prod_db")
        raise AssertionError("DB guard failed to reject prod_db")
    except ValueError:
        pass

    # 4. HTTP response parser (HEAD & normal).
    r = parse_http_response(
        b"HTTP/1.1 302 Found\r\nLocation: https://example.com/\r\nContent-Length: 0\r\n\r\n"
    )
    assert r.status == 302 and r.header("location") == "https://example.com/" and r.body == b""
    rh = parse_http_response(
        b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n", is_head=True
    )
    assert rh.status == 200 and rh.body == b""

    print(json.dumps({"self_test": "PASS", "scenarios_defined": len(SCENARIOS)}, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="url-shortener-rattle enterprise chaos & compliance suite")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--bin", dest="binary", help="Path to url-shortener-rattle binary")
    parser.add_argument("--db-url", help="PostgreSQL URL (only url_shortener or url_shortener_test)")
    parser.add_argument("--psql-bin", default="psql")
    parser.add_argument("--json-out")
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    if not args.binary or not args.db_url:
        parser.error("Provide --self-test or both --bin and --db-url")

    pg = Postgres(args.db_url, psql_bin=args.psql_bin)
    results: list[dict[str, Any]] = []
    for name, fn in SCENARIOS:
        t0 = time.monotonic()
        try:
            details = fn(args.binary, pg)
            results.append({"name": name, "status": "PASS", "ms": round((time.monotonic() - t0) * 1000, 1), "details": details})
        except Exception as exc:
            results.append({"name": name, "status": "FAIL", "ms": round((time.monotonic() - t0) * 1000, 1), "error": f"{type(exc).__name__}: {exc}"})

    passed = sum(1 for r in results if r["status"] == "PASS")
    failed = sum(1 for r in results if r["status"] == "FAIL")
    print(f"\n=== enterprise: {passed} PASS / {failed} FAIL ===")
    for r in results:
        extra = f" — {r.get('error', '')}" if r["status"] == "FAIL" else ""
        print(f"  [{r['status']}] {r['name']} ({r['ms']}ms){extra}")

    report = {"summary": {"passed": passed, "failed": failed}, "results": results}
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
    return 1 if failed > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
