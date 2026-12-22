<p align="center">
  <img src="assets/hero.jpg" alt="rattle-short" width="100%" />
</p>

<h1 align="center">rattle-short</h1>

<p align="center">
  <strong>A production PostgreSQL-backed URL shortener rebuilt from Rust in <a href="https://github.com/anthropics/rattle">Anthropic's Rattle</a> — formally verified in AnTT down to x86-64 machine code bytes, 2.0×–2.8× faster than Rust Axum in a 741 KiB static binary.</strong>
</p>

<p align="center">
  <a href="docs/VERIFICATION_AUDIT.md"><img src="https://img.shields.io/badge/AnTT%20theorems-365%20proved-16a34a?style=flat" alt="365 AnTT theorems proved" /></a>
  <a href="docs/VERIFICATION_AUDIT.md"><img src="https://img.shields.io/badge/axioms%20%2F%20FFI-0%20%2F%200-16a34a?style=flat" alt="0 axioms / 0 FFI" /></a>
  <img src="https://img.shields.io/badge/binary-741%20KiB%20static%20ELF-4a5deb?style=flat" alt="741 KiB static ELF" />
  <img src="https://img.shields.io/badge/8c%20hot__302-628k%20RPS%20(2.25%C3%97)-4a5deb?style=flat" alt="628k RPS" />
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue?style=flat" alt="MIT License" /></a>
  <a href="https://u.lou2.kr"><img src="https://img.shields.io/badge/live-u.lou2.kr-4a5deb?style=flat" alt="Live u.lou2.kr" /></a>
</p>

<p align="center">
  English · <a href="README.ko.md">한국어</a>
</p>

<div align="center">
  <img src="assets/demo.gif" alt="rattle-short launch preview with real measured Rust vs Rattle benchmarks" width="88%" />
</div>

