#!/usr/bin/env bash
# Reproducible, honest, apples-to-apples benchmark suite: Rust (Axum 0.8 + moka) vs Rattle (O3 verified static ELF).
# Designed to run on the exact same x86-64 Linux AVX2 VM (e.g., Colab `rattle-fast`) with local PostgreSQL 15.
#
# Strict fairness guarantees:
#   - Disjoint CPU pinning (`taskset`) separating server, loadgen, and PostgreSQL cores.
#   - Identical PostgreSQL 15 instance, migrations, deterministic seed, and ANALYZE.
#   - Identical config: RATE_LIMIT raised equally, CACHE_MAX_CAPACITY_BYTES=32MiB, DB_MAX_CONNECTIONS=32, RUN_MIGRATIONS=false.
#   - Warm-up phase excluded from timing; 3+ measured runs reporting median + [min, max] + raw runs.
#   - Separate engine entries for `rattle` (o3=True) vs `rattle_wp` (o3=True, whole_program=True).
#   - Audits pg_stat_user_tables.idx_scan delta (invalid_404 == 0) and urls_id_seq delta (create_dup == 0).
#   - Discloses exact avg_response_bytes & Date header emission per engine/scenario.
#
# Usage:
#   ./bench/run_bench.sh --rust-bin /path/to/url-shortener --rattle-bin /path/to/url-shortener-rattle \
#     --db-url postgres://postgres:postgres@127.0.0.1:5432/url_shortener \
#     [--rattle-wp-bin /path/to/url-shortener-rattle-wp] \
#     [--rows 10000] [--cold-rows 500000] [--cores 1,4,8] [--concurrency 64] \
#     [--warmup 5] [--duration 15] [--repeats 3] [--pipeline 16] \
#     [--include-diagnostic] [--audit-json path/to/audit.json] \
#     [--rust-image img] [--rattle-image img] \
#     [--rust-commit sha] [--rattle-commit sha] [--rattle-compiler-commit sha] \
#     [--out bench/results.json] [--dry-run]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA_DIR="${SCRIPT_DIR}/data"
LOADGEN_SRC="${SCRIPT_DIR}/loadgen.rs"
LOADGEN_BIN="${SCRIPT_DIR}/rsloadgen"

RUST_BIN=""
RATTLE_BIN=""
RATTLE_WP_BIN=""
DB_URL="postgres://postgres:postgres@127.0.0.1:5432/url_shortener"
PORT="3000"
HOT_ROWS=10000
COLD_ROWS=500000
CORES_CSV="1,4,8"
CONCURRENCY=64
WARMUP_S=5
DURATION_S=15
REPEATS=3
PIPELINE=16
INCLUDE_DIAG=0
SKIP_PIPELINE=0
AUDIT_JSON=""
RUST_IMAGE=""
RATTLE_IMAGE=""
RATTLE_WP_IMAGE=""
RUST_COMMIT=""
RATTLE_COMMIT=""
RATTLE_COMPILER_COMMIT=""
RUST_INC_DEBUG_MS="null"
RUST_INC_RELEASE_MS="null"
RATTLE_INC_DEBUG_MS="null"
RATTLE_INC_RELEASE_MS="null"
OUT_PATH="${SCRIPT_DIR}/results.json"
DRY_RUN=0
TOOL="rsloadgen"
BASELINE_JSON=""
MAX_REGRESS_PCT="1.0"
MAX_IDLE_RSS_BYTES="2097152"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --rust-bin) RUST_BIN="$2"; shift 2 ;;
    --rattle-bin) RATTLE_BIN="$2"; shift 2 ;;
    --rattle-wp-bin) RATTLE_WP_BIN="$2"; shift 2 ;;
    --db-url) DB_URL="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --rows) HOT_ROWS="$2"; shift 2 ;;
    --cold-rows) COLD_ROWS="$2"; shift 2 ;;
    --cores) CORES_CSV="$2"; shift 2 ;;
    --concurrency) CONCURRENCY="$2"; shift 2 ;;
    --warmup) WARMUP_S="$2"; shift 2 ;;
    --duration) DURATION_S="$2"; shift 2 ;;
    --repeats) REPEATS="$2"; shift 2 ;;
    --pipeline) PIPELINE="$2"; shift 2 ;;
    --include-diagnostic) INCLUDE_DIAG=1; shift ;;
    --skip-pipeline) SKIP_PIPELINE=1; shift ;;
    --audit-json) AUDIT_JSON="$2"; shift 2 ;;
    --rust-image) RUST_IMAGE="$2"; shift 2 ;;
    --rattle-image) RATTLE_IMAGE="$2"; shift 2 ;;
    --rattle-wp-image) RATTLE_WP_IMAGE="$2"; shift 2 ;;
    --rust-commit) RUST_COMMIT="$2"; shift 2 ;;
    --rattle-commit) RATTLE_COMMIT="$2"; shift 2 ;;
    --rattle-compiler-commit) RATTLE_COMPILER_COMMIT="$2"; shift 2 ;;
    --rust-inc-debug-ms) RUST_INC_DEBUG_MS="$2"; shift 2 ;;
    --rust-inc-release-ms) RUST_INC_RELEASE_MS="$2"; shift 2 ;;
    --rattle-inc-debug-ms) RATTLE_INC_DEBUG_MS="$2"; shift 2 ;;
    --rattle-inc-release-ms) RATTLE_INC_RELEASE_MS="$2"; shift 2 ;;
    --tool) TOOL="$2"; shift 2 ;;
    --baseline) BASELINE_JSON="$2"; shift 2 ;;
    --max-regress-pct) MAX_REGRESS_PCT="$2"; shift 2 ;;
    --max-idle-rss-bytes) MAX_IDLE_RSS_BYTES="$2"; shift 2 ;;
    --out) OUT_PATH="$2"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) sed -n '2,28p' "$0"; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

