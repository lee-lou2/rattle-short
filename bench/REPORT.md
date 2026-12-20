# Rust vs Rattle Benchmark Report

- **Status:** `complete`
- **Generated:** `2026-12-20T07:59:09Z`
- **CPU / OS:** x86_64 (x86_64, Linux 6.6.159+, flags: `avx2, bmi2, popcnt, aes, sha_ni`)
- **Memory / PG:** 47.05 GiB · psql (PostgreSQL) 16.16 (Ubuntu 16.16-0ubuntu0.24.04.1)
- **Core Isolation (`taskset`):** server `{'1': '0', '4': '0-3', '8': '0-7'}` · loadgen `8-15` · postgres `16-23`
- **Protocol:** rsloadgen (keep-alive HTTP/1.1) · c=64 · warm-up 2 s · 3×8 s (headline = median, range = min–max)
- **Dataset:** 10,000 hot rows (cold sweep table: 200,000 rows; mix: `{"direct_302": 160000, "html_200": 40000, "legacy_2char": 500, "v1_4char": 199500}`)

## Throughput & Tail Latency

Each cell shows `median RPS (min–max)`. Separate rows distinguish `o3` vs `o3 + whole_program` and pipelined vs non-pipelined runs.

| Scenario | Cores | Pipe | Rust RPS | Rattle (`o3`) RPS | Ratio | Rust p50 / p99 | Rattle p50 / p99 | Resp Bytes (Rust / Rattle) | Date? (R / Rat) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `cold_miss` | 1 | 1× | 36,550 (36,295–37,086) | 54,604 (53,942–57,570) | 1.49× | 1.797 / 2.318 ms | 0.984 / 3.810 ms | 187 / 187 | yes / yes |
| `create_dup` | 1 | 1× | 12,862 (12,626–13,536) | 33,676 (33,387–33,868) | 2.62× | 5.024 / 5.843 ms | 1.735 / 3.683 ms | 210 / 210 | yes / yes |
| `create_new` | 1 | 1× | 6,448 (6,317–6,668) | 10,270 (9,814–10,573) | 1.59× | 9.791 / 13.365 ms | 6.139 / 7.466 ms | 224 / 224 | yes / yes |
| `hot_302` | 1 | 1× | 46,943 (46,802–53,409) | 93,690 (92,841–100,822) | 2.00× | 1.377 / 1.630 ms | 0.682 / 0.783 ms | 184 / 184 | yes / yes |
| `hot_302` | 1 | 16× | 24,945 (24,909–24,955) | 1,043,617 (1,034,411–1,071,280) | 41.84× | 40.900 / 42.000 ms | 0.959 / 1.904 ms | 184 / 184 | yes / yes |
| `hot_html` | 1 | 1× | 43,279 (42,083–43,610) | 87,964 (83,620–91,620) | 2.03× | 1.514 / 1.745 ms | 0.727 / 0.866 ms | 5813 / 5814 | yes / yes |
| `invalid_404` | 1 | 1× | 46,249 (45,210–52,192) | 102,299 (95,657–108,302) | 2.21× | 1.407 / 1.584 ms | 0.622 / 1.102 ms | 173 / 173 | yes / yes |
| `cold_miss` | 4 | 1× | 109,688 (108,005–110,920) | 211,897 (202,272–213,912) | 1.93× | 0.580 / 0.870 ms | 0.209 / 2.787 ms | 187 / 187 | yes / yes |
| `create_dup` | 4 | 1× | 39,614 (39,443–39,707) | 98,654 (97,591–99,156) | 2.49× | 1.610 / 2.020 ms | 0.396 / 5.013 ms | 210 / 210 | yes / yes |
| `create_new` | 4 | 1× | 10,156 (10,006–10,365) | 10,643 (10,597–10,736) | 1.05× | 6.168 / 8.606 ms | 5.951 / 6.926 ms | 224 / 224 | yes / yes |
| `hot_302` | 4 | 1× | 155,855 (151,314–157,849) | 344,773 (341,668–348,564) | 2.21× | 0.408 / 0.741 ms | 0.173 / 0.454 ms | 184 / 184 | yes / yes |
| `hot_html` | 4 | 1× | 138,391 (137,505–138,981) | 306,041 (303,823–306,441) | 2.21× | 0.461 / 0.828 ms | 0.211 / 0.471 ms | 5813 / 5814 | yes / yes |
| `invalid_404` | 4 | 1× | 153,546 (153,105–153,562) | 344,078 (340,205–344,252) | 2.24× | 0.415 / 0.743 ms | 0.180 / 0.440 ms | 173 / 173 | yes / yes |
| `cold_miss` | 8 | 1× | 172,776 (169,262–173,569) | 296,153 (295,482–300,258) | 1.71× | 0.355 / 0.807 ms | 0.146 / 1.740 ms | 188 / 188 | yes / yes |
| `create_dup` | 8 | 1× | 52,424 (50,374–53,352) | 127,232 (126,156–127,481) | 2.43× | 1.186 / 2.138 ms | 0.336 / 2.886 ms | 210 / 210 | yes / yes |
| `create_new` | 8 | 1× | 10,257 (10,111–10,437) | 10,389 (9,990–10,517) | 1.01× | 6.125 / 8.169 ms | 6.131 / 7.100 ms | 224 / 224 | yes / yes |
| `hot_302` | 8 | 1× | 279,644 (274,323–282,620) | 628,366 (614,479–641,693) | 2.25× | 0.225 / 0.428 ms | 0.092 / 0.252 ms | 184 / 184 | yes / yes |
| `hot_html` | 8 | 1× | 262,262 (249,292–266,234) | 551,695 (549,355–554,068) | 2.10× | 0.240 / 0.459 ms | 0.105 / 0.268 ms | 5813 / 5814 | yes / yes |
| `invalid_404` | 8 | 1× | 282,419 (280,438–284,322) | 639,421 (637,476–647,661) | 2.26× | 0.223 / 0.421 ms | 0.092 / 0.221 ms | 173 / 173 | yes / yes |