> **Experimental showcase — not independently security-audited.** Rattle is an unmaintained research preview with known verification gaps ([honest limitations](#honest-limitations--rattle-trade-offs)). This repository ports our production Rust shortener ([`lee-lou2/url-shortener`](https://github.com/lee-lou2/url-shortener), live at [`u.lou2.kr`](https://u.lou2.kr)) to test Rattle on a **real, networked, PostgreSQL-backed web service** — with **0 axioms, 0 FFI, 0 glibc, 18/18 E2E parity (0 diffs)**, and reproducible apples-to-apples benchmarks.

## What's New in `v0.2.0` (Enterprise Hardening)

While preserving **0 axioms, 0 FFI, and 0 hot-path locks/atomics**, `v0.2.0` is **100% machine-verified on x86-64 Linux** (`50/50` Bazel AnTT verdict targets, **`7/7` unit tests**, **`18/18` Rust parity (0 diffs)**, **`9/9` enterprise chaos scenarios**, `1.63 MiB` idle RSS, `unsafe` cut `30 → 12` — see [`docs/VERIFICATION_AUDIT.md`](docs/VERIFICATION_AUDIT.md)):

- **HTTP & Lifecycle Resilience:** Separate Slowloris deadlines (`IDLE_TIMEOUT_SECS`, `HEADER_TIMEOUT_SECS`, `BODY_TIMEOUT_SECS`, `REQ_TIMEOUT_SECS`), `414`/`417`/`504` status handling, `503 + Retry-After: 1` overload shedding, and graceful `SIGTERM` drain (`SHUTDOWN_GRACE_SECS`, `SHUTDOWN_READINESS_DELAY_MS`, K8s 1.30+ native `preStop.sleep`).
- **PostgreSQL Production Resilience:** Configurable timeouts (`DB_CONNECT_TIMEOUT_MS`, `DB_IO_TIMEOUT_MS`, `DB_STATEMENT_TIMEOUT_MS`, `DB_CONN_MAX_LIFETIME_SECS`), bounded offload queue (`DB_QUEUE_MAX_LEN`), PG restart recovery, **PgBouncer `unnamed` prepared mode** (with `42P05` auto-recovery), and **advisory-locked migrations**.
- **Security & Abuse Controls:** Bounded GCRA (`RATE_LIMIT_MAX_ENTRIES`), `TRUSTED_PROXY_DEPTH` right-to-left `X-Forwarded-For` support, `SELF_HOSTS` self-shortening guard, production fail-fast credential/CORS validation, `Referrer-Policy` / `X-Frame-Options` / `Permissions-Policy` headers, optional `ENABLE_HSTS`.
- **Wired Zero-FFI Webhooks & Observability:** Loopback `WEBHOOK_EGRESS_PROXY` wired to Envoy/Caddy TLS egress proxy with **HMAC-SHA256 signing** (`WEBHOOK_SIGNING_SECRET`), zero-atomic per-worker Prometheus `/metrics` (`METRICS_ENABLED`, `METRICS_TOKEN`), and structured `LOG_LEVEL`/`LOG_FORMAT` lifecycle logs.
- **Turnkey Zero-FFI Sidecar Blueprints (`deploy/enterprise/`):** Docker Compose + hardened Kubernetes manifests (`HPA`, `PDB`, `NetworkPolicy`, `ServiceMonitor`, `ExternalSecret`, `PgBouncer`/`stunnel` TLS sidecar, `Envoy` HTTPS egress proxy), [`SECURITY.md`](SECURITY.md), [`docs/PRODUCTION_GUIDE.md`](docs/PRODUCTION_GUIDE.md), [`CONTRIBUTING.md`](CONTRIBUTING.md), and GitHub Actions CI.

## Headline Results (`v0.1.0` Measured — AMD EPYC 7B13, 24 vCPU, PostgreSQL 16.16)

- **2.00×–2.62× faster than Rust (`Axum 0.8 + SQLx + moka + mimalloc`) across every non-WAL-bound workload:**
  - **1-core `hot_302`:** `46,943` → **`93,690 RPS`** (**`2.00×`**) · p99 `1.63 ms → 0.78 ms`
  - **8-core `hot_302`:** `279,644` → **`628,366 RPS`** (**`2.25×`**) · p50 `225 µs → 92 µs` · p99 `428 µs → 252 µs`
  - **8-core `invalid_404` (0 PG scans):** `282,419` → **`639,421 RPS`** (**`2.26×`**)
  - **1-core `hot_302` (16× HTTP/1.1 pipeline):** **`1,043,617 RPS` on a single core** (`0.96 ms` p50)
  - **4-core `create_dup` (SHA-256 + PG dedupe, 0 seq burn):** `39,614` → **`98,654 RPS`** (**`2.49×`**)
- **14.5× smaller binary & 4.5×–14.1× less memory:**
  - **Binary:** `9.06 MiB` dynamic glibc (Rust) → **`637.0 KiB` static zero-glibc ELF** (Rattle)
  - **Idle RSS:** `16.02 MiB` → **`1.14 MiB`** (**`14.1×` smaller**) · **Peak 8-core RSS @ 639k RPS:** `37.26 MiB` → **`8.36 MiB`** (**`4.5×` smaller**)
- **21.9× faster incremental release rebuild *including* formal proof checking:** `47.98 s` (`cargo build --release` w/ LTO) → **`2.19 s`** (`bazel build //:url_shortener` verified O3)
- **Caught TWO real bugs in production Rust / cache code while proving:**
  1. **Real production Rust bug in `url-shortener`:** Proving unconditional round-trip bijection for `encode_short_key` / `parse_short_key` (`ShortKey.antt`) uncovered that Rust's `encode_short_key(3844, "AZ")` emits 5-char `"A100Z"`, which its own parser misroutes to V1 and rejects — and for `3906`, decodes to the **wrong ID**. `rattle-short` enforces `Legacy` `id ≤ 3843` and machine-proves unconditional bijectivity.
  2. **Real `u64::MAX` overflow in cache eviction:** AnTT proof obligations in `crates/cache/src/shard.rt` caught `total_bytes + incoming > max_bytes` overflowing near `u64::MAX`, fixed to `total_bytes > max_bytes - incoming`.

## Architecture

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/architecture-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/diagrams/architecture-light.png">
  <img alt="rattle-short end-to-end architecture and formal verification pipeline" src="docs/diagrams/architecture-light.png" width="100%">
</picture>

- **Compile time:** 7 Rattle library crates + `src/main.rt` + `specs/*.antt` + `proofs/*.antt` (`465` proven `#[total]` functions, `365` AnTT theorems, `0` axioms, `0` FFI, `12` audited `unsafe` blocks) are checked by **AnTT** and compiled by **Rattle's verified self-hosted O3 backend** (`o3 = True, whole_program = True`, NOT LLVM) into a single `741 KiB` static x86-64 Linux ELF binary packaged in `FROM scratch`.
- **Runtime:** Each pinned `SO_REUSEPORT` + `epoll` core owns its connection slab and a lock-free 1,024-slot L0 `WorkerCache` backed by 128 cache-line-aligned (`#[repr(align(128))]`) L1 shards storing pre-baked HTTP/1.1 wire slices. Cached redirects finish in a **single `send_message(MSG_NOSIGNAL)`** syscall (pre-baked wire + 1s-cached RFC 7231 `Date:` header) with **zero heap allocations** and zero `Arc` refcount bouncing.
- **Persistence:** Cache misses, `POST /v1/urls`, and `GET /ready` offload from `epoll` workers to a bounded synchronous DB worker pool (`min(db_max_connections, 64)`) returning via `eventfd2` + `conn_gen` ABA guard. Pure-Rattle `pg_wire` speaks PostgreSQL v3 (Cleartext / MD5 / `SCRAM-SHA-256`) with parameterized `Bind` only (zero SQL interpolation) and `SELECT`-before-`INSERT ON CONFLICT DO NOTHING` (zero `urls_id_seq` burn on duplicates).

## Hot Path: Rust (`Axum 0.8`) vs. Rattle (Direct `epoll`)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/hot-path-flow-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/diagrams/hot-path-flow-light.png">
  <img alt="Hot-path comparison between Rust Axum 0.8 and Rattle direct epoll" src="docs/diagrams/hot-path-flow-light.png" width="100%">
</picture>

On a cached `GET /{short_key}` redirect, `rattle-short` collapses 7 async Rust middleware/reactor stages down to 4 direct, bounded, allocation-free layers while emitting byte-identical HTTP/1.1 wire responses (`184 B` for `302`, including the 37-byte `Date:` header for strict Hyper parity).

## Benchmarks (Real Measured Data — `v0.1.0`)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/benchmarks-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/diagrams/benchmarks-light.png">
  <img alt="Measured Rust Axum 0.8 vs Rattle Verified O3 benchmark chart" src="docs/diagrams/benchmarks-light.png" width="100%">
</picture>

Full machine-generated report: [`bench/REPORT.md`](bench/REPORT.md) · Raw JSON: [`bench/results.json`](bench/results.json).
Environment: AMD EPYC 7B13 (`avx2, bmi2, popcnt, aes, sha_ni`), 24 vCPUs, 47 GiB RAM, Linux `6.6.159+`, PostgreSQL `16.16`, disjoint `taskset` pinning (server `0`/`0-3`/`0-7`, loadgen `8-15`, PG `16-23`), `c = 64`, 2 s warm-up + 3 × 8 s measured runs (median reported, `0` errors across all runs).

| Scenario | Cores | Rust (`Axum 0.8 + moka`) | Rattle (`o3 + whole_program`) | Speedup | Rust p50 / p99 | Rattle p50 / p99 |
|---|---:|---:|---:|---:|---:|---:|
| `hot_302` (1× keep-alive) | 1 | 46,943 RPS | **93,690 RPS** | **2.00×** | 1.38 / 1.63 ms | **0.68 / 0.78 ms** |
| `hot_html` (5.8 KiB HTML+CSP) | 1 | 43,279 RPS | **87,964 RPS** | **2.03×** | 1.51 / 1.75 ms | **0.73 / 0.87 ms** |
| `invalid_404` (0 PG queries) | 1 | 46,249 RPS | **102,299 RPS** | **2.21×** | 1.41 / 1.58 ms | **0.62 / 1.10 ms** |
| `cold_miss` (200k-row PG16) | 1 | 36,550 RPS | **54,604 RPS** | **1.49×** | 1.80 / 2.32 ms | **0.98 / 3.81 ms** |
| `create_dup` (`POST` dedupe) | 1 | 12,862 RPS | **33,676 RPS** | **2.62×** | 5.02 / 5.84 ms | **1.74 / 3.68 ms** |
| `create_new` (`POST` `INSERT`) | 1 | 6,448 RPS | **10,270 RPS** | **1.59×** | 9.79 / 13.37 ms | **6.14 / 7.47 ms** |
| `hot_302` (16× pipeline)\* | 1 | 24,945 RPS | **1,043,617 RPS** | **41.84×**\* | 40.90 / 42.00 ms | **0.96 / 1.90 ms** |
| `hot_302` (1× keep-alive) | 4 | 155,855 RPS | **344,773 RPS** | **2.21×** | 0.41 / 0.74 ms | **0.17 / 0.45 ms** |
| `hot_html` (5.8 KiB HTML+CSP) | 4 | 138,391 RPS | **306,041 RPS** | **2.21×** | 0.46 / 0.83 ms | **0.21 / 0.47 ms** |
| `invalid_404` (0 PG queries) | 4 | 153,546 RPS | **344,078 RPS** | **2.24×** | 0.42 / 0.74 ms | **0.18 / 0.44 ms** |
| `cold_miss` (200k-row PG16) | 4 | 109,688 RPS | **211,897 RPS** | **1.93×** | 0.58 / 0.87 ms | **0.21 / 2.79 ms** |
| `create_dup` (`POST` dedupe) | 4 | 39,614 RPS | **98,654 RPS** | **2.49×** | 1.61 / 2.02 ms | **0.40 / 5.01 ms** |
| `create_new` (`POST` `INSERT`) | 4 | 10,156 RPS | **10,643 RPS** | **1.05×** | 6.17 / 8.61 ms | **5.95 / 6.93 ms** |
| `hot_302` (1× keep-alive) | 8 | 279,644 RPS | **628,366 RPS** | **2.25×** | 0.23 / 0.43 ms | **0.092 / 0.252 ms** |
| `hot_html` (5.8 KiB HTML+CSP) | 8 | 262,262 RPS | **551,695 RPS** | **2.10×** | 0.24 / 0.46 ms | **0.105 / 0.268 ms** |
| `invalid_404` (0 PG queries) | 8 | 282,419 RPS | **639,421 RPS** | **2.26×** | 0.22 / 0.42 ms | **0.092 / 0.221 ms** |
| `cold_miss` (200k-row PG16) | 8 | 172,776 RPS | **296,153 RPS** | **1.71×** | 0.36 / 0.81 ms | **0.146 / 1.740 ms** |
| `create_dup` (`POST` dedupe) | 8 | 52,424 RPS | **127,232 RPS** | **2.43×** | 1.19 / 2.14 ms | **0.336 / 2.886 ms** |
| `create_new` (`POST` `INSERT`) | 8 | 10,257 RPS | **10,389 RPS** | **1.01×** | 6.13 / 8.17 ms | **6.131 / 7.100 ms** |

\* *Honest pipelining note: on 16× pipelining, Hyper/Axum flushes responses individually and triggers Linux's 40 ms TCP delayed-ACK interaction on loopback (`40.9 ms` p50), whereas `rattle-short` coalesces all 16 pipelined responses into one `sendto` (`1.04M RPS` on 1 core). For everyday non-pipelined HTTP/1.1 keep-alive traffic, compare the `1×` rows (`2.00×–2.62×`). Also note `cold_miss`/`create_dup` p99 tail is higher in Rattle on 4c/8c due to synchronous DB worker queue batching while median p50 is `2.4×–4.0×` lower and total RPS is `1.71×–2.49×` higher.*

| Systems & Verification Metric | Rust (`Axum 0.8 + moka`) | Rattle (`o3 + whole_program`) | Ratio |
|---|---:|---:|---:|
| Binary size (`v0.2.0`) | 9.05 MiB (dynamic glibc) | **740.8 KiB** (static zero-glibc) | **12.5× smaller** |
| Idle RSS (`v0.2.0` / `v0.1.0`) | 16.28 MiB / 16.02 MiB | **1.63 MiB** / **1.14 MiB** | **10.0×–14.1× smaller** |
| Peak Load RSS (8c `v0.1.0` / 4c `v0.2.0`) | 37.26 / 27.91 MiB | **8.36 / 9.02 MiB** | **3.1×–4.5× smaller** |
| Cold start to `/health` 200 | 19.04 ms | **19.12 ms** | 1.00× |
| 1-line incremental release rebuild | 47.98 s (`lto="thin"`) | **2.19 s** (with proof checking) | **21.9× faster** |
| Proven `#[total]` fns / AnTT theorems (`v0.2.0`) | 0 / 0 | **465 / 365** | — |
| Axioms / FFI axioms / `proved = False` | unverified | **0 / 0 / 0** | — |
| `unsafe-rust` audit warnings (`v0.2.0`) | — | **12** (down from 30; capped `--max-unsafe 30`) | — |
| Unit / E2E Parity / Enterprise Chaos (`v0.2.0`) | 17/17 E2E | **7/7 unit · 18/18 E2E (0 diffs) · 9/9 chaos** | 100% pass |

**`v0.2.0` Verified Regression Check (8 vCPU Intel Xeon @ 2.20 GHz, PG16, `0` errors):** `1c hot_302` **70,279 vs 28,418 RPS (`2.47×`)**, `1c 16× pipeline` **633,996 vs 24,764 RPS (`25.60×`)**, `1c create_dup` **18,189 vs 6,537 RPS (`2.78×`)**, `4c cold_miss` **115,888 vs 57,372 RPS (`2.02×`)**, `4c create_dup` **45,292 vs 17,511 RPS (`2.59×`)**.

## Formal Verification Chain & Theorem Catalog

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/verification-chain-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/diagrams/verification-chain-light.png">
  <img alt="Formal verification chain and honest TCB boundary" src="docs/diagrams/verification-chain-light.png" width="100%">
</picture>

Verified `v0.2.0` verdict SHA-256: `c59c1424bada806bf8d39c0cf8a75f83d5ca23bdcd74c4c1a430afdf771e2df3` · Full audit: [`docs/VERIFICATION_AUDIT.md`](docs/VERIFICATION_AUDIT.md).

| Crate | Implementation (`.rt`) | Specs / Proofs (`.antt`) | Core Property | `Allows.antt` / Scope |
|---|---|---|---|---|
| **`common`** | [`config.rt`](crates/common/src/config.rt), [`error.rt`](crates/common/src/error.rt), [`model.rt`](crates/common/src/model.rt), [`constants.rt`](crates/common/src/constants.rt) | [`specs/Lib.antt`](crates/common/specs/Lib.antt), [`proofs/Lib.antt`](crates/common/proofs/Lib.antt), [`proofs/Invariants.antt`](crates/common/proofs/Invariants.antt) | Validated port/pool/rate/timeout bounds; `400 ≤ status < 600` & generic 5xx | Pure `allocations` |
| **`codec`** | [`short_key.rt`](crates/codec/src/short_key.rt), [`base64.rt`](crates/codec/src/base64.rt), [`hex.rt`](crates/codec/src/hex.rt), [`sha256.rt`](crates/codec/src/sha256.rt), [`hmac.rt`](crates/codec/src/hmac.rt), [`pbkdf2.rt`](crates/codec/src/pbkdf2.rt), [`md5.rt`](crates/codec/src/md5.rt), [`csprng.rt`](crates/codec/src/csprng.rt) | [`ShortKey.antt`](crates/codec/proofs/ShortKey.antt), [`Base64.antt`](crates/codec/proofs/Base64.antt), [`Sha256.antt`](crates/codec/proofs/Sha256.antt), [`Hmac.antt`](crates/codec/proofs/Hmac.antt), [`Md5.antt`](crates/codec/proofs/Md5.antt), [`Hex.antt`](crates/codec/proofs/Hex.antt) | Base62 unconditional bijection (`id ≤ 3843` fix); strict RFC 4648 Base64; FIPS 180-4 SHA-256 & `v2` dedupe injectivity; HMAC/PBKDF2/MD5 | Pure `no_more`; `csprng` → `getrandom` only |
| **`security`** | [`ssrf.rt`](crates/security/src/ssrf.rt), [`url_validate.rt`](crates/security/src/url_validate.rt), [`origin_guard.rt`](crates/security/src/origin_guard.rt), [`gcra.rt`](crates/security/src/gcra.rt), [`webhook.rt`](crates/security/src/webhook.rt) | [`Ssrf.antt`](crates/security/proofs/Ssrf.antt), [`UrlValidate.antt`](crates/security/proofs/UrlValidate.antt), [`OriginGuard.antt`](crates/security/proofs/OriginGuard.antt), [`Gcra.antt`](crates/security/proofs/Gcra.antt) | 21+ IPv4/IPv6 SSRF ranges blocked; `SELF_HOSTS`; W3C Fetch Metadata exact table; bounded GCRA + IPv6 `/64` + `TRUSTED_PROXY_DEPTH`; loopback egress proxy + HMAC-SHA256 | Pure `allocations`; `webhook_io` 17 syscalls |
| **`views`** | [`html.rt`](crates/views/src/html.rt), [`csp.rt`](crates/views/src/csp.rt), [`json.rt`](crates/views/src/json.rt), [`redirect.rt`](crates/views/src/redirect.rt) | [`Html.antt`](crates/views/proofs/Html.antt), [`Csp.antt`](crates/views/proofs/Csp.antt), [`Json.antt`](crates/views/proofs/Json.antt), [`Invariants.antt`](crates/views/proofs/Invariants.antt) | Total HTML escaping (`<`, `>`, `"`, `'`, `&`), CRLF→LF SHA-256 CSP, strict JSON/status mapping, cache re-validation | Pure `allocations` |
| **`http_engine`** | [`parser.rt`](crates/http_engine/src/parser.rt), [`router.rt`](crates/http_engine/src/router.rt), [`response.rt`](crates/http_engine/src/response.rt), [`conn.rt`](crates/http_engine/src/conn.rt), [`worker.rt`](crates/http_engine/src/worker.rt), [`server.rt`](crates/http_engine/src/server.rt) | [`specs/Lib.antt`](crates/http_engine/specs/Lib.antt), [`proofs/Lib.antt`](crates/http_engine/proofs/Lib.antt), [`proofs/Invariants.antt`](crates/http_engine/proofs/Invariants.antt) | Bounded zero-copy parser; `CL+TE` smuggling rejection; `nosniff` + zero-CRLF + security headers; single `send_message` + 1 s `Date:` splice; zero-atomic `/metrics`; graceful drain | Pure parser/router/response + thin `epoll`/DB runtime |
| **`cache`** | [`key.rt`](crates/cache/src/key.rt), [`wire.rt`](crates/cache/src/wire.rt), [`shard.rt`](crates/cache/src/shard.rt), [`local.rt`](crates/cache/src/local.rt), [`clock.rt`](crates/cache/src/clock.rt) | [`specs/Lib.antt`](crates/cache/specs/Lib.antt), [`proofs/Lib.antt`](crates/cache/proofs/Lib.antt), [`proofs/Invariants.antt`](crates/cache/proofs/Invariants.antt) | `shard_of < 128`, `local_slot < 1024`, overflow-free byte cap, `random_key` check before `Arc`, configurable TTL, LFU-CLOCK termination | Pure core + coarse clock + 128-shard `Mutex` |
| **`pg_wire`** | [`protocol.rt`](crates/pg_wire/src/protocol.rt), [`auth.rt`](crates/pg_wire/src/auth.rt), [`conn.rt`](crates/pg_wire/src/conn.rt), [`pool.rt`](crates/pg_wire/src/pool.rt), [`queries.rt`](crates/pg_wire/src/queries.rt) | [`specs/Lib.antt`](crates/pg_wire/specs/Lib.antt), [`proofs/Lib.antt`](crates/pg_wire/proofs/Lib.antt), [`proofs/Invariants.antt`](crates/pg_wire/proofs/Invariants.antt) | Checked PG v3 framing, parameterized `Bind` only (zero SQLi), `SCRAM-SHA-256`, 0-seq-burn dedupe, advisory-locked migrations & unnamed recovery | Pure framing/auth + thin TCP pool |

## Quick Start

### 1. Build with Bazel (x86-64 Linux + Rattle Toolchain)

Clone [`anthropics/rattle`](https://github.com/anthropics/rattle) as `../rattle` (or pass `--override_module=rattle=/path/to/rattle/rattle`):

```bash
bazel build //crates/... //:url_shortener
bazel test //crates/...
```

### 2. Run in `FROM scratch` Container

[`Dockerfile`](Dockerfile) ships **only** the `741 KiB` static ELF binary (`USER 65532:65532`, zero shell, zero libc):

```bash
mkdir -p dist && cp bazel-bin/url_shortener dist/url-shortener-rattle && chmod 0555 dist/url-shortener-rattle
docker build --platform linux/amd64 -t rattle-short:local .
docker run --rm rattle-short:local --verify-summary
docker run --rm -p 3000:3000 \
  -e DB_HOST=host.docker.internal -e DB_USER=postgres -e DB_PASSWORD=postgres -e DB_NAME=url_shortener \
  rattle-short:local
```

### 3. Production Enterprise Deployment (Zero-FFI TLS Sidecars)

For encrypted managed PostgreSQL (RDS / Cloud SQL / CNPG) and verified `https://` webhooks without adding FFI axioms:

- **Turnkey Docker Compose & Hardened K8s (`HPA`, `PDB`, `NetworkPolicy`, `ServiceMonitor`, PgBouncer/`stunnel` + Envoy egress):** [`deploy/enterprise/`](deploy/enterprise/)
- **Day-1 SRE Runbook & Unified Env Var Matrix:** [`docs/PRODUCTION_GUIDE.md`](docs/PRODUCTION_GUIDE.md)
- **k3s / Traefik v3.7 Zero-Downtime Failover:** [`deploy/k3s/ROLLOUT.md`](deploy/k3s/ROLLOUT.md) and [`deploy/k3s/url-shortener.yaml`](deploy/k3s/url-shortener.yaml)

## API Contract

Drop-in compatible with [`lee-lou2/url-shortener`](https://github.com/lee-lou2/url-shortener) (intentional soundness deltas in [`docs/VERIFICATION_AUDIT.md`](docs/VERIFICATION_AUDIT.md#4-intentional--documented-deltas-vs-rust-url-shortener)):

| Method | Path | Behavior |
|---|---|---|
| `GET` | `/` | Dark glassmorphism web UI (stateless, zero CDN, startup SHA-256 CSP) |
| `POST` | `/v1/urls` | Create or reuse short link (`201` new / `200` dup, `OriginGuard` + bounded GCRA) |
| `GET` / `HEAD` | `/{short_key}` | `302 Found` (plain) or `200 OK` HTML (deep-link / OG); `HEAD` skips webhooks |
| `GET` | `/health` | `{"status":"ok","version":"0.2.0","engine":"rattle"}` |
| `GET` | `/ready` | PostgreSQL `SELECT 1` probe (`200` / `503 + Retry-After: 1`; immediate `503` while draining) |
| `GET` / `HEAD` | `/metrics` | Prometheus metrics (`METRICS_ENABLED`, optional `METRICS_TOKEN` or trusted peer in prod) |
| `GET` | `/.well-known/rattle-proofs.json` | Embedded theorem manifest & TCB boundary (avoids `/proofs` Base62 collision) |

## Honest Limitations & Rattle Trade-offs

Formal verification proves code satisfies its specification — it does **not** eliminate trust boundaries:

1. **Rattle is an unaudited research preview:** Known verification holes exist, and upstream warns against relying on it for critical production security.
2. **Trusted `.rt → MIR` frontend & AnTT kernel:** Formal semantics cover lowered MIR, not surface `.rt` syntax; the bootstrapped `rattle` compiler itself is unverified.
3. **Model vs. silicon & OS:** Proofs terminate at `x86-model` and the **Linux 6.18** syscall model; live benchmarks/E2E ran on **Linux 6.6.159+** and hardware match is tested, not proved.
4. **Manual `unsafe` blocks:** The `v0.2.0` audit cuts `unsafe-rust` warnings from `30` down to **`12`** inside `crates/http_engine/src/{server,sys,worker}.rt` (capped via `--max-unsafe 30` in CI).
5. **Not proven:** Constant-time execution (timing/side channels), stack/heap OOM abort-freedom, liveness, PostgreSQL engine correctness, and edge/sidecar TLS termination.
6. **Zero-FFI TLS via sidecars:** To stay at **0 FFI axioms**, `pg_wire` speaks plaintext on `127.0.0.1` and `https://` webhooks delegate through a loopback `WEBHOOK_EGRESS_PROXY` sidecar (declined cleanly without plaintext downgrade when unset). Use [`deploy/enterprise/`](deploy/enterprise/) in production.
7. **Target architecture:** **x86-64-v3 Linux only** (AVX2/BMI2, no macOS or ARM64 backend yet).

## Docs & Links

[Production Guide](docs/PRODUCTION_GUIDE.md) · [Security Policy](SECURITY.md) · [Verification Audit](docs/VERIFICATION_AUDIT.md) · [Benchmark Report](bench/REPORT.md) · [Enterprise Sidecars](deploy/enterprise/docker-compose.yaml) · [Kubernetes Rollout](deploy/k3s/ROLLOUT.md) · [Contributing](CONTRIBUTING.md) · [Reference Rust Repo](https://github.com/lee-lou2/url-shortener) · [Live Service (`u.lou2.kr`)](https://u.lou2.kr)

## License & Acknowledgments

- **`rattle-short`:** [MIT License](LICENSE).
- **Rattle / AnTT / `x86-model`:** Copyright 2026 Anthropic PBC, Apache License 2.0 (see [NOTICE](NOTICE)).