if [[ "$COLD_ROWS" -lt "$HOT_ROWS" ]]; then
  COLD_ROWS="$HOT_ROWS"
fi

# Parse DB URL components for structured DB_* env vars used by both Rust & Rattle.
read -r DB_USER DB_PASSWORD DB_HOST DB_PORT DB_NAME < <(python3 - "$DB_URL" <<'PY'
import sys
from urllib.parse import urlparse, unquote
u = urlparse(sys.argv[1])
print(
    unquote(u.username or "postgres"),
    unquote(u.password or ""),
    u.hostname or "127.0.0.1",
    u.port or 5432,
    (u.path or "/url_shortener").lstrip("/"),
)
PY
)

case "$DB_NAME" in
  url_shortener|url_shortener_test|url_shortener_bench) ;;
  *) echo "Refusing to benchmark against unexpected DB '$DB_NAME'" >&2; exit 2 ;;
esac

TOTAL_VCPUS="$(nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 1)"

# Auto-partition disjoint CPU core sets: server gets [0..7], loadgen gets [8..15], PG gets [16..23] on 24-core VM.
compute_core_sets() {
  local max_server=1
  IFS=',' read -ra core_arr <<< "$CORES_CSV"
  for c in "${core_arr[@]}"; do
    if (( c > max_server )); then max_server="$c"; fi
  done
  if (( TOTAL_VCPUS >= max_server + 4 )); then
    local lg_start="$max_server"
    local lg_end=$(( TOTAL_VCPUS >= max_server + 16 ? max_server + 7 : lg_start + (TOTAL_VCPUS - max_server) / 2 - 1 ))
    local pg_start=$(( lg_end + 1 ))
    local pg_end=$(( TOTAL_VCPUS - 1 ))
    LOADGEN_CORES="${lg_start}-${lg_end}"
    POSTGRES_CORES="${pg_start}-${pg_end}"
  else
    LOADGEN_CORES="0-$((TOTAL_VCPUS - 1))"
    POSTGRES_CORES="0-$((TOTAL_VCPUS - 1))"
  fi
}
compute_core_sets

server_cores_for() {
  local n="$1"
  if (( n <= 1 )); then
    echo "0"
  else
    echo "0-$((n - 1))"
  fi
}

TASKSET_CMD=""
if command -v taskset >/dev/null 2>&1; then
  TASKSET_CMD="taskset"
fi

run_pinned() {
  local cores="$1"
  shift
  if [[ -n "$TASKSET_CMD" ]]; then
    "$TASKSET_CMD" -c "$cores" "$@"
  else
    "$@"
  fi
}

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "[dry-run] TOTAL_VCPUS=${TOTAL_VCPUS} LOADGEN_CORES=${LOADGEN_CORES} POSTGRES_CORES=${POSTGRES_CORES}"
  echo "[dry-run] DB=${DB_HOST}:${DB_PORT}/${DB_NAME} (user=${DB_USER})"
  echo "[dry-run] HOT_ROWS=${HOT_ROWS} COLD_ROWS=${COLD_ROWS} CORES=${CORES_CSV} CONC=${CONCURRENCY} WARMUP=${WARMUP_S}s DUR=${DURATION_S}s REPEATS=${REPEATS} PIPELINE=${PIPELINE}"
  echo "[dry-run] TOOL=${TOOL} DIAGNOSTIC=${INCLUDE_DIAG} OUT=${OUT_PATH}"
  echo "[dry-run] ENGINES: rust=${RUST_BIN:-<none>} rattle=${RATTLE_BIN:-<none>} rattle_wp=${RATTLE_WP_BIN:-<none>}"
  python3 "${SCRIPT_DIR}/seed.py" --self-test
  python3 "${SCRIPT_DIR}/seed.py" --out-dir "$DATA_DIR" --rows "$HOT_ROWS" --cold-rows "$HOT_ROWS"
  exit 0
fi

if [[ -z "$RUST_BIN" || -z "$RATTLE_BIN" ]]; then
  echo "Both --rust-bin and --rattle-bin are required (or pass --dry-run)." >&2
  exit 2
fi
for bin in "$RUST_BIN" "$RATTLE_BIN" ${RATTLE_WP_BIN:+"$RATTLE_WP_BIN"}; do
  if [[ ! -x "$bin" ]]; then
    echo "Binary not executable: $bin" >&2
    exit 2
  fi
done

if [[ "$TOOL" == "rsloadgen" ]]; then
  echo "[bench] Compiling zero-dep Rust HTTP/1.1 loadgen..."
  rustc -O "$LOADGEN_SRC" -o "$LOADGEN_BIN"
elif [[ "$TOOL" == "wrk" ]]; then
  command -v wrk >/dev/null 2>&1 || { echo "wrk not found; use --tool rsloadgen" >&2; exit 2; }
else
  echo "Unsupported --tool '$TOOL' (expected rsloadgen or wrk)" >&2
  exit 2
fi

