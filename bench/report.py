#!/usr/bin/env python3
"""Generate bench/REPORT.md and bench/chart_data.json from bench/results.json.

Never fabricates numbers: if `status != "complete"` or metrics are null/missing, emits
explicit `TBD` markers cleanly so downstream charts and READMEs stay 100% honest.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def fmt_int(v: int | float | None) -> str:
    if v is None:
        return "TBD"
    return f"{int(round(v)):,}"


def fmt_bytes(b: int | None) -> str:
    if b is None:
        return "TBD"
    if b >= 1024 * 1024:
        return f"{b / (1024 * 1024):.2f} MiB ({b:,} B)"
    if b >= 1024:
        return f"{b / 1024:.1f} KiB ({b:,} B)"
    return f"{b:,} B"


def fmt_ms(v: float | None) -> str:
    if v is None:
        return "TBD"
    return f"{v:.3f} ms"


def fmt_rps_cell(block: dict | None) -> str:
    if not block:
        return "—"
    r = block["rps"]
    return f"{r['median']:,.0f} ({r['min']:,.0f}–{r['max']:,.0f})"


def fmt_ratio(v: float | None) -> str:
    if v is None:
        return "—"
    return f"{v:.2f}×"


def inject_audit(doc: dict, audit_path: Path | None) -> None:
    if not audit_path or not audit_path.exists():
        return
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    for key in ("rattle", "rattle_wp"):
        if key in doc.get("engines", {}):
            doc["engines"][key]["verification"] = {
                "engine": audit.get("engine", "antt"),
                "proven_functions": audit.get("proven_functions"),
                "antt_theorems": audit.get("antt_theorems"),
                "axioms_count": audit.get("axioms_count"),
                "ffi_axioms": audit.get("ffi_axioms"),
                "unproved_items": audit.get("unproved_items"),
            }


def render_markdown(doc: dict) -> str:
    env = doc.get("environment", {})
    engines = doc.get("engines", {})
    results = doc.get("results", [])
    has_wp = "rattle_wp" in engines

    lines: list[str] = [
        "# Rust vs Rattle Benchmark Report",
        "",
        f"- **Status:** `{doc.get('status', 'unknown')}`",
        f"- **Generated:** `{doc.get('generated_at', 'unknown')}`",
        f"- **CPU / OS:** {env.get('cpu_model', 'TBD')} ({env.get('arch', 'TBD')}, {env.get('os', 'TBD')}, flags: `{', '.join(env.get('cpu_flags_relevant', []))}`)",
        f"- **Memory / PG:** {env.get('memory_gib', 'TBD')} GiB · {env.get('postgres_version', 'TBD')}",
        f"- **Core Isolation (`taskset`):** server `{env.get('server_core_sets')}` · loadgen `{env.get('loadgen_cores')}` · postgres `{env.get('postgres_cores')}`",
        f"- **Protocol:** {env.get('loadgen', 'TBD')} · c={env.get('concurrency')} · warm-up {env.get('warmup_s')} s · {env.get('repeats')}×{env.get('duration_s')} s (headline = median, range = min–max)",
        f"- **Dataset:** {fmt_int(env.get('dataset_rows'))} hot rows (cold sweep table: {fmt_int(env.get('cold_dataset_rows'))} rows; mix: `{json.dumps(env.get('dataset_mix', {}))}`)",
        "",
    ]

    if doc.get("status") != "complete" or not results:
        lines.append("> **AWAITING REAL BENCHMARKS:** No completed `bench/results.json` rows yet. Do not publish placeholder figures.")
        return "\n".join(lines) + "\n"

    # Throughput table
    lines.extend([
        "## Throughput & Tail Latency",
        "",
        "Each cell shows `median RPS (min–max)`. Separate rows distinguish `o3` vs `o3 + whole_program` and pipelined vs non-pipelined runs.",
        "",
    ])
    header = "| Scenario | Cores | Pipe | Rust RPS | Rattle (`o3`) RPS | Ratio | Rust p50 / p99 | Rattle p50 / p99 | Resp Bytes (Rust / Rattle) | Date? (R / Rat) |"
    sep = "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|"
    if has_wp:
        header = "| Scenario | Cores | Pipe | Rust RPS | Rattle (`o3`) RPS | Rattle (`o3+wp`) RPS | Ratio (`o3` / `wp`) | Rust p99 | Rattle p99 | WP p99 | Resp Bytes (R/Rat) |"
        sep = "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"
    lines.extend([header, sep])

    for row in results:
        ru = row.get("rust")
        ra = row.get("rattle")
        wp = row.get("rattle_wp")
        pipe_s = f"{row.get('pipeline_depth', 1)}×" if row.get("pipelined") else "1×"
        ru_b = f"{ru.get('avg_response_bytes', 0):.0f}" if ru else "—"
        ra_b = f"{ra.get('avg_response_bytes', 0):.0f}" if ra else "—"
        if has_wp:
            lines.append(
                f"| `{row['scenario']}` | {row['cores']} | {pipe_s} | {fmt_rps_cell(ru)} | {fmt_rps_cell(ra)} | {fmt_rps_cell(wp)} "
                f"| {fmt_ratio(row.get('speedup_rps'))} / {fmt_ratio(row.get('speedup_rps_wp'))} "
                f"| {fmt_ms(ru['latency_ms']['p99']) if ru else '—'} "
                f"| {fmt_ms(ra['latency_ms']['p99']) if ra else '—'} "
                f"| {fmt_ms(wp['latency_ms']['p99']) if wp else '—'} "
                f"| {ru_b} / {ra_b} |"
            )
        else:
            ru_date = "yes" if (ru and ru.get("date_header_emitted")) else "no"
            ra_date = "yes" if (ra and ra.get("date_header_emitted")) else "no"
            lines.append(
                f"| `{row['scenario']}` | {row['cores']} | {pipe_s} | {fmt_rps_cell(ru)} | {fmt_rps_cell(ra)} | {fmt_ratio(row.get('speedup_rps'))} "
                f"| {ru['latency_ms']['p50']:.3f} / {ru['latency_ms']['p99']:.3f} ms "
                f"| {ra['latency_ms']['p50']:.3f} / {ra['latency_ms']['p99']:.3f} ms "
                f"| {ru_b} / {ra_b} | {ru_date} / {ra_date} |"
            )

    # Systems & verification table
    lines.extend([
        "",
        "## Systems & Formal Verification Metrics",
        "",
        "| Metric | Rust | Rattle (`o3`) |" + (" Rattle (`o3+wp`) |" if has_wp else ""),
        "|---|---:|---:|" + ("---:|" if has_wp else ""),
    ])
    eng_order = ["rust", "rattle"] + (["rattle_wp"] if has_wp else [])

    def sys_row(label: str, fn) -> str:
        return f"| {label} | " + " | ".join(fn(engines[k]) for k in eng_order) + " |"

    lines.extend([
        sys_row("Binary size", lambda e: fmt_bytes(e.get("binary_size_bytes"))),
        sys_row("Fully static ELF?", lambda e: str(e.get("is_fully_static"))),
        sys_row("OCI image size", lambda e: fmt_bytes(e.get("image_size_bytes"))),
        sys_row("RSS (idle)", lambda e: fmt_bytes(e.get("rss_idle_bytes"))),
        sys_row("RSS (peak load)", lambda e: fmt_bytes(e.get("rss_peak_load_bytes"))),
        sys_row("Cold start to `/health` 200", lambda e: f"{e['cold_start_ms']['median']:.2f} ms ({e['cold_start_ms']['min']:.2f}–{e['cold_start_ms']['max']:.2f})"),
        sys_row("1-line rebuild (debug)", lambda e: fmt_ms(e.get("incremental_build_ms", {}).get("debug_median"))),
        sys_row("1-line rebuild (release)", lambda e: fmt_ms(e.get("incremental_build_ms", {}).get("release_median"))),
        sys_row("Proven functions / AnTT theorems", lambda e: f"{fmt_int(e['verification'].get('proven_functions'))} / {fmt_int(e['verification'].get('antt_theorems'))}"),
        sys_row("Axioms (total / FFI)", lambda e: f"{fmt_int(e['verification'].get('axioms_count'))} / {fmt_int(e['verification'].get('ffi_axioms'))}"),
    ])

    # DB integrity & error checks
    err_items = [
        f"`{r['scenario']}@{r['cores']}c`: rust={r['rust']['errors']}, rattle={r['rattle']['errors']}"
        for r in results
        if r.get("rust") and r.get("rattle") and (r["rust"]["errors"] > 0 or r["rattle"]["errors"] > 0)
    ]
    lines.extend([
        "",
        "## Fairness, Error & DB Integrity Disclosures",
        "",
        "- **Errors:** " + (", ".join(err_items) if err_items else "0 across all measured scenarios."),
        "- **PG `idx_scan` on `invalid_404` & `urls_id_seq` delta on `create_dup`:**",
    ])
    for r in results:
        if r["scenario"] in ("invalid_404", "create_dup", "cold_miss", "scan_404_mixed"):
            ru, ra = r.get("rust") or {}, r.get("rattle") or {}
            lines.append(
                f"  - `{r['scenario']}` ({r['cores']}c): rust(idx+={ru.get('pg_idx_scan_delta')}, seq+={ru.get('pg_seq_delta')}) · "
                f"rattle(idx+={ra.get('pg_idx_scan_delta')}, seq+={ra.get('pg_seq_delta')})"
            )

    lines.extend([
        "",
        "- **Logging / middleware parity:** Rust baseline runs as-shipped (`RUST_LOG=info`, `TraceLayer`); Rattle runs `LOG_LEVEL=info` with zero hot-path redirect logging.",
        "- **Response bytes & `Date:` header:** Exact `avg_response_bytes` and `date_header_emitted` flags are shown above per scenario.",
        "- **Cache memory model:** Rust uses `moka` TinyLFU L1 (32 MiB). Rattle uses a 2-tier hybrid: per-worker direct-mapped `WorkerCache` L0 (1,024 `Found`-only slots, ~48 KiB/worker, 5 s refresh bound) + shared 128-shard `#[repr(align(128))]` L1 `LinkCache` (32 MiB global cap, 16 KiB shard headers).",
        f"- **Production network caveat:** {env.get('notes', '')}",
        "",
    ])
    return "\n".join(lines)


def build_chart_data(doc: dict) -> dict:
    """Flat normalized JSON consumable directly by helium-09's render_benchmarks.py."""
    return {
        "schema_version": doc.get("schema_version", "1.0"),
        "status": doc.get("status", "pending"),
        "generated_at": doc.get("generated_at"),
        "cpu_model": doc.get("environment", {}).get("cpu_model"),
        "arch": doc.get("environment", {}).get("arch"),
        "series": [
            {
                "id": f"{r['scenario']}_{r['cores']}c" + ("_pipe" if r.get("pipelined") else ""),
                "scenario": r["scenario"],
                "cores": r["cores"],
                "pipelined": bool(r.get("pipelined")),
                "rust_rps": r["rust"]["rps"]["median"] if r.get("rust") else None,
                "rattle_rps": r["rattle"]["rps"]["median"] if r.get("rattle") else None,
                "rattle_wp_rps": r["rattle_wp"]["rps"]["median"] if r.get("rattle_wp") else None,
                "rust_p50_ms": r["rust"]["latency_ms"]["p50"] if r.get("rust") else None,
                "rattle_p50_ms": r["rattle"]["latency_ms"]["p50"] if r.get("rattle") else None,
                "rust_p99_ms": r["rust"]["latency_ms"]["p99"] if r.get("rust") else None,
                "rattle_p99_ms": r["rattle"]["latency_ms"]["p99"] if r.get("rattle") else None,
                "rust_resp_bytes": r["rust"]["avg_response_bytes"] if r.get("rust") else None,
                "rattle_resp_bytes": r["rattle"]["avg_response_bytes"] if r.get("rattle") else None,
                "speedup_rps": r.get("speedup_rps"),
            }
            for r in doc.get("results", [])
        ],
        "systems": {
            k: {
                "binary_size_bytes": e.get("binary_size_bytes"),
                "image_size_bytes": e.get("image_size_bytes"),
                "rss_idle_bytes": e.get("rss_idle_bytes"),
                "rss_peak_load_bytes": e.get("rss_peak_load_bytes"),
                "cold_start_ms": e.get("cold_start_ms", {}).get("median"),
                "incremental_debug_ms": e.get("incremental_build_ms", {}).get("debug_median"),
                "incremental_release_ms": e.get("incremental_build_ms", {}).get("release_median"),
                "is_fully_static": e.get("is_fully_static"),
                "verification": e.get("verification"),
            }
            for k, e in doc.get("engines", {}).items()
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Render REPORT.md and chart_data.json from bench/results.json")
    parser.add_argument("--results", default="bench/results.json")
    parser.add_argument("--audit-json", default=None, help="Optional tests/audit_proofs.py --json-out file")
    parser.add_argument("--report-out", default="bench/REPORT.md")
    parser.add_argument("--chart-out", default="bench/chart_data.json")
    args = parser.parse_args()

    res_path = Path(args.results)
    if not res_path.exists():
        raise SystemExit(f"Results file not found: {res_path}")
    doc = json.loads(res_path.read_text(encoding="utf-8"))
    if args.audit_json:
        inject_audit(doc, Path(args.audit_json))
        res_path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

    Path(args.report_out).write_text(render_markdown(doc), encoding="utf-8")
    Path(args.chart_out).write_text(json.dumps(build_chart_data(doc), indent=2) + "\n", encoding="utf-8")
    print(f"[report.py] Wrote {args.report_out} and {args.chart_out}")


if __name__ == "__main__":
    main()
