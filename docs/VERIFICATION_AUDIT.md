# Formal Verification & Parity Audit (`docs/VERIFICATION_AUDIT.md`)

- **Baseline:** [`lee-lou2/url-shortener`](https://github.com/lee-lou2/url-shortener) (Rust Axum 0.8 + SQLx + PostgreSQL 16 + moka TinyLFU)
- **Target:** [`lee-lou2/rattle-short`](https://github.com/lee-lou2/rattle-short) (Zero-FFI Pure Rattle + AnTT, `x86_64-linux`)
- **Automated Tools:** [`tests/audit_proofs.py`](../tests/audit_proofs.py) · [`tests/e2e_parity.py`](../tests/e2e_parity.py) · [`bench/run_bench.sh`](../bench/run_bench.sh)

## 1. Verified Release Snapshot (2026-12-20)

| Gate | Status | Measured Result |
|---|---|---|
| **AnTT Formal Verdict Build** (`bazel build //crates/... //:url_shortener`, `o3 = True, whole_program = True`) | **PASS (`PROVEN_BINARY`)** | `0` axioms (`url_shortener.axioms` absent), `0` FFI axioms, `0` `proved = False`, `0` unproved items |
| **Verified Static ELF Binary** (`x86-64-linux`, zero glibc) | **VERIFIED** | `652,328` bytes (`637.0 KiB`) · SHA-256 `44dbc71e7e1d7e145c9752fe171c1c317791c9283ec9c49ffb8534b762bf2785` |
| **Static Proof / Anti-Cheat Gate** (`tests/audit_proofs.py`) | **PASS** | `391` proven `#[total]` fns / `540` total fns · **`358` AnTT theorems** · `0` errors · `0` holes |
| **Bazel Unit Tests** (`bazel test //crates/...`) | **5 / 5 PASS** | `cache_test`, `codec_test`, `pg_wire_test`, `security_test`, `views_test` |
| **Black-Box E2E Parity vs Rust + PG16** (`tests/e2e_parity.py --rattle-ratified`) | **18 / 18 PASS · 0 DIFFS** | Rust `17/17 PASS`, Rattle `18/18 PASS` (including 62 s live L1 takedown expiry), `rust_vs_rattle_diffs = 0` |
| **Head-to-Head Benchmark** (`bench/results.json`) | **COMPLETE (`0` errors)** | `2.00×–2.62×` faster across 1c/4c/8c reads & dedupe (`628k` `hot_302` / `639k` `invalid_404` RPS on 8c), `14.1×` lower idle RSS (`1.14` vs `16.02 MiB`), `4.5×` lower peak RSS (`8.36` vs `37.26 MiB`) |

---

## 2. Proven vs. Trusted (Rattle TCB Boundary)

Per Anthropic's upstream Rattle `THREAT_MODEL.md`:

| Layer | Status | What Is Proven / What Must Be Trusted |
|---|---|---|
| **Pure Crate Logic & Specs** (`common`, `codec` pure, `views`, `security` pure, `http_engine` parser/router/response/conn/addr, `pg_wire` protocol/auth parser, `cache` math) | **PROVEN** (AnTT) | Total (`#[total]`), terminating, panic-free, no UB, satisfies non-vacuous functional `ensures` contracts (`Allows.antt` restricts to `no_more` for stack-only `codec` or `allocations` for heap-allocating pure crates — zero syscalls). |
| **MIR → x86-64 ELF Backend** (`IsBuiltFrom`, zero FFI / no `cc_deps`) | **PROVEN** (source) | Verified self-hosted Rattle O3 backend (**NOT LLVM**). Because `BUILD.bazel` omits `cc_deps`/`rust_deps`/`axioms`, the verdict covers compiled x86-64 machine bytes against MIR semantics. Caveat: the bootstrapped `rattle` compiler binary itself is unverified. |
| **`.rt` → MIR Frontend & Contract Elaboration** | **TRUSTED** | Rattle defines formal semantics on lowered MIR, not surface `.rt` syntax. Contract text is audited manually and via `tests/audit_proofs.py`. |
| **AnTT Kernel, Elaborator & Cache** | **TRUSTED** | Research-preview kernel/elaborator; no independent line-by-line audit. |
| **`x86-model`, Linux Syscall Model, Hardware & Resource Limits** | **TRUSTED / TESTED** | Model match to real AMD EPYC silicon and Linux 6.x is tested, not proved. OOM/stack-overflow aborts satisfy any contract, so live E2E execution is mandatory. Timing, side channels, PostgreSQL internals, and edge TLS are out of scope. |

---

## 3. Per-Crate Formal Verification Matrix

| Crate | `Allows.antt` Boundary | Verified Properties |
|---|---|---|
| `common` | `"" -> allocations` | Validated port/pool/rate bounds (`PORT`/`DB_MAX`/`RATE`/`BURST > 0`), integer basis points (zero floats), `400 ≤ status < 600` with generic 5xx messages. |
| `codec` | `"" -> no_more`; `"csprng" -> getrandom` | `BASE62_LUT` soundness; `parse_short_key`/`encode_short_key` **unconditional bijection** (v1 `5..=15`, legacy `3..=4` with `id ≤ 3843`); strict rejection of leading `'0'` & overflow `> i64::MAX`; FIPS 180-4 SHA-256 & streaming equiv; `dedupe_hash_v2` framing injectivity; strict RFC 4648 Base64; RFC 2104 HMAC + `ct_eq_32`; PBKDF2-SHA256; RFC 1321 MD5; zero-bias `select_base62_byte`. |
| `http_engine` | Pure parser/router/response/conn/addr; thin `epoll` + DB pool | Bounded zero-copy parser (`start + len ≤ buf.len`); `try_parse_fast_get` parity with `parse_request`; `CL+TE` smuggling rejection; `nosniff`, exact `Content-Length`, zero-CRLF header invariants; safe truncated `sockaddr` decoding. |
| `pg_wire` | `"protocol" -> allocations`; `"auth" -> getrandom`; thin TCP pool | Big-endian `u32`/`i32`/`i64` bijections; overflow-free frame headers (`4 ≤ len ≤ 16 MiB`); `try_split_frame` cursor bounds; `write_cstring` zero interior NUL; SCRAM-SHA-256 attribute parser & state machine; parameterized `Bind` only (zero SQL interpolation). |
| `cache` | Pure sharding/key/expiry/eviction; coarse clock + 128-shard `Mutex` | `shard_of < 128`, `local_slot_of < 1024`; overflow-free byte cap (`total_bytes ≤ max_bytes` — caught a real `u64::MAX` overflow during proving); `random_key` check before `Arc`; TTL ≤ 60 s; LFU-CLOCK eviction termination. |
| `security` | `"" -> allocations`; `"gcra::gcra_rng" -> getrandom`; `"webhook::webhook_io"` 17 syscalls | `is_global_v4`/`is_global_v6` blocks 21+ reserved/private/transition CIDRs + `::ffff:` mapped equivalence; `http(s)` URL validation; W3C Fetch Metadata `OriginGuard` exact table; overflow-free `u128` GCRA + IPv6 `/64` bucketing. |
| `views` | `"" -> allocations` | Total HTML escaping (`<`, `>`, `"`, `'`, `&`, `len ≤ 6 × input`, UTF-8 preserved); strict JSON parser & status mapping (`400`/`413`/`415`/`422`); CRLF→LF SHA-256 CSP; cache-compile re-validation blocking legacy `javascript:` rows. |
| `url_shortener` (`root`) | Binary wiring (`o3 = True, whole_program = True`, 0 FFI) | `#![never_panics]`, `--verify-summary` manifest, pre-spawn `Signals::new`, `eventfd2` graceful drain. |

---

## 4. Intentional & Documented Deltas vs. Rust `url-shortener`

| # | Area | Rust (`url-shortener`) | Rattle (`rattle-short`) | Reason |
|---|---|---|---|---|
| 1 | `encode_short_key(3844, "AZ")` | Emits 5-char `"A100Z"`, which `parse_short_key` misroutes to V1 and rejects (`3906` decodes to wrong ID). | Returns `None` for `Legacy && id > 3843`. | **Real bug caught by formal proof** — guarantees unconditional bijection. |
| 2 | `https://` Webhooks | Dispatches via `reqwest` (TLS). | Accepts `https://` at create (100% dedupe parity), delivers `http://` natively with DNS pinning, declines `https://` with `tls_unsupported` (zero plaintext downgrade) unless `WEBHOOK_EGRESS_PROXY` sidecar is set. | Preserves **0 FFI axioms** (no OpenSSL/rustls). |
| 3 | Lone `Transfer-Encoding: chunked` | Accepted by Hyper/Axum (`CL+TE` rejected). | `400 Bad Request` (`CL+TE` always `400`). | Hardening delta (zero CL.TE/TE.CL surface). |
| 4 | `GET /health` | `{"status":"ok","version":"0.1.0"}` | `{"status":"ok","version":"0.1.0","engine":"rattle"}` | Engine identification (`status == "ok"` compatible). |
| 5 | `GET /.well-known/rattle-proofs.json` & `--verify-summary` | Not present. | Static verification manifest & CLI exit-0 summary. | Auditor transparency (avoids `/proofs` Base62 collision). |
| 6 | PostgreSQL TLS | Configurable SQLx (disabled inside ClusterIP). | Plaintext PG v3 (`SslMode::Disable`). | Trusted private network / loopback boundary. |
| 7 | HTTP `Date` header | Emitted by Hyper (~37 B/resp). | 1 s cached RFC 7231 `Date:` header spliced via `send_message`. | Strict byte-for-byte wire parity. |
| 8 | Missing `Host:` on HTTP/1.1 `GET` | Hyper/Axum returns `200`. | Strictly returns `400 Bad Request`. | RFC 9112 §3.2 compliance. |

---

## 5. Reproducing the Verification Gates

```bash
# 1. Static anti-cheat & theorem catalog check
python3 tests/audit_proofs.py --root . --json-out tests/audit_report.json

# 2. Full AnTT formal verification + verified O3 static binary (x86-64 Linux + Rattle)
bazel build //crates/... //:url_shortener
bazel test //crates/...

# 3. Black-box 18-test E2E parity against Rust baseline + PostgreSQL
python3 tests/e2e_parity.py \
  --compare-rust /path/to/rust/url-shortener \
  --compare-rattle bazel-bin/url_shortener \
  --db-url postgresql://postgres:postgres@127.0.0.1:5432/url_shortener \
  --rattle-ratified
```