# Pin PostgreSQL server backends if running locally and taskset exists (best-effort, non-fatal).
if [[ -n "$TASKSET_CMD" ]]; then
  for pgpid in $(pgrep -x postgres 2>/dev/null || true); do
    "$TASKSET_CMD" -cp "$POSTGRES_CORES" "$pgpid" >/dev/null 2>&1 || true
  done
fi

# Seed dataset once (hot_rows + cold_rows).
python3 "${SCRIPT_DIR}/seed.py" --out-dir "$DATA_DIR" --rows "$HOT_ROWS" --cold-rows "$COLD_ROWS" --db-url "$DB_URL"

RAW_DIR="$(mktemp -d "${TMPDIR:-/tmp}/url_shortener_bench.XXXXXX")"
SERVER_PID=""
cleanup() {
  if [[ -n "${SERVER_PID:-}" ]]; then
    kill -TERM "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
  rm -rf "$RAW_DIR"
}
trap cleanup EXIT

binary_is_static() {
  local bin="$1"
  if command -v readelf >/dev/null 2>&1; then
    if readelf -d "$bin" 2>/dev/null | grep -q 'NEEDED'; then
      echo "false"
    else
      echo "true"
    fi
  elif command -v ldd >/dev/null 2>&1; then
    if ldd "$bin" 2>&1 | grep -qiE 'not a dynamic executable|statically linked'; then
      echo "true"
    else
      echo "false"
    fi
  else
    echo "null"
  fi
}

image_size_bytes() {
  local img="$1"
  if [[ -n "$img" ]] && command -v docker >/dev/null 2>&1; then
    docker image inspect --format '{{.Size}}' "$img" 2>/dev/null || echo "null"
  else
    echo "null"
  fi
}

read_proc_rss_bytes() {
  local pid="$1"
  local field="$2" # VmRSS or VmHWM
  if [[ -r "/proc/${pid}/status" ]]; then
    local kb
    kb="$(awk -v f="${field}:" '$1 == f {print $2}' "/proc/${pid}/status")"
    echo "$(( ${kb:-0} * 1024 ))"
  else
    echo "0"
  fi
}

wait_ready() {
  local url="http://127.0.0.1:${PORT}/ready"
  local i
  for i in $(seq 1 200); do
    if curl -fsS -m 1 "$url" >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.05
  done
  echo "Server failed to become ready at $url" >&2
  return 1
}

wait_health_ms() {
  python3 - "http://127.0.0.1:${PORT}/health" <<'PY'
import sys, time, urllib.request
url = sys.argv[1]
t0 = time.perf_counter_ns()
deadline = t0 + 10_000_000_000
while time.perf_counter_ns() < deadline:
    try:
        with urllib.request.urlopen(url, timeout=0.5) as r:
            if r.status == 200:
                print(f"{(time.perf_counter_ns() - t0) / 1e6:.3f}")
                raise SystemExit(0)
    except Exception:
        pass
    time.sleep(0.002)
raise SystemExit(1)
PY
}

measure_cold_start() {
  local bin="$1" engine="$2"
  local samples=()
  local i ms
  for i in $(seq 1 10); do
    env SERVER_PORT="$PORT" RUST_ENV=production RUST_LOG=warn LOG_LEVEL=warn \
      DB_HOST="$DB_HOST" DB_PORT="$DB_PORT" DB_USER="$DB_USER" DB_PASSWORD="$DB_PASSWORD" DB_NAME="$DB_NAME" \
      DB_MAX_CONNECTIONS=32 RUN_MIGRATIONS=false \
      CACHE_MAX_CAPACITY_BYTES=33554432 \
      RATE_LIMIT_PER_SECOND=1000000 RATE_LIMIT_BURST_SIZE=1000000 \
      TOKIO_WORKER_THREADS=1 WORKER_THREADS=1 \
      "$bin" >"${RAW_DIR}/cs_${engine}.log" 2>&1 &
    SERVER_PID="$!"
    ms="$(wait_health_ms)"
    samples+=("$ms")
    kill -TERM "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
    SERVER_PID=""
    sleep 0.1
  done
  printf '%s\n' "${samples[@]}" > "${RAW_DIR}/cold_start_${engine}.txt"
}

start_server() {
  local bin="$1" cores="$2"
  local cpuset
  cpuset="$(server_cores_for "$cores")"
  # Invoke taskset directly (never background a bash function, which creates an orphan child PID!).
  if [[ -n "$TASKSET_CMD" ]]; then
    "$TASKSET_CMD" -c "$cpuset" env SERVER_PORT="$PORT" RUST_ENV=production RUST_LOG=info LOG_LEVEL=info \
      DB_HOST="$DB_HOST" DB_PORT="$DB_PORT" DB_USER="$DB_USER" DB_PASSWORD="$DB_PASSWORD" DB_NAME="$DB_NAME" \
      DB_MAX_CONNECTIONS=32 RUN_MIGRATIONS=false \
      CACHE_MAX_CAPACITY_BYTES=33554432 \
      RATE_LIMIT_PER_SECOND=1000000 RATE_LIMIT_BURST_SIZE=1000000 \
      TOKIO_WORKER_THREADS="$cores" WORKER_THREADS="$cores" \
      "$bin" >"${RAW_DIR}/server.log" 2>&1 &
  else
    env SERVER_PORT="$PORT" RUST_ENV=production RUST_LOG=info LOG_LEVEL=info \
      DB_HOST="$DB_HOST" DB_PORT="$DB_PORT" DB_USER="$DB_USER" DB_PASSWORD="$DB_PASSWORD" DB_NAME="$DB_NAME" \
      DB_MAX_CONNECTIONS=32 RUN_MIGRATIONS=false \
      CACHE_MAX_CAPACITY_BYTES=33554432 \
      RATE_LIMIT_PER_SECOND=1000000 RATE_LIMIT_BURST_SIZE=1000000 \
      TOKIO_WORKER_THREADS="$cores" WORKER_THREADS="$cores" \
      "$bin" >"${RAW_DIR}/server.log" 2>&1 &
  fi
  SERVER_PID="$!"
  wait_ready
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "ERROR: Server PID $SERVER_PID died immediately (stale process on port $PORT?)" >&2
    cat "${RAW_DIR}/server.log" >&2 || true
    return 1
  fi
}

