# Formal Verification & Parity Audit (`docs/VERIFICATION_AUDIT.md`)

- **Baseline:** [`lee-lou2/url-shortener`](https://github.com/lee-lou2/url-shortener) (Rust Axum 0.8 + SQLx + PostgreSQL 16 + moka TinyLFU)
- **Target:** [`lee-lou2/rattle-short`](https://github.com/lee-lou2/rattle-short) (Zero-FFI Pure Rattle + AnTT, `x86_64-linux`)
- **Automated Tools:** [`tests/audit_proofs.py`](../tests/audit_proofs.py) · [`tests/e2e_parity.py`](../tests/e2e_parity.py) · [`bench/run_bench.sh`](../bench/run_bench.sh)
- **Operations & Security:** [`docs/PRODUCTION_GUIDE.md`](PRODUCTION_GUIDE.md) · [`SECURITY.md`](../SECURITY.md)

## 1. Verified Release Snapshot (`v0.2.0`, 2026-12-22)

All Phase 3 x86-64 Linux verification, unit, parity, chaos, fresh-DB migration, and benchmark gates passed against the exact published `v0.2.0` binary below (`c59c1424...`).

| Gate | Status | Measured Result (`v0.2.0` Enterprise Hardened) |
|---|---|---|
| **AnTT Formal Verdict Build** (`bazel build //crates/... //:url_shortener`, `o3 = True, whole_program = True`) | **PASS (`PROVEN_BINARY`, 50/50 targets)** | `0` axioms (`url_shortener.axioms` absent), `0` FFI axioms, `0` `proved = False`, `0` unproved items |
| **Verified Static ELF Binary** (`x86-64-linux`, zero glibc) | **VERIFIED** | `758,584` bytes (`740.8 KiB`) · SHA-256 `c59c1424bada806bf8d39c0cf8a75f83d5ca23bdcd74c4c1a430afdf771e2df3` |
| **Static Proof / Anti-Cheat Gate** (`tests/audit_proofs.py --max-unsafe 30`) | **PASS** | `465` proven `#[total]` fns / `656` total fns · **`365` AnTT theorems** · `0` errors · `0` holes · **`12` `unsafe-rust` warnings** (slashed from 30; strictly inside `http_engine/{server,sys,worker}.rt`) · `Allows.antt` on all 7 crates + root |
| **Bazel Unit Tests** (`bazel test //crates/...`) | **7 / 7 PASS** | `cache_test`, `codec_test`, `common_test`, `http_engine_test`, `pg_wire_test`, `security_test`, `views_test` |
| **Black-Box E2E Parity vs Rust + PG16** (`tests/e2e_parity.py --rattle-ratified`) | **18 / 18 PASS · 0 DIFFS** | Rust `17/17 PASS`, Rattle `18/18 PASS` (including 62 s live L1 takedown expiry), `rust_vs_rattle_diffs = 0` |
| **Enterprise Chaos & Compliance Suite** (`tests/e2e_enterprise.py`) | **9 / 9 PASS** | Slowloris trickle `408`, `SIGTERM` drain (`0` drops), PG restart/proxy recovery, DB pool saturation `503 + Retry-After`, `/metrics` Bearer auth & counter deltas, GCRA 3,000-IP flood bounded RSS + self-heal, extended SSRF + `SELF_HOSTS`, HTTP/1.1 `400/413/414/417/431/405+Allow/HEAD/OPTIONS`, loopback `WEBHOOK_EGRESS_PROXY` + bit-exact HMAC-SHA256 |
| **Fresh-DB Atomic Migration** (`RUN_MIGRATIONS=true` on empty PG16) | **PASS** | Advisory-locked compound `BEGIN; CREATE TABLE ...; CREATE UNIQUE INDEX ...; COMMIT` verified clean (`TX_IDLE` preserved, exit 0) |
| **Head-to-Head Benchmark (`v0.2.0`, 8 vCPU Xeon + PG16)** | **PASS (`0` errors, RSS ≤ 2 MiB)** | `1c hot_302`: **`70,279` vs `28,418` RPS (`2.47×`)** · `1c 16× pipe`: **`633,996` vs `24,764` RPS (`25.60×`)** · `1c create_dup`: **`18,189` vs `6,537` RPS (`2.78×`)** · `4c cold_miss`: **`115,888` vs `57,372` RPS (`2.02×`)** · `4c create_dup`: **`45,292` vs `17,511` RPS (`2.59×`)** · Idle RSS **`1.63 MiB`** (`10.0×` lower than Rust `16.28 MiB`) · 4c Peak RSS **`9.02 MiB`** (`3.1×` lower than Rust `27.91 MiB`) |

*(Historical 24-vCPU AMD EPYC `v0.1.0` scaling baseline in `bench/results.json`: `628k` `hot_302` / `639k` `invalid_404` RPS on 8 cores, `1.04M` 1c pipelined RPS.)*

---

## 2. Proven vs. Trusted (Rattle TCB Boundary)

Per Anthropic's upstream Rattle `THREAT_MODEL.md`:

| Layer | Status | What Is Proven / What Must Be Trusted |
|---|---|---|
| **Pure Crate Logic & Specs** (`common`, `codec` pure, `views`, `security` pure, `http_engine` parser/router/response/conn/addr, `pg_wire` protocol/auth parser, `cache` math) | **PROVEN** (AnTT) | Total (`#[total]`), terminating, panic-free, no UB, satisfies non-vacuous functional `ensures` contracts (`Allows.antt` restricts to `no_more` for stack-only `codec` or `allocations` for heap-allocating pure crates — zero syscalls). |
| **MIR → x86-64 ELF Backend** (`IsBuiltFrom`, zero FFI / no `cc_deps`) | **PROVEN** (source) | Verified self-hosted Rattle O3 backend (**NOT LLVM**). Because `BUILD.bazel` omits `cc_deps`/`rust_deps`/`axioms`, the verdict covers compiled x86-64 machine bytes against MIR semantics. Caveat: the bootstrapped `rattle` compiler binary itself is unverified. |
| **`.rt` → MIR Frontend & Contract Elaboration** | **TRUSTED** | Rattle defines formal semantics on lowered MIR, not surface `.rt` syntax. Contract text is audited manually and via `tests/audit_proofs.py`. |
| **AnTT Kernel, Elaborator & Cache** | **TRUSTED** | Research-preview kernel/elaborator; no independent line-by-line audit. |
| **`x86-model`, Linux 6.18 Syscall Model, Hardware & Resource Limits** | **TRUSTED / TESTED** | Upstream Rattle models x86-64 and the **Linux 6.18** syscall ABI; live benchmarks & E2E tests ran on **Linux 6.6.159+** (AMD EPYC 7B13). Model match to real silicon/kernels is tested, not proved. OOM/stack-overflow aborts satisfy any contract, so live E2E execution is mandatory. Timing, side channels, PostgreSQL internals, and edge/sidecar TLS are out of scope. |
| **Manual `unsafe` blocks (`12` warnings in `audit_report.json`)** | **AUDITED** | Reduced from 30 to 12 in `v0.2.0`; strictly confined to `crates/http_engine/src/{server,sys,worker}.rt` for raw `fd` close/epoll wrapper boundaries and enforced with `--max-unsafe 30` in CI. |

---

## 3. Per-Crate Formal Verification Matrix

| Crate | `Allows.antt` Boundary | Verified Properties |
|---|---|---|
| `common` | `"" -> allocations` | Validated port/pool/rate/timeout bounds (`DB_MAX_CONNECTIONS ≤ 64`, `PORT`/`RATE`/`BURST > 0`), production fail-fast rules, integer basis points (zero floats), `400 ≤ status < 600` with generic 5xx messages. |
| `codec` | `"" -> no_more`; `"csprng" -> getrandom` | `BASE62_LUT` soundness; `parse_short_key`/`encode_short_key` **unconditional bijection** (v1 `5..=15`, legacy `3..=4` with `id ≤ 3843`); strict rejection of leading `'0'` & overflow `> i64::MAX`; FIPS 180-4 SHA-256 & streaming equiv; `dedupe_hash_v2` framing injectivity; strict RFC 4648 Base64; RFC 2104 HMAC + `ct_eq_32`; PBKDF2-SHA256; RFC 1321 MD5; zero-bias `select_base62_byte`. |
| `http_engine` | Pure parser/router/response/conn/addr; thin `epoll`, `metrics` + DB pool | Bounded zero-copy parser (`start + len ≤ buf.len`); `try_parse_fast_get` parity with `parse_request`; `CL+TE` smuggling rejection; `nosniff`, `Referrer-Policy`, `X-Frame-Options`, `Permissions-Policy`, exact `Content-Length`, zero-CRLF header invariants; safe truncated `sockaddr` decoding; zero-atomic `LocalMetrics` hot path; graceful `SIGTERM` drain. |
| `pg_wire` | `"protocol" -> allocations`; `"auth" -> getrandom`; thin TCP pool | Big-endian `u32`/`i32`/`i64` bijections; overflow-free frame headers (`4 ≤ len ≤ 16 MiB`); `try_split_frame` cursor bounds; `write_cstring` zero interior NUL; SCRAM-SHA-256 attribute parser & state machine; parameterized `Bind` only (zero SQL interpolation); advisory-locked migrations & PgBouncer unnamed auto-recovery (`42P05`). |
| `cache` | Pure sharding/key/expiry/eviction; coarse clock + 128-shard `Mutex` | `shard_of < 128`, `local_slot_of < 1024`; overflow-free byte cap (`total_bytes ≤ max_bytes` — caught a real `u64::MAX` overflow during proving); `random_key` check before `Arc`; TTL configurable (`CACHE_TTL_SECS`); LFU-CLOCK eviction termination; `0` cleanly disables L0/L1. |
| `security` | `"" -> allocations`; `"gcra::gcra_rng" -> getrandom`; `"webhook::webhook_io"` 17 syscalls | `is_global_v4`/`is_global_v6` blocks 21+ reserved/private/transition CIDRs + `::ffff:` mapped equivalence; `http(s)` URL validation + `SELF_HOSTS` self-shortening guard; W3C Fetch Metadata `OriginGuard` exact table; overflow-free bounded `u128` GCRA + IPv6 `/64` + `TRUSTED_PROXY_DEPTH` `X-Forwarded-For`; loopback `WEBHOOK_EGRESS_PROXY` + HMAC-SHA256 signing. |
| `views` | `"" -> allocations` | Total HTML escaping (`<`, `>`, `"`, `'`, `&`, `len ≤ 6 × input`, UTF-8 preserved); strict JSON parser & status mapping (`400`/`413`/`415`/`422`); CRLF→LF SHA-256 CSP; cache-compile re-validation blocking legacy `javascript:` rows. |
| `url_shortener` (`root`) | Binary wiring (`o3 = True, whole_program = True`, 0 FFI) | `#![never_panics]`, `--verify-summary` manifest, pre-spawn `Signals::new`, `eventfd2` graceful drain, structured JSON/text stderr lifecycle logging. |

---

## 4. Intentional & Documented Deltas vs. Rust `url-shortener`

| # | Area | Rust (`url-shortener`) | Rattle (`rattle-short`) | Reason |
|---|---|---|---|---|
| 1 | `encode_short_key(3844, "AZ")` | Emits 5-char `"A100Z"`, which `parse_short_key` misroutes to V1 and rejects (`3906` decodes to wrong ID). | Returns `None` for `Legacy && id > 3843`. | **Real bug caught by formal proof** — guarantees unconditional bijection. |
| 2 | `https://` Webhooks | Dispatches via `reqwest` (TLS). | Accepts `https://` at create (100% dedupe parity), delivers `http://` natively with DNS pinning; declines `https://` cleanly (`tls_unsupported++`) when no proxy is configured; in `v0.2.0` delegates `https://` through loopback `WEBHOOK_EGRESS_PROXY` (Envoy/Caddy sidecar in [`deploy/enterprise/`](../deploy/enterprise/)) with optional HMAC-SHA256 signing. | Preserves **0 FFI axioms** (no OpenSSL/rustls linked into verified binary). |
| 3 | Lone `Transfer-Encoding: chunked` | Accepted by Hyper/Axum (`CL+TE` rejected). | `400 Bad Request` (`CL+TE` always `400`). | Hardening delta (zero CL.TE/TE.CL surface). |
| 4 | `GET /health` | `{"status":"ok","version":"0.1.0"}` | `{"status":"ok","version":"0.2.0","engine":"rattle"}` | Engine identification (`status == "ok"` compatible). |
| 5 | `GET /.well-known/rattle-proofs.json` & `--verify-summary` | Not present. | Static verification manifest & CLI exit-0 summary (references `docs/VERIFICATION_AUDIT.md`). | Auditor transparency (avoids `/proofs` Base62 collision). |
| 6 | PostgreSQL TLS | Configurable SQLx (disabled inside ClusterIP). | Plaintext PG v3 (`SslMode::Disable`) inside pod loopback; pair with PgBouncer/stunnel TLS sidecar ([`deploy/enterprise/`](../deploy/enterprise/)) for RDS/Cloud SQL. | Preserves **0 FFI axioms** while enabling `verify-full` TLS externally. |
| 7 | HTTP `Date` header | Emitted by Hyper (~37 B/resp). | 1 s cached RFC 7231 `Date:` header spliced via `send_message`. | Strict byte-for-byte wire parity. |
| 8 | Missing `Host:` on HTTP/1.1 `GET` | Hyper/Axum returns `200`. | Strictly returns `400 Bad Request`. | RFC 9112 §3.2 compliance. |
| 9 | Enterprise endpoints & status codes (`v0.2.0`) | Not present. | `GET /metrics` (Prometheus, zero-atomic hot path, reserved key), `414` oversized URI, `417` unknown `Expect:`, `504` DB timeout, `503 + Retry-After: 1` overload/drain. | Production SRE observability & resilience. |

---

## 5. Reproducing the Verification Gates

```bash
# 1. Static anti-cheat, theorem catalog & unsafe-block cap check
python3 tests/audit_proofs.py --root . --max-unsafe 30 --json-out tests/audit_report.json

# 2. Full AnTT formal verification + verified O3 static binary (x86-64 Linux + Rattle)
bazel build //crates/... //:url_shortener
bazel test //crates/...

# 3. Black-box 18-test E2E parity against Rust baseline + PostgreSQL
python3 tests/e2e_parity.py \
  --compare-rust /path/to/rust/url-shortener \
  --compare-rattle bazel-bin/url_shortener \
  --db-url postgresql://postgres:postgres@127.0.0.1:5432/url_shortener \
  --rattle-ratified

# 4. Enterprise chaos & hardening E2E suite (9/9 scenarios)
python3 tests/e2e_enterprise.py \
  --bin bazel-bin/url_shortener \
  --db-url postgresql://postgres:postgres@127.0.0.1:5432/url_shortener_test
```