## Systems & Formal Verification Metrics

| Metric | Rust | Rattle (`o3`) |
|---|---:|---:|
| Binary size | 9.06 MiB (9,494,928 B) | 637.0 KiB (652,328 B) |
| Fully static ELF? | False | True |
| OCI image size | TBD | TBD |
| RSS (idle) | 16.02 MiB (16,793,600 B) | 1.14 MiB (1,196,032 B) |
| RSS (peak load) | 37.26 MiB (39,067,648 B) | 8.36 MiB (8,765,440 B) |
| Cold start to `/health` 200 | 19.04 ms (18.87–24.82) | 19.12 ms (18.62–20.61) |
| 1-line rebuild (debug) | 878.300 ms | TBD |
| 1-line rebuild (release) | 47980.300 ms | 2193.600 ms |
| Proven functions / AnTT theorems | 0 / 0 | 391 / 358 |
| Axioms (total / FFI) | TBD / TBD | 0 / 0 |

## Fairness, Error & DB Integrity Disclosures

- **Errors:** 0 across all measured scenarios.
- **PG `idx_scan` on `invalid_404` & `urls_id_seq` delta on `create_dup`:**
  - `cold_miss` (1c): rust(idx+=106194, seq+=0) · rattle(idx+=161042, seq+=0)
  - `create_dup` (1c): rust(idx+=325626, seq+=0) · rattle(idx+=847014, seq+=0)
  - `invalid_404` (1c): rust(idx+=0, seq+=0) · rattle(idx+=0, seq+=0)
  - `cold_miss` (4c): rust(idx+=315956, seq+=0) · rattle(idx+=606496, seq+=0)
  - `create_dup` (4c): rust(idx+=998960, seq+=0) · rattle(idx+=2491642, seq+=0)
  - `invalid_404` (4c): rust(idx+=0, seq+=0) · rattle(idx+=0, seq+=0)
  - `cold_miss` (8c): rust(idx+=495578, seq+=0) · rattle(idx+=858929, seq+=0)
  - `create_dup` (8c): rust(idx+=1356130, seq+=0) · rattle(idx+=3205987, seq+=0)
  - `invalid_404` (8c): rust(idx+=0, seq+=0) · rattle(idx+=0, seq+=0)

- **Logging / middleware parity:** Rust baseline runs as-shipped (`RUST_LOG=info`, `TraceLayer`); Rattle runs `LOG_LEVEL=info` with zero hot-path redirect logging.
- **Response bytes & `Date:` header:** Exact `avg_response_bytes` and `date_header_emitted` flags are shown above per scenario.
- **Cache memory model:** Rust uses `moka` TinyLFU L1 (32 MiB). Rattle uses a 2-tier hybrid: per-worker direct-mapped `WorkerCache` L0 (1,024 `Found`-only slots, ~48 KiB/worker, 5 s refresh bound) + shared 128-shard `#[repr(align(128))]` L1 `LinkCache` (32 MiB global cap, 16 KiB shard headers).
- **Production network caveat:** Single-host loopback benchmark on x86-64 Linux. Multi-node production topologies add ingress-to-worker and worker-to-PostgreSQL network RTT on cold misses/writes.