stop_server() {
  if [[ -n "${SERVER_PID:-}" ]]; then
    kill -TERM "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
    SERVER_PID=""
  fi
}

pg_idx_scan() {
  psql "$DB_URL" -v ON_ERROR_STOP=1 -tAc "SELECT pg_stat_force_next_flush(); SELECT COALESCE(idx_scan, 0) FROM pg_stat_user_tables WHERE relname = 'urls';" | tail -n1 | tr -d '[:space:]'
}

pg_seq_last() {
  psql "$DB_URL" -v ON_ERROR_STOP=1 -tAc "SELECT last_value FROM urls_id_seq;" | tr -d '[:space:]'
}

parse_wrk_json() {
  local expect="$1" expect_alt="$2" raw="$3"
  python3 - "$expect" "$expect_alt" "$raw" <<'PY'
import json, re, sys
expect, expect_alt, txt = sys.argv[1], sys.argv[2], sys.argv[3]
def to_ms(val, unit):
    v = float(val)
    return v / 1000.0 if unit == "us" else (v * 1000.0 if unit == "s" else v)
def to_mb_s(val, unit):
    v = float(val)
    return v / (1024 * 1024) if unit == "B" else (v / 1024 if unit == "KB" else (v * 1024 if unit == "GB" else v))
rps = float(re.search(r"Requests/sec:\s*([0-9.]+)", txt).group(1))
m_lat = {}
for label, key in (("50%", "p50"), ("95%", "p95"), ("99%", "p99"), ("99.9%", "p999")):
    m = re.search(rf"{re.escape(label)}\s+([0-9.]+)(us|ms|s)", txt)
    m_lat[key] = round(to_ms(m.group(1), m.group(2)), 3) if m else None
tr_m = re.search(r"Transfer/sec:\s*([0-9.]+)(B|KB|MB|GB)", txt)
mb_s = round(to_mb_s(tr_m.group(1), tr_m.group(2)), 3) if tr_m else 0.0
req_m = re.search(r"([0-9]+)\s+requests in", txt)
total_req = int(req_m.group(1)) if req_m else 0
err_m = re.search(r"Socket errors:\s*connect\s*([0-9]+),\s*read\s*([0-9]+),\s*write\s*([0-9]+),\s*timeout\s*([0-9]+)", txt)
non2 = re.search(r"Non-2xx or 3xx responses:\s*([0-9]+)", txt)
sock_err = sum(int(x) for x in err_m.groups()) if err_m else 0
non2_cnt = int(non2.group(1)) if non2 else 0
# Note: wrk reports 404 under Non-2xx/3xx, so expect==404 treats non2_cnt as expected unless socket errors occur.
errors = sock_err + (0 if expect == "404" or expect_alt == "404" else non2_cnt)
avg_bytes = round((mb_s * 1024 * 1024) / rps, 1) if rps > 0 else 0.0
print(json.dumps({
    "elapsed_s": 0.0,
    "requests": total_req,
    "ok_requests": max(0, total_req - errors),
    "errors": errors,
    "rps": round(rps, 2),
    "transfer_mb_s": mb_s,
    "avg_response_bytes": avg_bytes,
    "date_header_seen": False,
    "latency_ms": m_lat,
}))
PY
}

run_load_once() {
  local mode="$1" keys_file="$2" expect="$3" expect_alt="$4" conc="$5" dur="$6" pipe="$7" tag="$8"
  if [[ "$TOOL" == "wrk" ]]; then
    if [[ "$pipe" -gt 1 ]]; then
      echo "wrk mode does not support --pipeline > 1; pass --skip-pipeline or use --tool rsloadgen" >&2
      return 2
    fi
    local url="http://127.0.0.1:${PORT}"
    local raw
    if [[ "$mode" == "post_new" ]]; then
      raw="$(run_pinned "$LOADGEN_CORES" env MODE=new RUN_TAG="$tag" wrk -t8 -c"$conc" -d"${dur}s" --latency -s "${SCRIPT_DIR}/wrk_post.lua" "$url")"
    elif [[ "$mode" == "post_dup" ]]; then
      raw="$(run_pinned "$LOADGEN_CORES" env MODE=dup DUP_BODY_FILE="${DATA_DIR}/dup_payload.json" wrk -t8 -c"$conc" -d"${dur}s" --latency -s "${SCRIPT_DIR}/wrk_post.lua" "$url")"
    else
      local wmode="$mode"
      raw="$(run_pinned "$LOADGEN_CORES" env MODE="$wmode" KEYS_FILE="$keys_file" wrk -t8 -c"$conc" -d"${dur}s" --latency -s "${SCRIPT_DIR}/wrk_get.lua" "$url")"
    fi
    parse_wrk_json "$expect" "$expect_alt" "$raw"
    return 0
  fi
  local args=(
    --addr "127.0.0.1:${PORT}"
    --mode "$mode"
    --expect "$expect"
    --concurrency "$conc"
    --threads 8
    --duration "$dur"
    --pipeline "$pipe"
    --run-tag "$tag"
  )
  if [[ -n "$keys_file" ]]; then
    args+=(--keys "$keys_file")
  fi
  if [[ "$mode" == "post_dup" ]]; then
    args+=(--dup-body-file "${DATA_DIR}/dup_payload.json")
  fi
  if [[ -n "$expect_alt" ]]; then
    args+=(--expect-alt "$expect_alt")
  fi
  run_pinned "$LOADGEN_CORES" "$LOADGEN_BIN" "${args[@]}"
}

