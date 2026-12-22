#!/usr/bin/env python3
"""Language-agnostic black-box E2E, fuzz, and parity test suite for url-shortener.

Runs identically against the reference Rust binary and the Rattle binary using
real PostgreSQL 15. Zero third-party Python packages required (stdlib + psql).

Examples:
  # Self-test internal oracles (no PG or server needed)
  python3 tests/e2e_parity.py --self-test

  # Test an already-running server
  python3 tests/e2e_parity.py --base-url http://127.0.0.1:3000 \
      --db-url postgres://postgres:postgres@127.0.0.1:5432/url_shortener_test --skip-slow

  # Spawn and test a binary (includes isolated rate-limit & SIGTERM drain tests)
  python3 tests/e2e_parity.py --binary ./url-shortener-rattle --mode rattle \
      --db-url postgres://postgres:postgres@127.0.0.1:5432/url_shortener_test

  # Compare Rust and Rattle head-to-head
  python3 tests/e2e_parity.py --compare-rust /path/to/rust-bin \
      --compare-rattle /path/to/rattle-bin \
      --db-url postgres://postgres:postgres@127.0.0.1:5432/url_shortener_test
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import hashlib
import http.client
import json
import os
import random
import re
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Callable

ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
ALLOWED_DB_NAMES = {"url_shortener", "url_shortener_test"}
GOLDEN_V2_EMPTY_OPTIONAL_HASH = (
    "23816ffeebf1a435bbd72fd2323da9724c70cd4f7837d81cf3a9de93f8fe185a"
)
SCRIPT_MAX_BODY = 32 * 1024

FIELD_ORDER = [
    "defaultFallbackUrl",
    "iosDeepLink",
    "iosFallbackUrl",
    "androidDeepLink",
    "androidFallbackUrl",
    "ogTitle",
    "ogDescription",
    "ogImageUrl",
    "webhookUrl",
]


# ---------------------------------------------------------------------------
# Pure reference oracles (matching Rust src/short_key.rs, src/links.rs, src/redirect.rs)
# ---------------------------------------------------------------------------

def base62_encode(value: int) -> str:
    if value <= 0:
        raise ValueError("id must be positive")
    out: list[str] = []
    n = value
    while n > 0:
        out.append(ALPHABET[n % 62])
        n //= 62
    return "".join(reversed(out))


def encode_short_key(row_id: int, random_key: str) -> str | None:
    if row_id <= 0 or not random_key.isascii() or not random_key.isalnum():
        return None
    b62 = base62_encode(row_id)
    if len(random_key) == 4:
        return f"{random_key[:2]}{b62}{random_key[2:]}"
    if len(random_key) == 2:
        if row_id > 3843:
            return None
        return f"{random_key[0]}{b62}{random_key[1]}"
    return None


def parse_short_key(key: str) -> tuple[int, str] | None:
    if not key.isascii() or not key.isalnum():
        return None
    n = len(key)
    if 5 <= n <= 15:
        middle = key[2 : n - 2]
        rk = key[:2] + key[n - 2 :]
    elif 3 <= n <= 4:
        middle = key[1 : n - 1]
        rk = key[0] + key[n - 1]
    else:
        return None
    if not middle or middle[0] == "0":
        return None
    row_id = 0
    for ch in middle:
        idx = ALPHABET.index(ch)
        row_id = row_id * 62 + idx
        if row_id > (1 << 63) - 1:
            return None
    return row_id, rk


def dedupe_hash_v2(fields: dict[str, str | None]) -> str:
    h = hashlib.sha256()
    h.update(b"v2\x00")
    for name in FIELD_ORDER:
        val = fields.get(name)
        if val is not None:
            raw = val.encode("utf-8")
            h.update(b"\x01")
            h.update(struct.pack("<I", len(raw)))
            h.update(raw)
        else:
            h.update(b"\x00")
    return h.hexdigest()


def extract_last_bare_script(html: str) -> str | None:
    idx = html.rfind("<script>")
    if idx < 0:
        return None
    rest = html[idx + len("<script>") :]
    end = rest.find("</script>")
    if end < 0:
        return None
    return rest[:end]


def expected_csp_sha256(html: str) -> str:
    script = extract_last_bare_script(html)
    assert script is not None, "HTML missing bare <script>...</script>"
    normalized = script.replace("\r\n", "\n").replace("\r", "\n")
    digest = hashlib.sha256(normalized.encode("utf-8")).digest()
    return base64.b64encode(digest).decode("ascii")


def check_csp_header(headers: dict[str, str], html: str) -> None:
    csp = get_header(headers, "content-security-policy")
    assert csp is not None, f"Missing Content-Security-Policy header; got {headers}"
    digest = expected_csp_sha256(html)
    needle = f"'sha256-{digest}'"
    assert needle in csp, f"CSP missing {needle}; got {csp!r}"
    assert "frame-ancestors 'none'" in csp, f"CSP missing frame-ancestors 'none'; got {csp!r}"


def get_header(headers: dict[str, str], name: str) -> str | None:
    target = name.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return v
    return None


def get_headers_all(headers: list[tuple[str, str]], name: str) -> list[str]:
    target = name.lower()
    return [v for k, v in headers if k.lower() == target]


def unique_dest(tag: str = "t") -> str:
    return f"https://example.com/test/{tag}-{time.time_ns()}-{random.getrandbits(64)}"


# ---------------------------------------------------------------------------
# Minimal HTTP/1.1 client & raw socket helpers
# ---------------------------------------------------------------------------

@dataclass
class HttpResp:
    status: int
    reason: str
    headers: dict[str, str]
    raw_headers: list[tuple[str, str]]
    body: bytes

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))

    def header(self, name: str) -> str | None:
        return get_header(self.headers, name)


def raw_request(
    host: str,
    port: int,
    method: str,
    path: str,
    headers: list[tuple[str, str]] | None = None,
    body: bytes = b"",
    timeout: float = 10.0,
) -> HttpResp:
    """Send an exact raw HTTP/1.1 request (supports /%FF, duplicate headers, etc.)."""
    hdrs = list(headers or [])
    if not any(k.lower() == "host" for k, _ in hdrs):
        hdrs.append(("Host", f"{host}:{port}"))
    if body and not any(
        k.lower() in ("content-length", "transfer-encoding") for k, _ in hdrs
    ):
        hdrs.append(("Content-Length", str(len(body))))
    if not any(k.lower() == "connection" for k, _ in hdrs):
        hdrs.append(("Connection", "close"))

    lines = [f"{method} {path} HTTP/1.1"]
    for k, v in hdrs:
        lines.append(f"{k}: {v}")
    wire = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body

    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(wire)
        data = recv_until_eof(sock, timeout=timeout)
    return parse_single_http_response(data, is_head=(method.upper() == "HEAD"))


def recv_until_eof(sock: socket.socket, timeout: float = 10.0) -> bytes:
    deadline = time.monotonic() + timeout
    chunks: list[bytes] = []
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        sock.settimeout(remaining)
        try:
            chunk = sock.recv(65536)
        except TimeoutError:
            break
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


def decode_chunked(data: bytes) -> bytes:
    out = bytearray()
    pos = 0
    while pos < len(data):
        crlf = data.find(b"\r\n", pos)
        if crlf < 0:
            break
        size_str = data[pos:crlf].split(b";", 1)[0].strip()
        if not size_str:
            break
        size = int(size_str, 16)
        pos = crlf + 2
        if size == 0:
            break
        out.extend(data[pos : pos + size])
        pos += size + 2
    return bytes(out)


def parse_single_http_response(data: bytes, is_head: bool = False) -> HttpResp:
    sep = data.find(b"\r\n\r\n")
    if sep < 0:
        raise AssertionError(f"Incomplete HTTP response ({len(data)} bytes): {data[:200]!r}")
    head = data[:sep].decode("latin-1")
    rest = data[sep + 4 :]
    lines = head.split("\r\n")
    parts = lines[0].split(" ", 2)
    if len(parts) < 2 or not parts[0].startswith("HTTP/1."):
        raise AssertionError(f"Malformed HTTP status line: {lines[0]!r}")
    status = int(parts[1])
    reason = parts[2] if len(parts) > 2 else ""
    raw_headers: list[tuple[str, str]] = []
    hdr_map: dict[str, str] = {}
    for line in lines[1:]:
        if ":" not in line:
            raise AssertionError(f"Malformed HTTP header line: {line!r}")
        k, v = line.split(":", 1)
        k_s, v_s = k.strip(), v.strip()
        raw_headers.append((k_s, v_s))
        hdr_map[k_s.lower()] = v_s

    if is_head or status in (204, 304) or (100 <= status < 200):
        body = rest if is_head else b""
    else:
        te = hdr_map.get("transfer-encoding", "").lower()
        if "chunked" in te:
            body = decode_chunked(rest)
        elif "content-length" in hdr_map:
            cl = int(hdr_map["content-length"])
            body = rest[:cl]
        else:
            body = rest
    return HttpResp(status=status, reason=reason, headers=hdr_map, raw_headers=raw_headers, body=body)


def parse_pipelined_responses(data: bytes, count: int) -> list[HttpResp]:
    """Parse exactly `count` HTTP/1.1 responses from a pipelined stream."""
    responses: list[HttpResp] = []
    pos = 0
    for _ in range(count):
        sep = data.find(b"\r\n\r\n", pos)
        if sep < 0:
            raise AssertionError(
                f"Expected {count} pipelined responses, got {len(responses)} before EOF"
            )
        head = data[pos:sep].decode("latin-1")
        lines = head.split("\r\n")
        parts = lines[0].split(" ", 2)
        status = int(parts[1])
        reason = parts[2] if len(parts) > 2 else ""
        raw_headers: list[tuple[str, str]] = []
        hdr_map: dict[str, str] = {}
        for line in lines[1:]:
            k, v = line.split(":", 1)
            raw_headers.append((k.strip(), v.strip()))
            hdr_map[k.strip().lower()] = v.strip()
        body_start = sep + 4
        if status in (204, 304) or (100 <= status < 200):
            body = b""
            pos = body_start
        elif "chunked" in hdr_map.get("transfer-encoding", "").lower():
            end_marker = data.find(b"0\r\n\r\n", body_start)
            if end_marker < 0:
                raise AssertionError("Unterminated chunked response in pipeline")
            body = decode_chunked(data[body_start : end_marker + 5])
            pos = end_marker + 5
        elif "content-length" in hdr_map:
            cl = int(hdr_map["content-length"])
            body = data[body_start : body_start + cl]
            pos = body_start + cl
        else:
            body = data[body_start:]
            pos = len(data)
        responses.append(HttpResp(status, reason, hdr_map, raw_headers, body))
    return responses


def raw_wire_exchange(host: str, port: int, wire: bytes, timeout: float = 5.0) -> bytes:
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        try:
            sock.sendall(wire)
        except OSError:
            pass
        return recv_until_eof(sock, timeout=timeout)


# ---------------------------------------------------------------------------
# PostgreSQL helper (via psql CLI, guarded to safe DB names)
# ---------------------------------------------------------------------------

def sql_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


class Postgres:
    def __init__(self, db_url: str, psql_bin: str = "psql") -> None:
        parsed = urllib.parse.urlparse(db_url)
        if parsed.scheme not in ("postgres", "postgresql"):
            raise ValueError(f"Unsupported DB URL scheme: {parsed.scheme}")
        db_name = parsed.path.lstrip("/")
        if db_name not in ALLOWED_DB_NAMES:
            raise ValueError(
                f"Refusing to run E2E tests against unexpected database: {db_name!r} "
                f"(allowed: {sorted(ALLOWED_DB_NAMES)})"
            )
        self.db_url = db_url
        self.db_name = db_name
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or 5432
        self.user = urllib.parse.unquote(parsed.username or "postgres")
        self.password = urllib.parse.unquote(parsed.password or "postgres")
        self.psql_bin = psql_bin

    def query(self, sql: str) -> list[list[str]]:
        proc = subprocess.run(
            [self.psql_bin, self.db_url, "-v", "ON_ERROR_STOP=1", "-At", "-F", "\t", "-c", sql],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"psql failed ({proc.returncode}): {proc.stderr.strip()}\nSQL: {sql}")
        rows: list[list[str]] = []
        for line in proc.stdout.splitlines():
            if line:
                rows.append(line.split("\t"))
        return rows

    def scalar(self, sql: str) -> str:
        rows = self.query(sql)
        assert rows and rows[0], f"Expected scalar row from SQL: {sql}"
        return rows[0][0]

    def exec(self, sql: str) -> None:
        self.query(sql)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class ServerProcess:
    def __init__(
        self,
        binary: str,
        pg: Postgres,
        burst: int = 200,
        rate: int = 100,
        cors_origins: str | None = "https://trusted.example,https://app.example.com",
        run_migrations: bool = True,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self.binary = binary
        self.port = free_port()
        self.env = os.environ.copy()
        self.env.update(
            {
                "RUST_ENV": "production",
                "SERVER_PORT": str(self.port),
                "DB_HOST": pg.host,
                "DB_PORT": str(pg.port),
                "DB_USER": pg.user,
                "DB_PASSWORD": pg.password,
                "DB_NAME": pg.db_name,
                "RATE_LIMIT_PER_SECOND": str(rate),
                "RATE_LIMIT_BURST_SIZE": str(burst),
                "RUN_MIGRATIONS": "true" if run_migrations else "false",
                # Legacy env vars MUST be safely ignored (Invariant #3)
                "REDIS_HOST": "nonexistent-legacy-redis",
                "JWT_SECRET": "legacy-ignored-secret",
            }
        )
        if cors_origins is not None:
            self.env["CORS_ORIGINS"] = cors_origins
        else:
            self.env.pop("CORS_ORIGINS", None)
        if extra_env:
            self.env.update(extra_env)
        self.proc: subprocess.Popen[bytes] | None = None
        self.log_file = tempfile.TemporaryFile()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self, timeout: float = 20.0) -> None:
        self.proc = subprocess.Popen(
            [self.binary],
            env=self.env,
            stdout=self.log_file,
            stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"Server {self.binary} exited early with code {self.proc.returncode}:\n"
                    f"{self.read_logs()}"
                )
            try:
                r = raw_request("127.0.0.1", self.port, "GET", "/ready", timeout=1.0)
                if r.status == 200:
                    return
            except OSError:
                pass
            time.sleep(0.1)
        raise RuntimeError(
            f"Server {self.binary} failed to become ready on port {self.port}:\n"
            f"{self.read_logs()}"
        )

    def read_logs(self) -> str:
        self.log_file.seek(0)
        return self.log_file.read().decode("utf-8", errors="replace")[-4000:]

    def stop_graceful(self, timeout: float = 10.0) -> int:
        if self.proc is None:
            return 0
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                rc = self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                rc = self.proc.wait(timeout=5)
                raise AssertionError(f"Server did not exit within {timeout}s of SIGTERM (killed)")
        else:
            rc = self.proc.returncode
        self.log_file.close()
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
        try:
            self.log_file.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Local SSRF canary HTTP server (proves dispatch-time SSRF guard blocks loopback)
# ---------------------------------------------------------------------------

class CanaryServer:
    def __init__(self) -> None:
        self.hits: list[str] = []
        hits = self.hits

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                hits.append(self.path)
                self.send_response(200)
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                hits.append(self.path)
                self.send_response(200)
                self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self.server.server_address[1])
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> "CanaryServer":
        self.thread.start()
        return self

    def __exit__(self, *_: Any) -> None:
        self.server.shutdown()
        self.server.server_close()


# ---------------------------------------------------------------------------
# Test runner
# ---------------------------------------------------------------------------

@dataclass
class TestCtx:
    host: str
    port: int
    pg: Postgres | None
    cors_enabled: bool = True
    strict_rate_limit: bool = False
    reject_chunked: bool = False
    expect_rattle_extras: bool = False
    skip_slow: bool = False
    takedown_wait: float = 62.0
    ip_counter: int = 1
    created_ids: list[int] = field(default_factory=list)
    canary: CanaryServer | None = None

    def next_client_ip(self) -> str:
        # Loopback peer is trusted; rotating CF-Connecting-IP isolates tests cleanly.
        idx = self.ip_counter
        self.ip_counter += 1
        a = (idx // 250) % 250
        b = (idx % 250) + 1
        return f"198.51.{a}.{b}"

    def req(
        self,
        method: str,
        path: str,
        headers: list[tuple[str, str]] | None = None,
        body: bytes = b"",
        timeout: float = 10.0,
    ) -> HttpResp:
        return raw_request(self.host, self.port, method, path, headers=headers, body=body, timeout=timeout)

    def get(self, path: str, headers: list[tuple[str, str]] | None = None) -> HttpResp:
        return self.req("GET", path, headers=headers)

    def head(self, path: str, headers: list[tuple[str, str]] | None = None) -> HttpResp:
        return self.req("HEAD", path, headers=headers)

    def post_raw(
        self,
        body: bytes,
        extra_headers: list[tuple[str, str]] | None = None,
        content_type: str | None = "application/json",
        rotate_ip: bool = True,
    ) -> HttpResp:
        hdrs: list[tuple[str, str]] = []
        if content_type is not None:
            hdrs.append(("Content-Type", content_type))
        if rotate_ip and not any(k.lower() == "cf-connecting-ip" for k, _ in (extra_headers or [])):
            hdrs.append(("CF-Connecting-IP", self.next_client_ip()))
        if extra_headers:
            hdrs.extend(extra_headers)
        return self.req("POST", "/v1/urls", headers=hdrs, body=body)

    def create(
        self,
        payload: dict[str, Any],
        extra_headers: list[tuple[str, str]] | None = None,
        rotate_ip: bool = True,
    ) -> HttpResp:
        return self.post_raw(
            json.dumps(payload).encode("utf-8"),
            extra_headers=extra_headers,
            rotate_ip=rotate_ip,
        )

    def assert_nosniff(self, resp: HttpResp, label: str = "") -> None:
        val = resp.header("x-content-type-options")
        assert val == "nosniff", f"{label} expected X-Content-Type-Options: nosniff, got {val!r}"

    def track_key(self, short_key: str) -> None:
        parsed = parse_short_key(short_key)
        if parsed is not None:
            self.created_ids.append(parsed[0])


def run_test(name: str, fn: Callable[[TestCtx], dict[str, Any] | None], ctx: TestCtx) -> dict[str, Any]:
    t0 = time.monotonic()
    try:
        details = fn(ctx) or {}
        if details.get("skipped"):
            return {"name": name, "status": "SKIP", "ms": round((time.monotonic() - t0) * 1000, 1), "details": details}
        return {"name": name, "status": "PASS", "ms": round((time.monotonic() - t0) * 1000, 1), "details": details}
    except Exception as exc:
        return {
            "name": name,
            "status": "FAIL",
            "ms": round((time.monotonic() - t0) * 1000, 1),
            "error": f"{type(exc).__name__}: {exc}",
        }


# ---------------------------------------------------------------------------
# Individual test cases (mirroring ALL 15 tests in tests/api.rs + extended QA)
# ---------------------------------------------------------------------------

def test_index_sets_csp_without_cookies(ctx: TestCtx) -> dict[str, Any]:
    r = ctx.get("/")
    assert r.status == 200, f"expected 200, got {r.status}"
    ctx.assert_nosniff(r, "GET /")
    assert r.header("cache-control") == "no-cache", f"got {r.header('cache-control')!r}"
    assert r.header("set-cookie") is None, "index must not emit Set-Cookie"
    html = r.text()
    check_csp_header(r.headers, html)
    # Single-script, no-CDN, no inline event/style invariants (AGENTS.md #6)
    assert html.count("<script>") == 1
    assert html.count("<script") == 1
    assert html.count("</script>") == 1
    assert html.count("<style>") == 1
    assert 'style="' not in html
    assert "onclick=" not in html
    assert "https://cdn." not in html and "fonts.googleapis.com" not in html
    script = extract_last_bare_script(html) or ""
    assert "{{" not in script and "{%" not in script
    return {"status": r.status, "has_csp_hash": True}


def test_health_and_ready_report_database_status(ctx: TestCtx) -> dict[str, Any]:
    h = ctx.get("/health")
    assert h.status == 200, f"health expected 200, got {h.status}"
    ctx.assert_nosniff(h, "GET /health")
    hj = h.json()
    assert hj.get("status") == "ok", f"unexpected /health body: {hj}"

    rd = ctx.get("/ready")
    assert rd.status == 200, f"ready expected 200, got {rd.status}"
    ctx.assert_nosniff(rd, "GET /ready")
    assert rd.json() == {"status": "ok", "database": "connected"}, f"unexpected /ready body: {rd.text()}"
    if ctx.expect_rattle_extras:
        assert hj.get("engine") == "rattle", f"expected engine='rattle' in /health, got {hj}"
        assert h.header("date") is not None, "expected 1s-cached Date header on Rattle responses"
        mp = ctx.get("/.well-known/rattle-proofs.json")
        assert mp.status == 200, f"expected 200 for /.well-known/rattle-proofs.json, got {mp.status}"
        ctx.assert_nosniff(mp, "GET /.well-known/rattle-proofs.json")
        assert ".collab/" not in mp.text(), f"proofs manifest leaked .collab/: {mp.text()}"
        mj = mp.json()
        for k in ("service", "version", "target", "compiler", "verdict", "theorems", "tcb_not_verified"):
            assert k in mj, f"proofs manifest missing key {k!r}: {mj}"
        mh = ctx.head("/.well-known/rattle-proofs.json")
        assert mh.status == 200 and mh.body == b"", f"HEAD proofs manifest mismatch: {mh.status}"
    return {"health_status": hj["status"], "ready": rd.json(), "rattle_extras": ctx.expect_rattle_extras}


def test_cross_origin_guard_and_edge_cases(ctx: TestCtx) -> dict[str, Any]:
    url = unique_dest("cors")
    payload = {"defaultFallbackUrl": url}

    # Direct API client (no Fetch Metadata, no Origin) succeeds in 1 call.
    r1 = ctx.create(payload)
    assert r1.status == 201, f"direct API expected 201, got {r1.status}: {r1.text()}"
    ctx.assert_nosniff(r1)
    k = r1.json()["short_key"]
    ctx.track_key(k)

    # Same-origin browser request succeeds.
    r2 = ctx.create(payload, extra_headers=[("Sec-Fetch-Site", "same-origin")])
    assert r2.status == 200, f"same-origin expected 200, got {r2.status}: {r2.text()}"

    # Fetch Metadata 'none' succeeds.
    r2b = ctx.create(payload, extra_headers=[("Sec-Fetch-Site", "none")])
    assert r2b.status == 200, f"sec-fetch-site:none expected 200, got {r2b.status}"

    # Untrusted cross-site browser request rejected with 403 JSON.
    blocked_cases = [
        [("Sec-Fetch-Site", "cross-site"), ("Origin", "https://evil.example")],
        [("Sec-Fetch-Site", "same-site"), ("Origin", "https://evil.example")],
        [("Sec-Fetch-Site", "cross-site")],  # missing Origin
        [("Origin", "https://evil.test"), ("Host", "u.lou2.kr")],
        [("Origin", "null"), ("Host", "u.lou2.kr")],
        # Duplicate Sec-Fetch-Site
        [("Sec-Fetch-Site", "same-origin"), ("Sec-Fetch-Site", "cross-site")],
        # Duplicate Origin
        [("Origin", "https://u.lou2.kr"), ("Origin", "https://evil.test"), ("Host", "u.lou2.kr")],
        # Trusted peer (127.0.0.1) X-Forwarded-Proto scheme downgrade
        [("Origin", "http://u.lou2.kr"), ("Host", "u.lou2.kr"), ("X-Forwarded-Proto", "https")],
        # Duplicate X-Forwarded-Proto
        [("Origin", "https://u.lou2.kr"), ("Host", "u.lou2.kr"), ("X-Forwarded-Proto", "https"), ("X-Forwarded-Proto", "http")],
        # Host with userinfo '@'
        [("Origin", "https://u.lou2.kr"), ("Host", "user@u.lou2.kr")],
    ]
    for idx, hdrs in enumerate(blocked_cases):
        rb = ctx.create(payload, extra_headers=hdrs)
        assert rb.status == 403, f"case {idx} {hdrs} expected 403, got {rb.status}: {rb.text()}"
        ctx.assert_nosniff(rb)
        assert rb.json() == {"error": "Cross-origin request rejected"}, f"case {idx}: {rb.text()}"

    # Older browser Origin matching Host + default port + proxy scheme succeeds.
    matching = ctx.create(
        payload,
        extra_headers=[
            ("Origin", "https://u.lou2.kr"),
            ("Host", "u.lou2.kr:443"),
            ("X-Forwarded-Proto", "https"),
        ],
    )
    assert matching.status == 200, f"matching origin/host/proto expected 200, got {matching.status}: {matching.text()}"

    # Case-insensitive host match
    matching_ci = ctx.create(
        payload,
        extra_headers=[("Origin", "http://EXAMPLE.ORG"), ("Host", "example.org:80")],
    )
    assert matching_ci.status == 200, f"case-insensitive host expected 200, got {matching_ci.status}"

    if ctx.cors_enabled:
        allowed = ctx.create(
            payload,
            extra_headers=[
                ("Sec-Fetch-Site", "cross-site"),
                ("Origin", "https://trusted.example"),
            ],
        )
        assert allowed.status == 200, f"allow-listed cross-site expected 200, got {allowed.status}: {allowed.text()}"

    return {"blocked_cases_passed": len(blocked_cases)}


def test_invalid_urls_json_and_limits(ctx: TestCtx) -> dict[str, Any]:
    bad_fields = [
        ("defaultFallbackUrl", "javascript:0"),
        ("defaultFallbackUrl", "   "),
        ("defaultFallbackUrl", "ftp://example.com/"),
        ("defaultFallbackUrl", "https://example.com/" + "a" * 2048),
        ("iosDeepLink", "data:text/plain,blocked"),
        ("iosDeepLink", "vbscript:0"),
        ("iosDeepLink", "file:///tmp/a"),
        ("iosDeepLink", "blob:https://example.com/x"),
        ("iosDeepLink", "about:blank"),
        ("androidDeepLink", "javascript:alert(1)"),
        ("androidFallbackUrl", "https://example.com/\r\n"),
        ("iosFallbackUrl", "https://example.com/\tfoo"),
        ("ogImageUrl", "data:image/png;base64,AAAA"),
        ("ogTitle", "a" * 201),
        ("ogTitle", "가" * 201),
        ("ogTitle", "bad\x00title"),
        ("ogDescription", "b" * 501),
        ("ogDescription", "가" * 501),
        ("ogDescription", "bad\x00desc"),
        ("webhookUrl", "http://127.0.0.1/"),
        ("webhookUrl", "http://169.254.169.254/"),
    ]
    for name, value in bad_fields:
        payload = {"defaultFallbackUrl": "https://example.com/"}
        payload[name] = value
        r = ctx.create(payload)
        assert r.status == 400, f"{name}={value!r} expected 400, got {r.status}: {r.text()}"
        ctx.assert_nosniff(r)
        err = r.json().get("error")
        assert isinstance(err, str) and name in err, f"{name}: error {err!r} does not mention {name}"

    # Unicode scalar count (200 Korean chars = 600 UTF-8 bytes) MUST succeed!
    ok_unicode = ctx.create({
        "defaultFallbackUrl": unique_dest("unicode"),
        "ogTitle": "가" * 200,
        "ogDescription": "나" * 500,
    })
    assert ok_unicode.status == 201, f"200 Korean chars ogTitle should pass, got {ok_unicode.status}: {ok_unicode.text()}"
    ctx.track_key(ok_unicode.json()["short_key"])

    # JSON \u0000 escape inside ogTitle / ogDescription must decode to NUL and fail with 400
    for fld in ("ogTitle", "ogDescription"):
        raw_nul = (
            '{"defaultFallbackUrl":"https://example.com/","' + fld + '":"a\\u0000b"}'
        ).encode("utf-8")
        rn = ctx.post_raw(raw_nul)
        assert rn.status == 400 and fld in rn.json().get("error", ""), (
            f"JSON \\u0000 in {fld} expected 400 mentioning {fld}, got {rn.status}: {rn.text()}"
        )

    # Malformed JSON -> 400, wrong type -> 422, wrong Content-Type -> 415, >32 KiB -> 413
    cases = [
        (b"{", "application/json", 400),
        (b"", "application/json", 400),
        (b'{"defaultFallbackUrl":"https://example.com/",}', "application/json", 400),
        (b'{"defaultFallbackUrl":"https://example.com/"} trailing', "application/json", 400),
        (b'{"defaultFallbackUrl":42}', "application/json", 422),
        (b'{"defaultFallbackUrl":"https://example.com/"}', "text/plain", 415),
        (b'{"defaultFallbackUrl":"https://example.com/"}', None, 415),
        (b"x" * (33 * 1024), "application/json", 413),
        (b"x" * (SCRIPT_MAX_BODY + 1), "application/json", 413),
    ]
    for body, ctype, expected_status in cases:
        r = ctx.post_raw(body, content_type=ctype)
        assert r.status == expected_status, (
            f"len={len(body)} ctype={ctype!r} expected {expected_status}, got {r.status}: {r.text()}"
        )
        ctx.assert_nosniff(r)
        assert isinstance(r.json().get("error"), str), f"expected JSON error string: {r.text()}"

    # Exact 32 KiB boundary (valid JSON padded with spaces to exactly 32768 bytes) -> NOT 413
    base_json = json.dumps({"defaultFallbackUrl": unique_dest("32k")}).encode("utf-8")
    padded_32k = base_json + b" " * (SCRIPT_MAX_BODY - len(base_json))
    assert len(padded_32k) == SCRIPT_MAX_BODY
    r_32k = ctx.post_raw(padded_32k)
    assert r_32k.status == 201, f"exact 32 KiB valid JSON expected 201, got {r_32k.status}: {r_32k.text()}"
    ctx.track_key(r_32k.json()["short_key"])

    return {"bad_field_cases": len(bad_fields), "protocol_error_cases": len(cases)}


def test_ssrf_rejection_matrix(ctx: TestCtx) -> dict[str, Any]:
    blocked = [
        "http://127.0.0.1/",
        "http://127.0.0.1./",
        "http://0177.0.0.1/",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://127.1/",
        "http://10.0.0.1/",
        "http://172.16.0.1/",
        "http://172.17.0.1/",
        "http://172.31.255.255/",
        "http://192.168.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/",
        "http://0.0.0.0/",
        "http://224.0.0.1/",
        "http://240.0.0.1/",
        "http://192.0.0.1/",
        "http://192.0.2.1/",
        "http://192.88.99.1/",
        "http://198.18.0.1/",
        "http://198.51.100.1/",
        "http://203.0.113.1/",
        "http://[::1]/",
        "http://[::]/",
        "http://[fc00::1]/",
        "http://[fe80::1]/",
        "http://[ff00::1]/",
        "http://[2001:db8::1]/",
        "http://[2001:0::1]/",
        "http://[2002::1]/",
        "http://[3fff::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[::ffff:169.254.169.254]/",
        "http://[::ffff:10.0.0.1]/",
        "http://localhost./",
        "http://a.localhost/",
        "http://postgres/",
        "https://user@example.com/hook",
        "https://user:pass@example.com/hook",
    ]
    for target in blocked:
        r = ctx.create({"defaultFallbackUrl": "https://example.com/", "webhookUrl": target})
        assert r.status == 400, f"SSRF target {target!r} expected 400, got {r.status}: {r.text()}"
        assert "webhookUrl" in r.json().get("error", ""), f"expected webhookUrl in error: {r.text()}"
    return {"blocked_ssrf_targets": len(blocked)}


def test_exact_dedupe_normalization_and_hash_parity(ctx: TestCtx) -> dict[str, Any]:
    url = unique_dest("dedupe")
    r1 = ctx.create({"defaultFallbackUrl": f"  {url}  ", "ogTitle": "  Title  "})
    assert r1.status == 201, f"expected 201, got {r1.status}: {r1.text()}"
    j1 = r1.json()
    k1 = j1["short_key"]
    ctx.track_key(k1)
    assert j1 == {"created": True, "message": "URL shortened successfully", "short_key": k1}

    seq_before = ctx.pg.scalar("SELECT last_value FROM urls_id_seq") if ctx.pg else None

    # Duplicate with normalized fields and whitespace-only optional field -> 200, ZERO seq burn!
    r2 = ctx.create({
        "defaultFallbackUrl": url,
        "ogTitle": "Title",
        "ogDescription": "   ",
        "iosDeepLink": "  ",
    })
    assert r2.status == 200, f"expected 200, got {r2.status}: {r2.text()}"
    assert r2.json() == {"created": False, "message": "URL already exists", "short_key": k1}

    if ctx.pg:
        seq_after = ctx.pg.scalar("SELECT last_value FROM urls_id_seq")
        assert seq_before == seq_after, f"Sequence burned on duplicate! {seq_before} -> {seq_after}"
        parsed = parse_short_key(k1)
        assert parsed is not None
        db_hash = ctx.pg.scalar(f"SELECT hashed_value FROM urls WHERE id = {parsed[0]}")
        exp_hash = dedupe_hash_v2({"defaultFallbackUrl": url, "ogTitle": "Title"})
        assert db_hash == exp_hash, f"hashed_value mismatch: DB={db_hash} oracle={exp_hash}"

    # Verify exact fixed golden v2 SHA-256 vector in DB
    fixed = ctx.create({"defaultFallbackUrl": "https://example.com/"})
    assert fixed.status in (200, 201)
    fk = fixed.json()["short_key"]
    if ctx.pg:
        parsed_f = parse_short_key(fk)
        assert parsed_f is not None
        db_fixed_hash = ctx.pg.scalar(f"SELECT hashed_value FROM urls WHERE id = {parsed_f[0]}")
        assert db_fixed_hash == GOLDEN_V2_EMPTY_OPTIONAL_HASH, (
            f"Golden v2 hash mismatch: DB={db_fixed_hash} expected={GOLDEN_V2_EMPTY_OPTIONAL_HASH}"
        )

    # Distinct metadata produces distinct key
    for extra in [
        {"ogTitle": "Other title"},
        {"webhookUrl": "https://example.net/hook"},
        {"iosDeepLink": "myapp://open"},
        {"iosFallbackUrl": "https://apps.example.com/1"},
        {"androidDeepLink": "myapp://android"},
        {"androidFallbackUrl": "https://play.example.com/1"},
        {"ogDescription": "desc"},
        {"ogImageUrl": "https://cdn.example.com/img.png"},
    ]:
        payload = {"defaultFallbackUrl": url, "ogTitle": "Title"}
        payload.update(extra)
        rx = ctx.create(payload)
        assert rx.status == 201, f"distinct {extra} expected 201, got {rx.status}: {rx.text()}"
        kx = rx.json()["short_key"]
        ctx.track_key(kx)
        assert kx != k1, f"expected distinct key for {extra}"

    # Field boundary ambiguity test: "app:a:https://b" + None vs "app:a" + "https://b"
    b_url = unique_dest("boundary")
    ba = ctx.create({"defaultFallbackUrl": b_url, "iosDeepLink": "app:a:https://b"})
    bb = ctx.create({"defaultFallbackUrl": b_url, "iosDeepLink": "app:a", "iosFallbackUrl": "https://b"})
    assert ba.status == 201 and bb.status == 201
    ka, kb = ba.json()["short_key"], bb.json()["short_key"]
    ctx.track_key(ka)
    ctx.track_key(kb)
    assert ka != kb, "Boundary collision between iosDeepLink and iosFallbackUrl!"

    # WHATWG URL canonicalization parity
    host_nonce = f"norm-{time.time_ns()}-{random.getrandbits(32)}.example.com"
    c1 = ctx.create({"defaultFallbackUrl": f"https://{host_nonce.upper()}"})
    c2 = ctx.create({"defaultFallbackUrl": f"https://{host_nonce}:443/"})
    assert c1.status == 201 and c2.status == 200, (
        f"URL canonicalization mismatch: c1={c1.status} c2={c2.status}"
    )
    assert c1.json()["short_key"] == c2.json()["short_key"]
    ctx.track_key(c1.json()["short_key"])

    return {"sequence_zero_burn": bool(ctx.pg), "golden_hash_ok": True, "url_canon_ok": True}


def test_plain_redirect_and_head(ctx: TestCtx) -> dict[str, Any]:
    url = unique_dest("plain")
    cr = ctx.create({"defaultFallbackUrl": url})
    assert cr.status == 201
    k = cr.json()["short_key"]
    ctx.track_key(k)

    r = ctx.get(f"/{k}")
    assert r.status == 302, f"expected 302, got {r.status}"
    ctx.assert_nosniff(r)
    assert r.header("location") == url, f"Location mismatch: {r.header('location')!r} vs {url!r}"
    assert r.header("cache-control") == "private, no-cache"
    assert r.body == b"", f"302 body must be empty, got {len(r.body)} bytes"

    rq = ctx.get(f"/{k}?utm_source=parity")
    assert rq.status == 302 and rq.header("location") == url, (
        f"query-string redirect mismatch: {rq.status} {rq.header('location')!r}"
    )

    h = ctx.head(f"/{k}")
    assert h.status == 302, f"HEAD expected 302, got {h.status}"
    ctx.assert_nosniff(h)
    assert h.header("location") == url
    assert h.body == b"", f"HEAD body must be empty, got {len(h.body)} bytes"
    return {"status": 302, "head_status": h.status}


def test_rich_redirect_html_escaping_and_csp(ctx: TestCtx) -> dict[str, Any]:
    url = unique_dest("rich")
    xss_title = '"><em>unsafe</em><script>alert(1)</script>&\'test'
    xss_desc = '"><img src=x onerror=alert(2)>'
    cr = ctx.create({
        "defaultFallbackUrl": url,
        "iosDeepLink": "myapp://open?a=1&b=2",
        "iosFallbackUrl": "https://apps.example.com/app?x=1&y=2",
        "androidDeepLink": "myapp://android",
        "androidFallbackUrl": "https://play.example.com/app",
        "ogTitle": xss_title,
        "ogDescription": xss_desc,
        "ogImageUrl": "https://cdn.example.com/og.png?w=1200&h=630",
    })
    assert cr.status == 201, f"expected 201, got {cr.status}: {cr.text()}"
    k = cr.json()["short_key"]
    ctx.track_key(k)

    r = ctx.get(f"/{k}")
    assert r.status == 200, f"expected 200, got {r.status}"
    ctx.assert_nosniff(r)
    assert r.header("content-type") == "text/html; charset=utf-8"
    assert r.header("cache-control") == "private, no-cache"
    html = r.text()
    assert "myapp://open" in html
    assert "og:title" in html
    assert "twitter:card" in html and "summary_large_image" in html
    assert "<em>unsafe</em>" not in html, "HTML escape failed on ogTitle!"
    assert "<script>alert(1)</script>" not in html, "XSS <script> injected via ogTitle!"
    assert "<img src=x onerror=alert(2)>" not in html, "HTML escape failed on ogDescription!"
    # Required redirect.html behaviors (AGENTS.md)
    assert "location.replace" in html
    assert "maxTouchPoints" in html
    assert "visibilitychange" in html and "pagehide" in html and "blur" in html
    assert "Continue" in html
    check_csp_header(r.headers, html)

    # Also verify twitter:card == "summary" when ogImageUrl is absent
    cr_no_img = ctx.create({"defaultFallbackUrl": unique_dest("rich-noimg"), "ogTitle": "No Image"})
    assert cr_no_img.status == 201
    k_no_img = cr_no_img.json()["short_key"]
    ctx.track_key(k_no_img)
    r_no_img = ctx.get(f"/{k_no_img}")
    assert r_no_img.status == 200
    assert 'content="summary"' in r_no_img.text()

    h = ctx.head(f"/{k}")
    assert h.status == 200, f"HEAD rich redirect expected 200, got {h.status}"
    assert h.body == b"", f"HEAD rich redirect body must be empty, got {len(h.body)} bytes"
    assert h.header("content-type") == "text/html; charset=utf-8"
    return {"escaped_ok": True, "csp_ok": True, "head_status": h.status}


def seed_golden_legacy_rows(pg: Postgres) -> None:
    """Seed golden legacy fixture IDs before any test inserts rows and advance sequence past them."""
    pg.exec(
        """
        INSERT INTO urls (id, random_key, default_fallback_url, hashed_value)
        VALUES
            (1, 'AZ', 'https://example.com/legacy-id1', 'fixture-legacy-id1'),
            (61, 'AZ', 'https://example.com/legacy-id61', 'fixture-legacy-id61'),
            (62, 'AbXy', 'https://example.com/v1-id62', 'fixture-v1-id62'),
            (132, 'AZ', 'https://example.com/legacy-2char', 'fixture-legacy-2char-hash'),
            (12345, 'AbXy', 'https://example.com/existing-key', 'fixture-old-hash')
        ON CONFLICT (id) DO NOTHING;
        SELECT setval('urls_id_seq', GREATEST((SELECT COALESCE(MAX(id), 1) FROM urls), 20000));
        """
    )


def test_existing_legacy_keys_and_unsafe_rows(ctx: TestCtx) -> dict[str, Any]:
    if not ctx.pg:
        return {"skipped": True, "reason": "no --db-url provided"}

    # Idempotent safety call (primary seeding runs right after startup before test 1).
    seed_golden_legacy_rows(ctx.pg)

    for key, expected_status in [
        ("/A1Z", 302),
        ("/AzZ", 302),
        ("/Ab10Xy", 302),
        ("/A28Z", 302),
        ("/A28X", 404),
        ("/Ab3D7Xy", 302),
        ("/Ab3D7XY", 404),  # case-sensitive random_key!
    ]:
        r = ctx.get(key)
        assert r.status == expected_status, f"{key} expected {expected_status}, got {r.status}"
        ctx.assert_nosniff(r)

    # Unsafe legacy row (javascript:0) -> 404
    unsafe_hash = unique_dest("unsafe-legacy")
    unsafe_id = int(
        ctx.pg.scalar(
            f"INSERT INTO urls (random_key, default_fallback_url, hashed_value, is_active) "
            f"VALUES ('AbXy', 'javascript:0', {sql_quote(unsafe_hash)}, true) RETURNING id"
        )
    )
    ctx.created_ids.append(unsafe_id)
    assert ctx.get(f"/{encode_short_key(unsafe_id, 'AbXy')}").status == 404

    # Legacy row with unsafe optional ios_deep_link -> dropped on compile, serves plain 302
    opt_hash = unique_dest("legacy-unsafe-opt")
    opt_id = int(
        ctx.pg.scalar(
            f"INSERT INTO urls (random_key, default_fallback_url, ios_deep_link, hashed_value, is_active) "
            f"VALUES ('AbXy', 'https://example.com/safe-fallback', 'javascript:alert(1)', {sql_quote(opt_hash)}, true) RETURNING id"
        )
    )
    ctx.created_ids.append(opt_id)
    r_opt = ctx.get(f"/{encode_short_key(opt_id, 'AbXy')}")
    assert r_opt.status == 302 and r_opt.header("location") == "https://example.com/safe-fallback", (
        f"unsafe optional ios_deep_link must be dropped on compile, got {r_opt.status}"
    )

    # Dispatch-time SSRF guard: pre-seed webhook_url pointing to local canary!
    if ctx.canary is not None:
        ssrf_hash = unique_dest("legacy-ssrf-webhook")
        ssrf_url = f"http://127.0.0.1:{ctx.canary.port}/ssrf-hit"
        ssrf_id = int(
            ctx.pg.scalar(
                f"INSERT INTO urls (random_key, default_fallback_url, webhook_url, hashed_value, is_active) "
                f"VALUES ('AbXy', 'https://example.com/after-ssrf', {sql_quote(ssrf_url)}, {sql_quote(ssrf_hash)}, true) RETURNING id"
            )
        )
        ctx.created_ids.append(ssrf_id)
        before_hits = len(ctx.canary.hits)
        r_ssrf = ctx.get(f"/{encode_short_key(ssrf_id, 'AbXy')}")
        assert r_ssrf.status == 302
        time.sleep(0.3)
        assert len(ctx.canary.hits) == before_hits, (
            f"DISPATCH-TIME SSRF FAILURE! Canary received hits: {ctx.canary.hits}"
        )

    return {"golden_keys_ok": True, "unsafe_legacy_blocked": True, "dispatch_ssrf_blocked": ctx.canary is not None}


def test_inactive_and_deleted_rows_allow_recreation(ctx: TestCtx) -> dict[str, Any]:
    if not ctx.pg:
        return {"skipped": True, "reason": "no --db-url provided"}

    for label, col_sql in [
        ("inactive", "is_active = false"),
        ("deleted", "deleted_at = now()"),
    ]:
        url = unique_dest(label)
        h = dedupe_hash_v2({"defaultFallbackUrl": url})
        active_val = "false" if label == "inactive" else "true"
        del_val = "now()" if label == "deleted" else "NULL"
        old_id = int(
            ctx.pg.scalar(
                f"INSERT INTO urls (random_key, default_fallback_url, hashed_value, is_active, deleted_at) "
                f"VALUES ('AbXy', {sql_quote(url)}, {sql_quote(h)}, {active_val}, {del_val}) RETURNING id"
            )
        )
        ctx.created_ids.append(old_id)
        old_key = encode_short_key(old_id, "AbXy")
        assert ctx.get(f"/{old_key}").status == 404, f"{label} row should return 404"

        cr = ctx.create({"defaultFallbackUrl": url})
        assert cr.status == 201, f"recreating over {label} row expected 201, got {cr.status}: {cr.text()}"
        new_key = cr.json()["short_key"]
        ctx.track_key(new_key)
        assert new_key != old_key
    return {"inactive_ok": True, "deleted_ok": True}


def test_malformed_paths_and_405(ctx: TestCtx) -> dict[str, Any]:
    malformed = [
        "/favicon.ico",
        "/robots.txt",
        "/ab",
        "/A0Z",
        "/A01Z",
        "/Ab0Xy",
        "/Ab00001Xy",
        "/Ab000000000001Xy",
        "/AbAzL8n0Y58m8Xy",  # i64::MAX + 1 overflow!
        "/AbAAAAAAAAAAAAXy",
        "/%FF",
        "/%2e%2e",
        "/Ab1Xy/extra",
        "//Ab1Xy",
    ]
    for path in malformed:
        r = ctx.get(path)
        assert r.status == 404, f"{path} expected 404, got {r.status}: {r.text()}"
        ctx.assert_nosniff(r, f"GET {path}")
        assert r.json() == {"error": "URL not found"}, f"{path} body mismatch: {r.text()}"

    for method, path in [("GET", "/v1/urls"), ("DELETE", "/health"), ("PUT", "/")]:
        r = ctx.req(method, path)
        assert r.status == 405, f"{method} {path} expected 405, got {r.status}: {r.text()}"
        ctx.assert_nosniff(r)
        if ctx.expect_rattle_extras:
            assert r.header("allow") is not None, f"{method} {path} missing Allow header: {r.headers}"
        assert r.json() == {"error": "Method not allowed"}, f"{method} {path} body mismatch: {r.text()}"
    return {"malformed_paths": len(malformed)}


def test_l1_cache_and_takedown_expiry(ctx: TestCtx) -> dict[str, Any]:
    if not ctx.pg:
        return {"skipped": True, "reason": "no --db-url provided"}

    # Warm via POST, DELETE from PG -> immediate GET still hits L1!
    url = unique_dest("l1")
    cr = ctx.create({"defaultFallbackUrl": url})
    assert cr.status == 201
    sk = cr.json()["short_key"]
    parsed = parse_short_key(sk)
    assert parsed is not None
    row_id, _ = parsed
    ctx.pg.exec(f"DELETE FROM urls WHERE id = {row_id}")

    r_hit = ctx.get(f"/{sk}")
    assert r_hit.status == 302 and r_hit.header("location") == url, (
        f"L1 cache miss right after create+delete: {r_hit.status}"
    )

    # Wrong random_key for a warmed ID MUST return 404!
    wrong_rk = sk[:-1] + ("Z" if sk[-1] != "Z" else "Y")
    assert ctx.get(f"/{wrong_rk}").status == 404

    if ctx.skip_slow:
        return {"l1_warm_hit": True, "takedown_expiry_checked": False}

    # Soft takedown + wait past 60 s FOUND_TTL
    td_url = unique_dest("takedown")
    td = ctx.create({"defaultFallbackUrl": td_url})
    assert td.status == 201
    td_key = td.json()["short_key"]
    td_id = parse_short_key(td_key)[0]  # type: ignore[index]
    ctx.created_ids.append(td_id)
    assert ctx.get(f"/{td_key}").status == 302
    ctx.pg.exec(f"UPDATE urls SET deleted_at = now() WHERE id = {td_id}")
    assert ctx.get(f"/{td_key}").status == 302, "expected cached hit immediately after takedown"
    time.sleep(ctx.takedown_wait)
    r_gone = ctx.get(f"/{td_key}")
    assert r_gone.status == 404, f"expected 404 after {ctx.takedown_wait}s TTL expiry, got {r_gone.status}"
    return {"l1_warm_hit": True, "takedown_expiry_checked": True}


def test_concurrent_duplicate_creates_and_thundering_herd(ctx: TestCtx) -> dict[str, Any]:
    url = unique_dest("conc")
    payload = json.dumps({"defaultFallbackUrl": url}).encode("utf-8")

    def worker(i: int) -> tuple[int, str]:
        ip = f"198.51.200.{10 + i}"
        r = ctx.post_raw(payload, extra_headers=[("CF-Connecting-IP", ip)])
        return r.status, r.json()["short_key"]

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(worker, range(8)))

    created_count = sum(1 for s, _ in results if s == 201)
    ok_count = sum(1 for s, _ in results if s == 200)
    keys = {k for _, k in results}
    assert created_count == 1 and ok_count == 7, f"expected 1x201 + 7x200, got {results}"
    assert len(keys) == 1, f"expected 1 distinct key, got {keys}"
    ctx.track_key(next(iter(keys)))

    # Thundering herd on uncached row inserted directly into PG
    herd_ok = False
    if ctx.pg:
        h_url = unique_dest("herd")
        h_hash = dedupe_hash_v2({"defaultFallbackUrl": h_url})
        h_id = int(
            ctx.pg.scalar(
                f"INSERT INTO urls (random_key, default_fallback_url, hashed_value, is_active) "
                f"VALUES ('AbXy', {sql_quote(h_url)}, {sql_quote(h_hash)}, true) RETURNING id"
            )
        )
        ctx.created_ids.append(h_id)
        h_key = encode_short_key(h_id, "AbXy")

        def getter(_: int) -> tuple[int, str | None]:
            r = ctx.get(f"/{h_key}")
            return r.status, r.header("location")

        with concurrent.futures.ThreadPoolExecutor(max_workers=32) as ex:
            h_res = list(ex.map(getter, range(32)))
        assert all(s == 302 and loc == h_url for s, loc in h_res), (
            f"thundering herd had failures: {h_res[:5]}"
        )
        herd_ok = True

    return {"dedupe_1_of_8": True, "thundering_herd_32": herd_ok}


def test_raw_http_pipelining_chunked_and_fuzz(ctx: TestCtx) -> dict[str, Any]:
    # 1. HTTP/1.1 Pipelining (3 requests on a single TCP write)
    pipe_wire = (
        f"GET /health HTTP/1.1\r\nHost: {ctx.host}:{ctx.port}\r\n\r\n"
        f"GET /ready HTTP/1.1\r\nHost: {ctx.host}:{ctx.port}\r\n\r\n"
        f"GET /Ab00001Xy HTTP/1.1\r\nHost: {ctx.host}:{ctx.port}\r\nConnection: close\r\n\r\n"
    ).encode("ascii")
    pipe_raw = raw_wire_exchange(ctx.host, ctx.port, pipe_wire, timeout=5.0)
    pipe_resps = parse_pipelined_responses(pipe_raw, 3)
    assert [r.status for r in pipe_resps] == [200, 200, 404], (
        f"pipelining mismatch: {[r.status for r in pipe_resps]}"
    )

    # 2. Byte-at-a-time partial read
    partial_wire = f"GET /health HTTP/1.1\r\nHost: {ctx.host}:{ctx.port}\r\nConnection: close\r\n\r\n".encode("ascii")
    with socket.create_connection((ctx.host, ctx.port), timeout=5.0) as sock:
        for b in partial_wire:
            sock.sendall(bytes([b]))
            time.sleep(0.001)
        part_resp = parse_single_http_response(recv_until_eof(sock, timeout=5.0))
    assert part_resp.status == 200, f"partial byte read expected 200, got {part_resp.status}"

    # 3. Transfer-Encoding: chunked POST (201 on Axum/Hyper; 400 when --reject-chunked ratified)
    c_body = json.dumps({"defaultFallbackUrl": unique_dest("chunked")}).encode("utf-8")
    half = len(c_body) // 2
    chunked = (
        f"{half:x}\r\n".encode()
        + c_body[:half]
        + b"\r\n"
        + f"{len(c_body) - half:x}\r\n".encode()
        + c_body[half:]
        + b"\r\n0\r\n\r\n"
    )
    r_ch = ctx.post_raw(chunked, extra_headers=[("Transfer-Encoding", "chunked")])
    if ctx.reject_chunked:
        assert r_ch.status == 400, f"chunked POST expected 400 (--reject-chunked), got {r_ch.status}: {r_ch.text()}"
    else:
        assert r_ch.status == 201, f"chunked POST expected 201, got {r_ch.status}: {r_ch.text()}"
        ctx.track_key(r_ch.json()["short_key"])

        # 4. Oversized chunked POST (> 32 KiB -> 413)
        big_chunk = b"x" * (SCRIPT_MAX_BODY + 16)
        big_wire = f"{len(big_chunk):x}\r\n".encode() + big_chunk + b"\r\n0\r\n\r\n"
        r_big = ctx.post_raw(big_wire, extra_headers=[("Transfer-Encoding", "chunked")])
        assert r_big.status == 413, f"oversized chunked expected 413, got {r_big.status}: {r_big.text()}"

    # 4b. HTTP/1.0 closes by default; HTTP/1.1 Connection: close closes cleanly
    h10_raw = raw_wire_exchange(ctx.host, ctx.port, b"GET /health HTTP/1.0\r\nHost: localhost\r\n\r\n", timeout=3.0)
    h10_resp = parse_single_http_response(h10_raw)
    assert h10_resp.status == 200, f"HTTP/1.0 GET /health expected 200, got {h10_resp.status}"

    # 5a. RFC 9112 §3.2 Host & CRLF strictness on HTTP/1.1:
    # Hyper/Axum returns 200 on GET with missing Host, duplicate Host, or bare LF;
    # Rattle strictly enforces 400 on all three.
    if ctx.expect_rattle_extras:
        for label, wire in [
            ("missing Host", b"GET /health HTTP/1.1\r\nConnection: close\r\n\r\n"),
            ("duplicate Host", f"GET /health HTTP/1.1\r\nHost: {ctx.host}\r\nHost: evil.example\r\nConnection: close\r\n\r\n".encode("ascii")),
            ("bare LF", f"GET /health HTTP/1.1\nHost: {ctx.host}\nConnection: close\n\n".encode("ascii")),
        ]:
            mh_raw = raw_wire_exchange(ctx.host, ctx.port, wire, timeout=3.0)
            mh_resp = parse_single_http_response(mh_raw)
            assert mh_resp.status == 400, f"{label} expected 400 under --rattle-ratified, got {mh_resp.status}"

    # 5b. Request smuggling / malformed fuzz wires (must NEVER return 200/201!)
    smuggle_wires = [
        # CL + TE conflict
        (
            f"POST /v1/urls HTTP/1.1\r\nHost: {ctx.host}:{ctx.port}\r\n"
            f"Content-Type: application/json\r\nContent-Length: 4\r\n"
            f"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
            f"0\r\n\r\n"
        ).encode("ascii"),
        # Duplicate conflicting Content-Length
        (
            f"POST /v1/urls HTTP/1.1\r\nHost: {ctx.host}:{ctx.port}\r\n"
            f"Content-Type: application/json\r\nContent-Length: 2\r\n"
            f"Content-Length: 10\r\nConnection: close\r\n\r\n{{}}"
        ).encode("ascii"),
        # Duplicate identical Content-Length
        (
            f"POST /v1/urls HTTP/1.1\r\nHost: {ctx.host}:{ctx.port}\r\n"
            f"Content-Type: application/json\r\nContent-Length: 2\r\n"
            f"Content-Length: 2\r\nConnection: close\r\n\r\n{{}}"
        ).encode("ascii"),
        # Plus-signed Content-Length
        (
            f"POST /v1/urls HTTP/1.1\r\nHost: {ctx.host}:{ctx.port}\r\n"
            f"Content-Type: application/json\r\nContent-Length: +5\r\n"
            f"Connection: close\r\n\r\n{{   }}"
        ).encode("ascii"),
        # Negative Content-Length
        (
            f"POST /v1/urls HTTP/1.1\r\nHost: {ctx.host}:{ctx.port}\r\n"
            f"Content-Length: -5\r\nConnection: close\r\n\r\n"
        ).encode("ascii"),
        # Bare CR
        f"GET /health HTTP/1.1\rHost: {ctx.host}\r\r".encode("ascii"),
        # Malformed chunk hex
        (
            f"POST /v1/urls HTTP/1.1\r\nHost: {ctx.host}:{ctx.port}\r\n"
            f"Content-Type: application/json\r\nTransfer-Encoding: chunked\r\n"
            f"Connection: close\r\n\r\nZZZ\r\n{{}}\r\n0\r\n\r\n"
        ).encode("ascii"),
        # Garbage bytes
        b"\x00\x01\x02\xff\xfe\r\n\r\n",
        # CRLF / null byte in path
        f"GET /health\x00evil HTTP/1.1\r\nHost: {ctx.host}\r\nConnection: close\r\n\r\n".encode("latin-1"),
        # Oversized request line
        b"GET /" + b"a" * 16384 + b" HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n",
        # Oversized header (> 512 KiB rejected by both Hyper and Rattle)
        f"GET /health HTTP/1.1\r\nHost: {ctx.host}\r\nX-Big: ".encode() + b"B" * 524288 + b"\r\nConnection: close\r\n\r\n",
        # Invalid method
        f"BRE^W /health HTTP/1.1\r\nHost: {ctx.host}\r\nConnection: close\r\n\r\n".encode("ascii"),
    ]
    for idx, wire in enumerate(smuggle_wires):
        raw_out = raw_wire_exchange(ctx.host, ctx.port, wire, timeout=3.0)
        if raw_out:
            first_line = raw_out.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
            assert " 200 " not in first_line and " 201 " not in first_line, (
                f"fuzz/smuggle wire #{idx} unexpectedly accepted: {first_line!r}"
            )

    # 6. Slowloris isolation check (1 slow socket must NOT block /health)
    if not ctx.skip_slow:
        slow = socket.create_connection((ctx.host, ctx.port), timeout=5.0)
        try:
            slow.sendall(b"GET /health HTTP/1.1\r\nHost: localhost\r\n")
            t0 = time.monotonic()
            normal = ctx.get("/health")
            elapsed = time.monotonic() - t0
            assert normal.status == 200 and elapsed < 1.0, (
                f"Slowloris degraded /health: status={normal.status} elapsed={elapsed:.2f}s"
            )
        finally:
            slow.close()

    # Server must still be completely healthy after fuzzing.
    after = ctx.get("/health")
    assert after.status == 200, f"server unhealthy after fuzzing: {after.status}"
    return {"pipelining": True, "partial_read": True, "chunked_ok": True, "fuzz_wires": len(smuggle_wires)}


def run_rate_limit_suite(binary: str, pg: Postgres) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []

    # Instance B: burst=2, rate=1/s, CORS=https://app.example.com
    def test_write_scope() -> dict[str, Any]:
        with ServerProcess(
            binary, pg, burst=2, rate=1, cors_origins="https://app.example.com", run_migrations=False
        ) as srv:
            ctx = TestCtx("127.0.0.1", srv.port, pg, cors_enabled=True, strict_rate_limit=True)
            payload = {"defaultFallbackUrl": unique_dest("rl-scope")}
            ip_hdr = [("CF-Connecting-IP", "203.0.113.50")]
            allowed_hdrs = [("Sec-Fetch-Site", "cross-site"), ("Origin", "https://app.example.com")] + ip_hdr
            evil_hdrs = [("Sec-Fetch-Site", "cross-site"), ("Origin", "https://evil.test")] + ip_hdr

            # 5x rejected 403 and 405 MUST NOT consume write tokens!
            for _ in range(5):
                assert ctx.create(payload, extra_headers=evil_hdrs, rotate_ip=False).status == 403
                assert ctx.get("/v1/urls", headers=ip_hdr).status == 405

            r1 = ctx.create(payload, extra_headers=allowed_hdrs, rotate_ip=False)
            assert r1.status == 201, f"1st allowed expected 201, got {r1.status}"
            r2 = ctx.create(payload, extra_headers=allowed_hdrs, rotate_ip=False)
            assert r2.status == 200, f"2nd allowed expected 200, got {r2.status}"
            r3 = ctx.create(payload, extra_headers=allowed_hdrs, rotate_ip=False)
            assert r3.status == 429, f"3rd allowed expected 429, got {r3.status}"
            retry_after = r3.header("retry-after")
            assert retry_after is not None and int(retry_after) >= 1, f"bad Retry-After: {retry_after!r}"
            expose = (r3.header("access-control-expose-headers") or "").lower()
            assert "retry-after" in expose, f"missing retry-after expose header: {expose!r}"
            assert r3.json() == {"error": "Too many requests"}

            # Reads & probes remain unthrottled!
            assert ctx.get("/", headers=ip_hdr).status == 200
            assert ctx.get("/health", headers=ip_hdr).status == 200
            assert ctx.get("/ready", headers=ip_hdr).status == 200
            assert ctx.get("/Ab00001Xy", headers=ip_hdr).status == 404
            return {"burst_2_enforced": True, "retry_after": retry_after}

    # Instance C: burst=1, rate=1/s, no CORS -> CF-Connecting-IP, IPv6 /64, ::ffff:, duplicate/invalid
    def test_forwarded_ip_and_ipv6_slash64() -> dict[str, Any]:
        with ServerProcess(binary, pg, burst=1, rate=1, cors_origins=None, run_migrations=False) as srv:
            ctx = TestCtx("127.0.0.1", srv.port, pg, cors_enabled=False, strict_rate_limit=True)
            payload = {"defaultFallbackUrl": unique_dest("rl-ip")}

            # Distinct IPv4 CF-Connecting-IPs from trusted loopback peer get separate buckets.
            assert ctx.create(payload, extra_headers=[("CF-Connecting-IP", "203.0.113.10")], rotate_ip=False).status == 201
            assert ctx.create(payload, extra_headers=[("CF-Connecting-IP", "203.0.113.11")], rotate_ip=False).status == 200
            # Same IPv4 hits 429 immediately (burst=1).
            assert ctx.create(payload, extra_headers=[("CF-Connecting-IP", "203.0.113.10")], rotate_ip=False).status == 429

            # IPv6 /64 bucketing: two host IDs in same /64 share one bucket!
            assert ctx.create(payload, extra_headers=[("CF-Connecting-IP", "2001:db8:abcd:0012::1")], rotate_ip=False).status == 200
            assert ctx.create(payload, extra_headers=[("CF-Connecting-IP", "2001:db8:abcd:0012:ffff:ffff:ffff:ffff")], rotate_ip=False).status == 429

            # IPv4-mapped IPv6 canonicalizes to the same IPv4 bucket!
            assert ctx.create(payload, extra_headers=[("CF-Connecting-IP", "::ffff:203.0.113.11")], rotate_ip=False).status == 429

            # Duplicate or invalid CF-Connecting-IP falls back to peer IP (127.0.0.1).
            assert ctx.create(payload, extra_headers=[("CF-Connecting-IP", "not-an-ip")], rotate_ip=False).status == 200
            assert ctx.create(
                payload,
                extra_headers=[("CF-Connecting-IP", "203.0.113.90"), ("CF-Connecting-IP", "203.0.113.91")],
                rotate_ip=False,
            ).status == 429

            # Confirm CORS is off when CORS_ORIGINS unset
            r_nocors = ctx.get("/health", headers=[("Origin", "https://evil.example")])
            assert r_nocors.header("access-control-allow-origin") is None
            return {"ipv4_buckets": True, "ipv6_slash64": True, "v4_mapped_canon": True, "dup_fallback": True}

    for name, fn in [
        ("write_rate_limit_scopes_to_create_and_leaves_reads_unthrottled", test_write_scope),
        ("forwarded_ip_and_ipv6_slash64_bucketing", test_forwarded_ip_and_ipv6_slash64),
    ]:
        t0 = time.monotonic()
        try:
            d = fn()
            results.append({"name": name, "status": "PASS", "ms": round((time.monotonic() - t0) * 1000, 1), "details": d})
        except Exception as exc:
            results.append({"name": name, "status": "FAIL", "ms": round((time.monotonic() - t0) * 1000, 1), "error": f"{type(exc).__name__}: {exc}"})
    return results


CORE_TESTS: list[tuple[str, Callable[[TestCtx], dict[str, Any] | None]]] = [
    ("index_sets_csp_without_cookies", test_index_sets_csp_without_cookies),
    ("health_and_ready_report_database_status", test_health_and_ready_report_database_status),
    ("cross_origin_guard_and_edge_cases", test_cross_origin_guard_and_edge_cases),
    ("invalid_urls_json_and_limits", test_invalid_urls_json_and_limits),
    ("ssrf_rejection_matrix", test_ssrf_rejection_matrix),
    ("exact_dedupe_normalization_and_hash_parity", test_exact_dedupe_normalization_and_hash_parity),
    ("plain_redirect_and_head", test_plain_redirect_and_head),
    ("rich_redirect_html_escaping_and_csp", test_rich_redirect_html_escaping_and_csp),
    ("existing_legacy_keys_and_unsafe_rows", test_existing_legacy_keys_and_unsafe_rows),
    ("inactive_and_deleted_rows_allow_recreation", test_inactive_and_deleted_rows_allow_recreation),
    ("malformed_paths_and_405", test_malformed_paths_and_405),
    ("l1_cache_and_takedown_expiry", test_l1_cache_and_takedown_expiry),
    ("concurrent_duplicate_creates_and_thundering_herd", test_concurrent_duplicate_creates_and_thundering_herd),
    ("raw_http_pipelining_chunked_and_fuzz", test_raw_http_pipelining_chunked_and_fuzz),
]


def run_suite_against_url(
    base_url: str,
    pg: Postgres | None,
    cors_enabled: bool,
    reject_chunked: bool,
    expect_rattle_extras: bool,
    skip_slow: bool,
    takedown_wait: float,
) -> list[dict[str, Any]]:
    if pg is not None:
        seed_golden_legacy_rows(pg)
    parsed = urllib.parse.urlparse(base_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    with CanaryServer() as canary:
        ctx = TestCtx(
            host=host,
            port=port,
            pg=pg,
            cors_enabled=cors_enabled,
            reject_chunked=reject_chunked,
            expect_rattle_extras=expect_rattle_extras,
            skip_slow=skip_slow,
            takedown_wait=takedown_wait,
            canary=canary,
        )
        return [run_test(name, fn, ctx) for name, fn in CORE_TESTS]


def run_suite_against_binary(
    binary: str,
    pg: Postgres,
    reject_chunked: bool,
    expect_rattle_extras: bool,
    skip_slow: bool,
    takedown_wait: float,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    if expect_rattle_extras:
        t0 = time.monotonic()
        try:
            proc = subprocess.run([binary, "--verify-summary"], capture_output=True, text=True, timeout=5)
            assert proc.returncode == 0, f"--verify-summary exited {proc.returncode}: {proc.stderr}"
            summary_json = json.loads(proc.stdout)
            assert "verdict" in summary_json and "theorems" in summary_json, f"bad --verify-summary: {summary_json}"
            results.append({
                "name": "verify_summary_cli",
                "status": "PASS",
                "ms": round((time.monotonic() - t0) * 1000, 1),
                "details": {"exit_code": 0},
            })
        except Exception as exc:
            results.append({
                "name": "verify_summary_cli",
                "status": "FAIL",
                "ms": round((time.monotonic() - t0) * 1000, 1),
                "error": f"{type(exc).__name__}: {exc}",
            })
    with ServerProcess(
        binary,
        pg,
        burst=200,
        rate=100,
        cors_origins="https://trusted.example,https://app.example.com",
        run_migrations=True,
    ) as srv:
        results.extend(
            run_suite_against_url(
                srv.base_url, pg, True, reject_chunked, expect_rattle_extras, skip_slow, takedown_wait
            )
        )
        # Graceful shutdown SIGTERM check
        t0 = time.monotonic()
        try:
            rc = srv.stop_graceful(timeout=10.0)
            assert rc == 0, f"expected clean exit code 0 on SIGTERM, got {rc}; logs:\n{srv.read_logs()}"
            results.append({
                "name": "graceful_shutdown_sigterm",
                "status": "PASS",
                "ms": round((time.monotonic() - t0) * 1000, 1),
                "details": {"exit_code": rc},
            })
        except Exception as exc:
            results.append({
                "name": "graceful_shutdown_sigterm",
                "status": "FAIL",
                "ms": round((time.monotonic() - t0) * 1000, 1),
                "error": f"{type(exc).__name__}: {exc}",
            })
    results.extend(run_rate_limit_suite(binary, pg))
    return results


def self_test() -> int:
    # Golden short keys (including Legacy 3843 bijection boundary!)
    for row_id, rk, expected in [
        (62, "AbXy", "Ab10Xy"),
        (12345, "AbXy", "Ab3D7Xy"),
        ((1 << 63) - 1, "AbXy", "AbAzL8n0Y58m7Xy"),
        (1, "AZ", "A1Z"),
        (61, "AZ", "AzZ"),
        (132, "AZ", "A28Z"),
        (3843, "AZ", "AzzZ"),
    ]:
        assert encode_short_key(row_id, rk) == expected
        assert parse_short_key(expected) == (row_id, rk)
    assert encode_short_key(3844, "AZ") is None

    for bad in ["ab", "A0Z", "A01Z", "Ab0Xy", "Ab0001Xy", "AbAzL8n0Y58m8Xy", "Ab1-Xy"]:
        assert parse_short_key(bad) is None, f"should reject {bad}"

    # Fixed v2 SHA-256 vector & RFC crypto vectors
    import hmac as _hmac

    assert dedupe_hash_v2({"defaultFallbackUrl": "https://example.com/"}) == GOLDEN_V2_EMPTY_OPTIONAL_HASH
    assert hashlib.sha256(b"").hexdigest() == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert hashlib.sha256(b"abc").hexdigest() == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert base64.b64encode(hashlib.sha256(b"some()\n").digest()).decode("ascii") == "NRB0VfV8RP9GDaH76oPSG4lZSmJ0aKoFuKrSeEj6dsA="
    assert _hmac.new(b"Jefe", b"what do ya want for nothing?", hashlib.sha256).hexdigest() == (
        "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"
    )
    for iters, exp_dk in [
        (1, "120fb6cffcf8b32c43e7225256c4f837a86548c92ccc35480805987cb70be17b"),
        (2, "ae4d0c95af6b46d32d0adff928f06dd02a303f8ef3c251dfd6e2d85a95474c43"),
        (4096, "c5e478d59288c841aa530db6845c4c8d962893a001ce4e11a4963873aa98134a"),
    ]:
        assert hashlib.pbkdf2_hmac("sha256", b"password", b"salt", iters, dklen=32).hex() == exp_dk
    for msg, exp_md5 in [
        (b"", "d41d8cd98f00b204e9800998ecf8427e"),
        (b"a", "0cc175b9c0f1b6a831c399e269772661"),
        (b"abc", "900150983cd24fb0d6963f7d28e17f72"),
        (b"message digest", "f96b697d7cb7938d525a2f31aaf161d0"),
    ]:
        assert hashlib.md5(msg).hexdigest() == exp_md5

    # Boundary ambiguity
    h1 = dedupe_hash_v2({"defaultFallbackUrl": "https://example.com/", "iosDeepLink": "app:a:https://b"})
    h2 = dedupe_hash_v2({"defaultFallbackUrl": "https://example.com/", "iosDeepLink": "app:a", "iosFallbackUrl": "https://b"})
    assert h1 != h2

    # CSP newline normalization
    sample_html = '<script src="x"></script><script>a()</script><script>some()\r\n</script>'
    exp_csp = base64.b64encode(hashlib.sha256(b"some()\n").digest()).decode("ascii")
    assert expected_csp_sha256(sample_html) == exp_csp
    check_csp_header(
        {"content-security-policy": f"default-src 'none'; script-src 'sha256-{exp_csp}'; frame-ancestors 'none'"},
        sample_html,
    )

    # DB URL guard
    try:
        Postgres("postgres://u:p@127.0.0.1:5432/prod_db")
        raise AssertionError("DB guard failed to block prod_db")
    except ValueError:
        pass

    # Pipelined response parser
    stream = (
        b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"
        b"HTTP/1.1 404 Not Found\r\nContent-Length: 5\r\n\r\nerror"
    )
    pr = parse_pipelined_responses(stream, 2)
    assert [x.status for x in pr] == [200, 404] and pr[0].body == b"ok" and pr[1].body == b"error"

    # Chunked decoder
    assert decode_chunked(b"5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n") == b"hello world"

    print(json.dumps({"self_test": "PASS", "oracle_checks": 8}, indent=2))
    return 0


def summarize(label: str, results: list[dict[str, Any]]) -> tuple[int, int, int]:
    passed = sum(1 for r in results if r["status"] == "PASS")
    failed = sum(1 for r in results if r["status"] == "FAIL")
    skipped = sum(1 for r in results if r["status"] == "SKIP")
    print(f"\n=== {label}: {passed} PASS / {failed} FAIL / {skipped} SKIP ===")
    for r in results:
        extra = f" — {r.get('error', '')}" if r["status"] == "FAIL" else ""
        if r["status"] == "SKIP":
            extra = f" — {r.get('details', {}).get('reason', '')}"
        print(f"  [{r['status']}] {r['name']} ({r['ms']}ms){extra}")
    return passed, failed, skipped


def main() -> int:
    parser = argparse.ArgumentParser(description="url-shortener black-box E2E parity suite")
    parser.add_argument("--self-test", action="store_true", help="Run internal oracle self-tests only")
    parser.add_argument("--base-url", help="Target already-running server URL")
    parser.add_argument("--binary", help="Path to server binary to spawn and test")
    parser.add_argument("--mode", default="target", help="Label for single-target report")
    parser.add_argument("--compare-rust", help="Path to reference Rust binary for side-by-side parity")
    parser.add_argument("--compare-rattle", help="Path to Rattle binary for side-by-side parity")
    parser.add_argument("--db-url", help="PostgreSQL 15 URL (only url_shortener or url_shortener_test)")
    parser.add_argument("--psql-bin", default="psql")
    parser.add_argument("--no-cors", action="store_true", help="Set when --base-url runs without CORS_ORIGINS")
    parser.add_argument("--reject-chunked", action="store_true", help="Expect 400 on lone Transfer-Encoding: chunked")
    parser.add_argument("--rattle-ratified", action="store_true", help="Enforce ratified INTERFACE_CONTRACT.md Rattle features (chunked=400, engine='rattle', /.well-known/rattle-proofs.json, Date header, --verify-summary)")
    parser.add_argument("--rattle-reject-chunked", action="store_true", help="In --compare-* mode, expect 400 for chunked on Rattle only")
    parser.add_argument("--skip-slow", action="store_true", help="Skip 60s takedown expiry and slowloris check")
    parser.add_argument("--takedown-wait", type=float, default=62.0)
    parser.add_argument("--json-out", help="Optional path to write full JSON report")
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    pg = Postgres(args.db_url, psql_bin=args.psql_bin) if args.db_url else None
    report: dict[str, Any] = {"runs": {}}
    total_passed = 0
    total_failed = 0
    total_skipped = 0
    diff_count = 0

    if args.compare_rust and args.compare_rattle:
        assert pg is not None, "--compare-* requires --db-url"
        rust_res = run_suite_against_binary(args.compare_rust, pg, False, False, args.skip_slow, args.takedown_wait)
        rattle_res = run_suite_against_binary(
            args.compare_rattle,
            pg,
            args.reject_chunked or args.rattle_reject_chunked or args.rattle_ratified,
            args.rattle_ratified,
            args.skip_slow,
            args.takedown_wait,
        )
        report["runs"]["rust"] = rust_res
        report["runs"]["rattle"] = rattle_res
        p1, f1, s1 = summarize("rust", rust_res)
        p2, f2, s2 = summarize("rattle", rattle_res)
        total_passed, total_failed, total_skipped = p1 + p2, f1 + f2, s1 + s2
        diffs = []
        r_map = {r["name"]: r["status"] for r in rust_res}
        rt_map = {r["name"]: r["status"] for r in rattle_res}
        for name in sorted(set(r_map) | set(rt_map)):
            if name == "verify_summary_cli":
                continue
            if r_map.get(name) != rt_map.get(name):
                diffs.append({"test": name, "rust": r_map.get(name), "rattle": rt_map.get(name)})
        diff_count = len(diffs)
        report["parity_diffs"] = diffs
        total_failed += diff_count
        print(f"\nParity diffs: {diff_count} {diffs if diffs else '(100% parity!)'}")
    elif args.binary:
        assert pg is not None, "--binary requires --db-url"
        res = run_suite_against_binary(
            args.binary,
            pg,
            args.reject_chunked or args.rattle_ratified,
            args.rattle_ratified,
            args.skip_slow,
            args.takedown_wait,
        )
        report["runs"][args.mode] = res
        total_passed, total_failed, total_skipped = summarize(args.mode, res)
    elif args.base_url:
        res = run_suite_against_url(
            args.base_url,
            pg,
            not args.no_cors,
            args.reject_chunked or args.rattle_ratified,
            args.rattle_ratified,
            args.skip_slow,
            args.takedown_wait,
        )
        report["runs"][args.mode] = res
        total_passed, total_failed, total_skipped = summarize(args.mode, res)
    else:
        parser.error("Provide --self-test, --base-url, --binary, or --compare-rust + --compare-rattle")

    report["summary"] = {
        "passed": total_passed,
        "failed": total_failed,
        "skipped": total_skipped,
        "rust_vs_rattle_diffs": diff_count,
    }

    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
    return 1 if total_failed > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
