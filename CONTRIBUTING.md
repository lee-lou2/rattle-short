# Contributing to `rattle-short`

Thanks for contributing! `rattle-short` is a zero-FFI, formally verified URL shortener written in [Anthropic's Rattle](https://github.com/anthropics/rattle) and checked with **AnTT**.

## Prerequisites

- **Target platform:** x86-64-v3 Linux (AVX2/BMI2) for Rattle compilation and `bazel test`.
- **Bazel:** Version pinned in [`.bazelversion`](.bazelversion).
- **Rattle toolchain:** Clone `anthropics/rattle` as `../rattle` (or pass `--override_module=rattle=/path/to/rattle/rattle`).
- **Python 3.10+ & PostgreSQL 16** for static proof auditing and E2E parity/enterprise tests.

## Development & Verification Workflow

Before opening a pull request, run every applicable gate:

```bash
# 1. Static anti-cheat, SPDX/hygiene & unsafe-block cap check
python3 tests/audit_proofs.py --root . --max-unsafe 30

# 2. Full AnTT formal verification + verified O3 static binary
bazel build //crates/... //:url_shortener

# 3. Unit tests across all crates
bazel test //crates/...

# 4. E2E parity & enterprise chaos tests (with PostgreSQL 16 running)
python3 tests/e2e_parity.py \
  --compare-rattle bazel-bin/url_shortener \
  --db-url postgresql://postgres:postgres@127.0.0.1:5432/url_shortener \
  --rattle-ratified

python3 tests/e2e_enterprise.py \
  --binary bazel-bin/url_shortener \
  --db-url postgresql://postgres:postgres@127.0.0.1:5432/url_shortener
```

For performance-sensitive changes in `crates/http_engine`, `crates/cache`, or `crates/codec`, also run the benchmark regression gate (`bench/run_bench.sh --baseline bench/results.json --max-regress-pct 1.0 --max-idle-rss-bytes 2097152`).

## Mandatory Repository Rules

1. **Zero Axioms / Zero FFI:** Never add `cc_deps`, `rust_deps`, `extern "C"`, `axioms`, `proved = False`, vacuous `ensures { ⊤ }`, or proof holes (`?` / `sorry` / `admit`).
2. **MIT SPDX Headers:** Every `.rt` source file MUST carry `// SPDX-License-Identifier: MIT` at the top. Apache-2.0 attribution for upstream Rattle, AnTT, and `x86-model` belongs solely in [`NOTICE`](NOTICE).
3. **No Internal Scratch References:** Never reference private workspace/scratch directories or untracked planning docs in production code, proof manifests (`/.well-known/rattle-proofs.json`), tests, or public documentation.
4. **Hot-Path Discipline:** Do **not** add locks, atomics (`Atomic*::fetch_add`), heap allocations, or `clock_gettime` calls to the `hot_302` / `invalid_404` L0 hit path.
5. **Secret Safety:** Never print, log, or embed `DB_PASSWORD`, `WEBHOOK_SIGNING_SECRET`, or `METRICS_TOKEN` in errors, diagnostics, metrics, or test fixtures.
6. **Honest Documentation:** Keep measured numbers strictly backed by `tests/audit_report.json` or `bench/results.json`. Never fabricate benchmarks or unverified theorem counts.
7. **Deployment Manifests:** Validate any edits under `deploy/` with `docker compose config` and `kubeconform` (or YAML parsing) before committing.