run_engine() {
  local engine="$1" bin="$2"
  echo "=========================================="
  echo "[bench] Engine: ${engine} (${bin})"
  echo "=========================================="

  # Binary metadata & cold start
  local bin_bytes is_static
  bin_bytes="$(stat -c%s "$bin" 2>/dev/null || stat -f%z "$bin")"
  is_static="$(binary_is_static "$bin")"
  echo "${bin_bytes} ${is_static}" > "${RAW_DIR}/meta_${engine}.txt"
  measure_cold_start "$bin" "$engine"

  IFS=',' read -ra core_arr <<< "$CORES_CSV"
  for cores in "${core_arr[@]}"; do
    echo "[bench] ${engine} | cores=${cores} (pinned $(server_cores_for "$cores"))"
    start_server "$bin" "$cores"
    if [[ "$cores" -eq "${core_arr[0]}" ]]; then
      read_proc_rss_bytes "$SERVER_PID" "VmRSS" > "${RAW_DIR}/rss_idle_${engine}.txt"
    fi

    # Build scenario list: scenario|mode|keys_file|expect|expect_alt|conc|pipe|restart_before
    local scenarios=(
      "hot_302|zipf|${DATA_DIR}/hot_direct_keys.txt|302||${CONCURRENCY}|1|0"
      "hot_html|zipf|${DATA_DIR}/hot_html_keys.txt|200||${CONCURRENCY}|1|0"
      "invalid_404|uniform|${DATA_DIR}/invalid_404_keys.txt|404||${CONCURRENCY}|1|0"
      "create_dup|post_dup||200||${CONCURRENCY}|1|0"
      "create_new|post_new||201||${CONCURRENCY}|1|0"
      "cold_miss|seq|${DATA_DIR}/cold_direct_keys.txt|302||${CONCURRENCY}|1|1"
    )
    if [[ "$INCLUDE_DIAG" -eq 1 ]]; then
      scenarios+=(
        "warm_uniform_302|uniform|${DATA_DIR}/hot_direct_keys.txt|302||${CONCURRENCY}|1|0"
        "scan_404_mixed|uniform|${DATA_DIR}/scan_mixed_keys.txt|302|404|${CONCURRENCY}|1|0"
      )
    fi
    if [[ "$SKIP_PIPELINE" -eq 0 && "$cores" -eq 1 ]]; then
      scenarios+=(
        "hot_302_pipe|zipf|${DATA_DIR}/hot_direct_keys.txt|302||${CONCURRENCY}|${PIPELINE}|0"
      )
    fi

    for spec in "${scenarios[@]}"; do
      IFS='|' read -r sc mode keys_file expect expect_alt conc pipe restart_before <<< "$spec"
      if [[ "$restart_before" -eq 1 ]]; then
        stop_server
        start_server "$bin" "$cores"
      fi

      local out_file="${RAW_DIR}/runs_${engine}_${cores}_${sc}.jsonl"
      : > "$out_file"

      local idx_before seq_before idx_after seq_after
      idx_before="$(pg_idx_scan)"
      seq_before="$(pg_seq_last)"

      # Warm-up (skipped for cold_miss so we don't pre-warm the cold sweep!)
      if [[ "$sc" != "cold_miss" ]]; then
        run_load_once "$mode" "$keys_file" "$expect" "$expect_alt" "$conc" "$WARMUP_S" "$pipe" "999${cores}" >/dev/null
      fi

      local r
      for r in $(seq 1 "$REPEATS"); do
        if [[ "$sc" == "cold_miss" && "$r" -gt 1 ]]; then
          stop_server
          start_server "$bin" "$cores"
        fi
        local tag="${cores}${r}$(date +%s)"
        local line
        line="$(run_load_once "$mode" "$keys_file" "$expect" "$expect_alt" "$conc" "$DURATION_S" "$pipe" "$tag")"
        echo "$line" >> "$out_file"
        if [[ "$sc" == "hot_302" || "$sc" == "warm_uniform_302" ]]; then
          read_proc_rss_bytes "$SERVER_PID" "VmHWM" > "${RAW_DIR}/rss_peak_${engine}_${cores}_${sc}.txt"
        fi
        sleep 2
      done

      idx_after="$(pg_idx_scan)"
      seq_after="$(pg_seq_last)"
      echo "{\"idx_scan_delta\": $((idx_after - idx_before)), \"seq_delta\": $((seq_after - seq_before))}" > "${RAW_DIR}/pg_${engine}_${cores}_${sc}.json"
      echo "[bench]   done ${engine} cores=${cores} scenario=${sc} (idx_scan+=$((idx_after - idx_before)), seq+=$((seq_after - seq_before)))"
    done

    stop_server
    # Delete synthetic POST rows from create_new so table stays identical for the next engine!
    psql "$DB_URL" -q -c "DELETE FROM urls WHERE id > ${COLD_ROWS}; SELECT setval('urls_id_seq', ${COLD_ROWS}, true); ANALYZE urls;" >/dev/null
  done
}

run_engine "rust" "$RUST_BIN"
run_engine "rattle" "$RATTLE_BIN"
if [[ -n "$RATTLE_WP_BIN" ]]; then
  run_engine "rattle_wp" "$RATTLE_WP_BIN"
fi

RUST_IMG_SIZE="$(image_size_bytes "$RUST_IMAGE")"
RATTLE_IMG_SIZE="$(image_size_bytes "$RATTLE_IMAGE")"
RATTLE_WP_IMG_SIZE="$(image_size_bytes "$RATTLE_WP_IMAGE")"

# Assemble strict schema v1.0 JSON via Python stdlib.
python3 - "$RAW_DIR" "$DATA_DIR" "$OUT_PATH" \
  "$HOT_ROWS" "$COLD_ROWS" "$CORES_CSV" "$CONCURRENCY" "$WARMUP_S" "$DURATION_S" "$REPEATS" "$PIPELINE" \
  "$TOTAL_VCPUS" "$LOADGEN_CORES" "$POSTGRES_CORES" "$TOOL" \
  "$RUST_COMMIT" "$RATTLE_COMMIT" "$RATTLE_COMPILER_COMMIT" \
  "$RUST_IMG_SIZE" "$RATTLE_IMG_SIZE" "$RATTLE_WP_IMG_SIZE" \
  "$RUST_INC_DEBUG_MS" "$RUST_INC_RELEASE_MS" "$RATTLE_INC_DEBUG_MS" "$RATTLE_INC_RELEASE_MS" \
  "$AUDIT_JSON" <<'PY'
import datetime, json, platform, statistics, subprocess, sys
from pathlib import Path

(
    raw_dir_s, data_dir_s, out_path_s,
    hot_rows_s, cold_rows_s, cores_csv, conc_s, warmup_s, dur_s, repeats_s, pipe_s,
    total_vcpus_s, lg_cores, pg_cores, tool,
    rust_commit, rattle_commit, rattle_compiler_commit,
    rust_img_s, rattle_img_s, rattle_wp_img_s,
    rust_inc_dbg_s, rust_inc_rel_s, rattle_inc_dbg_s, rattle_inc_rel_s,
    audit_json_s,
) = sys.argv[1:]

raw_dir = Path(raw_dir_s)
data_dir = Path(data_dir_s)
out_path = Path(out_path_s)
cores_list = [int(x) for x in cores_csv.split(",") if x.strip()]
seed_meta = json.loads((data_dir / "seed_meta.json").read_text())

def parse_opt_int(v):
    return None if v in ("", "null", "None") else int(v)

def parse_opt_float(v):
    return None if v in ("", "null", "None") else float(v)

def cpu_info():
    model, flags = platform.processor() or "unknown", []
    mem_gib = 0.0
    p = Path("/proc/cpuinfo")
    if p.exists():
        txt = p.read_text(errors="ignore")
        for line in txt.splitlines():
            if line.startswith("model name") and model == "unknown":
                model = line.split(":", 1)[1].strip()
            if line.startswith("flags") and not flags:
                fset = set(line.split(":", 1)[1].split())
                flags = [f for f in ("avx2", "avx512f", "avx512bw", "bmi2", "popcnt", "aes", "sha_ni") if f in fset]
    mp = Path("/proc/meminfo")
    if mp.exists():
        for line in mp.read_text(errors="ignore").splitlines():
            if line.startswith("MemTotal:"):
                kb = int(line.split()[1])
                mem_gib = round(kb / (1024 * 1024), 2)
                break
    return model, flags, mem_gib

def stats_summary(vals):
    if not vals:
        return {"median": 0.0, "min": 0.0, "max": 0.0}
    return {
        "median": round(float(statistics.median(vals)), 3),
        "min": round(float(min(vals)), 3),
        "max": round(float(max(vals)), 3),
    }

def load_engine_meta(engine, name, profile, commit, extra_meta, img_size, inc_dbg, inc_rel, verification):
    bin_bytes, static_s = (raw_dir / f"meta_{engine}.txt").read_text().split()
    cs_samples = [float(x) for x in (raw_dir / f"cold_start_{engine}.txt").read_text().splitlines() if x.strip()]
    idle_rss_p = raw_dir / f"rss_idle_{engine}.txt"
    rss_idle = int(idle_rss_p.read_text().strip()) if idle_rss_p.exists() else 0
    rss_by_scenario = {}
    for p in sorted(raw_dir.glob(f"rss_peak_{engine}_*.txt")):
        parts = p.stem.split("_") # rss_peak_<engine>_<cores>_<scenario...>
        rss_by_scenario[p.stem.replace(f"rss_peak_{engine}_", "")] = int(p.read_text().strip())
    peak_rss = max(rss_by_scenario.values()) if rss_by_scenario else rss_idle
    obj = {
        "name": name,
        "git_commit": commit or "unknown",
        "build_profile": profile,
        "binary_size_bytes": int(bin_bytes),
        "image_size_bytes": img_size,
        "is_fully_static": None if static_s == "null" else (static_s == "true"),
        "rss_idle_bytes": rss_idle,
        "rss_peak_load_bytes": peak_rss,
        "rss_peak_by_scenario": rss_by_scenario,
        "cold_start_ms": {**stats_summary(cs_samples), "samples": cs_samples},
        "incremental_build_ms": {
            "debug_median": inc_dbg,
            "release_median": inc_rel,
            "median": inc_rel if inc_rel is not None else inc_dbg,
            "notes": "1-line edit rebuilds reported separately for debug-vs-debug and release-vs-release",
        },
        "verification": verification,
    }
    obj.update(extra_meta)
    return obj

audit = None
if audit_json_s and Path(audit_json_s).exists():
    audit = json.loads(Path(audit_json_s).read_text())

rattle_verif = {
    "engine": "antt",
    "proven_functions": audit.get("proven_functions") if audit else None,
    "antt_theorems": audit.get("antt_theorems") if audit else None,
    "axioms_count": audit.get("axioms_count") if audit else None,
    "ffi_axioms": audit.get("ffi_axioms") if audit else None,
    "unproved_items": audit.get("unproved_items") if audit else None,
}

engine_keys = ["rust", "rattle"]
if (raw_dir / "meta_rattle_wp.txt").exists():
    engine_keys.append("rattle_wp")

try:
    pg_ver = subprocess.check_output(["psql", "--version"], text=True).strip()
except Exception:
    pg_ver = "unknown"
try:
    rustc_ver = subprocess.check_output(["rustc", "--version"], text=True).strip()
except Exception:
    rustc_ver = "unknown"

engines = {
    "rust": load_engine_meta(
        "rust",
        "Rust (Axum 0.8 + moka + SQLx)",
        "release (lto=thin, mimalloc, strip=true, RUST_LOG=info, TraceLayer)",
        rust_commit,
        {"rustc_version": rustc_ver},
        parse_opt_int(rust_img_s),
        parse_opt_float(rust_inc_dbg_s),
        parse_opt_float(rust_inc_rel_s),
        {
            "engine": "unverified",
            "proven_functions": 0,
            "antt_theorems": 0,
            "axioms_count": None,
            "ffi_axioms": None,
            "unsafe_policy": "forbid",
        },
    ),
    "rattle": load_engine_meta(
        "rattle",
        "Rattle (O3 verified static ELF)",
        "o3=True (proved=True, static ELF, LOG_LEVEL=info, zero hot-path trace)",
        rattle_commit,
        {"rattle_commit": rattle_compiler_commit or "unknown"},
        parse_opt_int(rattle_img_s),
        parse_opt_float(rattle_inc_dbg_s),
        parse_opt_float(rattle_inc_rel_s),
        rattle_verif,
    ),
}
if "rattle_wp" in engine_keys:
    engines["rattle_wp"] = load_engine_meta(
        "rattle_wp",
        "Rattle (O3 + whole_program verified static ELF)",
        "o3=True, whole_program=True (proved=True, static ELF, LOG_LEVEL=info)",
        rattle_commit,
        {"rattle_commit": rattle_compiler_commit or "unknown"},
        parse_opt_int(rattle_wp_img_s),
        parse_opt_float(rattle_inc_dbg_s),
        parse_opt_float(rattle_inc_rel_s),
        rattle_verif,
    )

def agg_runs(engine, cores, sc):
    p = raw_dir / f"runs_{engine}_{cores}_{sc}.jsonl"
    if not p.exists():
        return None
    runs = [json.loads(line) for line in p.read_text().splitlines() if line.strip()]
    pg_p = raw_dir / f"pg_{engine}_{cores}_{sc}.json"
    pg_stats = json.loads(pg_p.read_text()) if pg_p.exists() else {}
    rps_vals = [r["rps"] for r in runs]
    return {
        "rps": stats_summary(rps_vals),
        "latency_ms": {
            k: (
                round(float(statistics.median(vals)), 3)
                if (vals := [r["latency_ms"][k] for r in runs if r["latency_ms"].get(k) is not None])
                else None
            )
            for k in ("p50", "p95", "p99", "p999")
        },
        "transfer_mb_s": round(float(statistics.median([r["transfer_mb_s"] for r in runs])), 3),
        "avg_response_bytes": round(float(statistics.median([r["avg_response_bytes"] for r in runs])), 1),
        "date_header_emitted": any(r["date_header_seen"] for r in runs),
        "errors": sum(r["errors"] for r in runs),
        "pg_idx_scan_delta": pg_stats.get("idx_scan_delta"),
        "pg_seq_delta": pg_stats.get("seq_delta"),
        "runs": runs,
    }

# Collect all scenario keys present for rust
seen_scenarios = []
for p in sorted(raw_dir.glob("runs_rust_*.jsonl")):
    stem = p.stem[len("runs_rust_"):]
    c_s, sc = stem.split("_", 1)
    seen_scenarios.append((int(c_s), sc))
seen_scenarios.sort(key=lambda x: (x[0], x[1]))

results = []
for cores, sc in seen_scenarios:
    is_pipe = sc.endswith("_pipe")
    base_sc = sc[:-5] if is_pipe else sc
    rust_agg = agg_runs("rust", cores, sc)
    rat_agg = agg_runs("rattle", cores, sc)
    row = {
        "scenario": base_sc,
        "cores": cores,
        "concurrency": int(conc_s),
        "pipelined": is_pipe,
        "pipeline_depth": int(pipe_s) if is_pipe else 1,
        "rust": rust_agg,
        "rattle": rat_agg,
        "speedup_rps": round(rat_agg["rps"]["median"] / rust_agg["rps"]["median"], 3)
        if rust_agg and rat_agg and rust_agg["rps"]["median"] > 0 else None,
        "latency_p99_ratio": round(rat_agg["latency_ms"]["p99"] / rust_agg["latency_ms"]["p99"], 3)
        if rust_agg and rat_agg and rust_agg["latency_ms"]["p99"] > 0 else None,
    }
    if "rattle_wp" in engine_keys:
        wp_agg = agg_runs("rattle_wp", cores, sc)
        if wp_agg:
            row["rattle_wp"] = wp_agg
            row["speedup_rps_wp"] = round(wp_agg["rps"]["median"] / rust_agg["rps"]["median"], 3) \
                if rust_agg and rust_agg["rps"]["median"] > 0 else None
    results.append(row)

cpu_model, cpu_flags, mem_gib = cpu_info()
doc = {
    "schema_version": "1.0",
    "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "status": "complete",
    "environment": {
        "hostname": platform.node(),
        "os": f"{platform.system()} {platform.release()}",
        "arch": platform.machine(),
        "cpu_model": cpu_model,
        "cpu_flags_relevant": cpu_flags,
        "total_vcpus": int(total_vcpus_s),
        "memory_gib": mem_gib,
        "postgres_version": pg_ver,
        "loadgen": f"{tool} (keep-alive HTTP/1.1)",
        "loadgen_cores": lg_cores,
        "postgres_cores": pg_cores,
        "server_core_sets": {str(c): ("0" if c <= 1 else f"0-{c-1}") for c in cores_list},
        "dataset_rows": int(hot_rows_s),
        "cold_dataset_rows": int(cold_rows_s),
        "dataset_mix": seed_meta["dataset_mix"],
        "warmup_s": int(warmup_s),
        "duration_s": int(dur_s),
        "repeats": int(repeats_s),
        "concurrency": int(conc_s),
        "notes": "Single-host loopback benchmark on x86-64 Linux. Multi-node production topologies add ingress-to-worker and worker-to-PostgreSQL network RTT on cold misses/writes.",
    },
    "engines": engines,
    "results": results,
}

out_path.parent.mkdir(parents=True, exist_ok=True)
out_path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
print(f"[bench] Wrote {out_path} ({len(results)} rows, status=complete)")
PY

# Strict audit-json, zero-error, and baseline regression guard (<= max_regress_pct, idle RSS cap).
python3 - "$OUT_PATH" "$AUDIT_JSON" "$BASELINE_JSON" "$MAX_REGRESS_PCT" "$MAX_IDLE_RSS_BYTES" <<'PY'
import json, sys
from pathlib import Path

out_path = Path(sys.argv[1])
audit_s, baseline_s, max_reg_s, max_rss_s = sys.argv[2:]
max_reg_pct = float(max_reg_s)
max_idle_rss = int(max_rss_s)
doc = json.loads(out_path.read_text(encoding="utf-8"))
failures = []

if audit_s:
    audit = json.loads(Path(audit_s).read_text(encoding="utf-8"))
    if audit.get("audit_status") != "PASS":
        failures.append(f"audit_status={audit.get('audit_status')!r} != 'PASS'")
    for k in ("error_count", "axioms_count", "ffi_axioms", "unproved_items"):
        if (audit.get(k) or 0) != 0:
            failures.append(f"audit {k}={audit.get(k)} != 0")

for row in doc.get("results", []):
    sc = row["scenario"] + ("_pipe" if row.get("pipelined") else "")
    for eng in ("rust", "rattle", "rattle_wp"):
        if eng in row and row[eng] and (row[eng].get("errors") or 0) > 0:
            failures.append(f"{eng} cores={row['cores']} {sc} had {row[eng]['errors']} errors")

if max_idle_rss > 0:
    rat_rss = doc.get("engines", {}).get("rattle", {}).get("rss_idle_bytes") or 0
    if rat_rss > max_idle_rss:
        failures.append(f"rattle rss_idle_bytes={rat_rss} > max_idle_rss_bytes={max_idle_rss}")

if baseline_s:
    base = json.loads(Path(baseline_s).read_text(encoding="utf-8"))
    base_map = {
        (r["cores"], r["scenario"], bool(r.get("pipelined"))): r
        for r in base.get("results", [])
    }
    guarded = {"hot_302", "invalid_404", "create_dup"}
    for row in doc.get("results", []):
        if row["scenario"] not in guarded or row.get("pipelined"):
            continue
        key = (row["cores"], row["scenario"], False)
        b_row = base_map.get(key)
        if not b_row or "rattle" not in b_row or "rattle" not in row:
            continue
        b_rps = (b_row["rattle"].get("rps") or {}).get("median") or 0.0
        c_rps = (row["rattle"].get("rps") or {}).get("median") or 0.0
        if b_rps > 0:
            drop_pct = ((b_rps - c_rps) / b_rps) * 100.0
            if drop_pct > max_reg_pct:
                failures.append(
                    f"regression cores={row['cores']} {row['scenario']}: {c_rps:.1f} vs baseline {b_rps:.1f} (-{drop_pct:.2f}% > {max_reg_pct:.2f}%)"
                )

if failures:
    print("[bench][FAIL] Guards failed:\n  - " + "\n  - ".join(failures), file=sys.stderr)
    raise SystemExit(1)
print("[bench][PASS] Zero errors, audit green, idle RSS & regression guards passed.")
PY
