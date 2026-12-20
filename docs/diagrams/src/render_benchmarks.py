#!/usr/bin/env python3
"""Data-driven benchmark chart generator for rattle-short.

Reads bench/results.json (schema v1.0 from helium-08-bench-k3s).
NEVER emits placeholder or fabricated numbers: when bench/results.json is
absent or status != "complete", writes clean TBD cards clearly labeled
"AWAITING REAL BENCHMARKS".

Usage:
  python3 docs/diagrams/src/render_benchmarks.py [--input bench/results.json]
"""
from __future__ import annotations
import argparse
import html
import json
import os
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[3]
OUT_DIR = ROOT / "docs" / "diagrams"
CHROME_PATH = os.environ.get("CHROME_PATH")
SANS = "'Asta Sans', 'Inter', -apple-system, BlinkMacSystemFont, 'Apple SD Gothic Neo', 'Segoe UI', sans-serif"
MONO = "'Geist Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace"

SCENARIO_LABELS = {
    "hot_302": "Hot 302",
    "hot_html": "Hot HTML",
    "cold_miss": "Cold Miss",
    "invalid_404": "Invalid 404",
    "create_new": "POST New",
    "create_dup": "POST Dup",
}


def palette(theme: str) -> dict:
    if theme == "light":
        return {
            "paper": "#f9fafb",
            "node_bg": "#ffffff",
            "ink": "#19191a",
            "muted": "#475569",
            "rule": "rgba(25,25,26,0.12)",
            "grid": "rgba(25,25,26,0.08)",
            "axis": "rgba(25,25,26,0.28)",
            "accent": "#4a5deb",
            "accent_fill": "rgba(74,93,235,0.82)",
            "accent_tint": "rgba(74,93,235,0.08)",
            "accent_border": "rgba(74,93,235,0.45)",
            "slate": "#64748b",
            "slate_fill": "rgba(100,116,139,0.52)",
            "frame_border": "#d8d8dd",
        }
    return {
        "paper": "#19191a",
        "node_bg": "#1e1e21",
        "ink": "#f9fafb",
        "muted": "#d8d8dd",
        "rule": "rgba(249,250,251,0.12)",
        "grid": "rgba(249,250,251,0.08)",
        "axis": "rgba(249,250,251,0.26)",
        "accent": "#7e8cf1",
        "accent_fill": "rgba(126,140,241,0.88)",
        "accent_tint": "rgba(126,140,241,0.11)",
        "accent_border": "rgba(126,140,241,0.48)",
        "slate": "#94a3b8",
        "slate_fill": "rgba(148,163,184,0.42)",
        "frame_border": "rgba(249,250,251,0.14)",
    }


def fmt_rps(val: float) -> str:
    if val >= 1_000_000:
        return f"{val / 1_000_000:.2f}M"
    if val >= 1_000:
        return f"{val / 1_000:.1f}k"
    return f"{val:.0f}"


def fmt_bytes(b: int | None) -> str:
    if b is None:
        return "—"
    if b >= 1024 * 1024:
        return f"{b / (1024 * 1024):.1f} MiB"
    if b >= 1024:
        return f"{b / 1024:.0f} KiB"
    return f"{b} B"


def build_pending_svg(theme: str, reason: str) -> str:
    p = palette(theme)
    slug = f"bench-tbd-{theme}"
    w, h = 1120, 440
    esc_reason = html.escape(reason)
    scenarios = ["hot_302", "hot_html", "cold_miss", "invalid_404", "create_new", "create_dup"]
    slots = ""
    bw = 148
    gap = 20
    start_x = 64
    for i, sc in enumerate(scenarios):
        x = start_x + i * (bw + gap)
        slots += f"""  <rect x="{x}" y="196" width="{bw}" height="108" rx="6" fill="{p['node_bg']}" stroke="{p['rule']}" stroke-width="1" stroke-dasharray="4,4"/>
  <text x="{x + bw/2}" y="236" text-anchor="middle" fill="{p['ink']}" font-size="12" font-weight="600" font-family="{SANS}">{SCENARIO_LABELS[sc]}</text>
  <text x="{x + bw/2}" y="256" text-anchor="middle" fill="{p['muted']}" font-size="9" font-family="{MONO}">1c · 4c · 8c</text>
  <text x="{x + bw/2}" y="278" text-anchor="middle" fill="{p['accent']}" font-size="9" font-weight="600" font-family="{MONO}" letter-spacing="0.10em">PENDING</text>
"""
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" aria-labelledby="{slug}-title {slug}-desc">
  <title id="{slug}-title">Rust vs Rattle Benchmark Chart (Pending Real Data)</title>
  <desc id="{slug}-desc">Placeholder chart intentionally displaying zero numeric values until real x86-64 benchmark results land in bench/results.json.</desc>
  <defs>
    <clipPath id="{slug}-clip"><rect x="0.5" y="0.5" width="{w-1}" height="{h-1}" rx="10"/></clipPath>
  </defs>
  <g clip-path="url(#{slug}-clip)">
    <rect width="{w}" height="{h}" fill="{p['paper']}"/>
    <text x="28" y="29" fill="{p['accent']}" font-size="9" font-weight="600" font-family="{MONO}" letter-spacing="0.16em">BENCHMARKS · X86-64 AVX2 · SCHEMA V1.0</text>
    <text x="28" y="52" fill="{p['ink']}" font-size="20" font-weight="700" font-family="{SANS}" letter-spacing="-0.02em">Rust (Axum 0.8) vs. Rattle (Verified O3)</text>
    <text x="28" y="68" fill="{p['muted']}" font-size="11" font-family="{SANS}">No placeholder or estimated numbers are ever published here — awaiting measured bench/results.json.</text>
    <line x1="0" y1="76" x2="{w}" y2="76" stroke="{p['rule']}" stroke-width="1"/>

    <rect x="64" y="108" width="992" height="58" rx="6" fill="{p['accent_tint']}" stroke="{p['accent_border']}" stroke-width="1"/>
    <text x="560" y="133" text-anchor="middle" fill="{p['accent']}" font-size="11" font-weight="700" font-family="{MONO}" letter-spacing="0.10em">AWAITING REAL BENCHMARKS — ZERO PLACEHOLDER NUMBERS</text>
    <text x="560" y="151" text-anchor="middle" fill="{p['muted']}" font-size="9.5" font-family="{MONO}">{esc_reason} · Regenerate with: python3 docs/diagrams/src/render_benchmarks.py</text>

{slots}

    <text x="560" y="346" text-anchor="middle" fill="{p['muted']}" font-size="10" font-family="{MONO}">Fairness contract: disjoint taskset CPUs · PG 15 (10,000 seeded rows) · 3×15 s runs · Date header parity · median [min, max]</text>

    <line x1="0" y1="384" x2="{w}" y2="384" stroke="{p['rule']}" stroke-width="1"/>
    <rect x="28" y="405" width="12" height="12" rx="2" fill="{p['slate_fill']}" stroke="{p['slate']}" stroke-width="1"/>
    <text x="48" y="415" fill="{p['muted']}" font-size="9.5" font-family="{MONO}">Rust baseline (Axum 0.8 + moka)</text>
    <rect x="284" y="405" width="12" height="12" rx="2" fill="{p['accent_fill']}" stroke="{p['accent']}" stroke-width="1"/>
    <text x="304" y="415" fill="{p['muted']}" font-size="9.5" font-family="{MONO}">Rattle verified (self-hosted O3)</text>
    <text x="1092" y="415" text-anchor="end" fill="{p['muted']}" font-size="9" font-family="{MONO}">Source: bench/results.json</text>
  </g>
  <rect x="0.5" y="0.5" width="{w-1}" height="{h-1}" rx="10" fill="none" stroke="{p['frame_border']}" stroke-width="1"/>
</svg>
"""


def nice_ceil(val: float) -> float:
    if val <= 0:
        return 1.0
    exp = 10 ** int(len(str(int(val))) - 1)
    for mult in (1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        if mult * exp >= val * 1.12:
            return mult * exp
    return 10 * exp


def build_chart_svg(theme: str, data: dict) -> str:
    p = palette(theme)
    slug = f"bench-{theme}"
    w, h = 1120, 560

    rows_all = [r for r in data.get("results", []) if not r.get("pipelined", False)]
    if not rows_all:
        rows_all = data.get("results", [])
    # Pick 1-core primary sweep for headline throughput chart (fallback to lowest available core count)
    cores_available = sorted({int(r.get("cores", 1)) for r in rows_all})
    target_cores = 1 if 1 in cores_available else (cores_available[0] if cores_available else 1)
    rows = [r for r in rows_all if int(r.get("cores", 1)) == target_cores]

    order = ["hot_302", "hot_html", "cold_miss", "invalid_404", "create_new", "create_dup"]
    rows.sort(key=lambda r: order.index(r["scenario"]) if r.get("scenario") in order else 99)
    rows = rows[:6]

    has_wp = any(r.get("rattle_wp", {}).get("rps", {}).get("median") for r in rows)
    max_rps = max(
        max(
            float(r.get("rust", {}).get("rps", {}).get("median", 0.0)),
            float(r.get("rattle", {}).get("rps", {}).get("median", 0.0)),
            float(r.get("rattle_wp", {}).get("rps", {}).get("median", 0.0) if has_wp else 0.0),
        )
        for r in rows
    ) if rows else 1.0
    y_ceil = nice_ceil(max_rps)

    env = data.get("environment", {})
    cpu = html.escape(str(env.get("cpu_model", "x86-64 Linux")))
    dataset = env.get("dataset_rows", "—")
    conc = env.get("concurrency", "—")

    # Plot bounds
    px0, px1 = 96, 1076
    py0, py1 = 128, 396
    ph = py1 - py0
    pw = px1 - px0

    grid_svg = ""
    for i in range(5):
        frac = i / 4
        yv = py1 - frac * ph
        val = frac * y_ceil
        stroke = p["axis"] if i == 0 else p["grid"]
        sw = 1.0 if i == 0 else 0.8
        grid_svg += f'  <line x1="{px0}" y1="{yv:.1f}" x2="{px1}" y2="{yv:.1f}" stroke="{stroke}" stroke-width="{sw}"/>\n'
        grid_svg += f'  <text x="{px0 - 10}" y="{yv + 3.5:.1f}" text-anchor="end" fill="{p["muted"]}" font-size="9" font-family="{MONO}">{fmt_rps(val)}</text>\n'

    bars_svg = ""
    n = max(len(rows), 1)
    slot_w = pw / n
    series_count = 3 if has_wp else 2
    bar_w = min(36 if has_wp else 46, slot_w * (0.24 if has_wp else 0.30))
    bar_gap = 6 if has_wp else 8
    total_gw = series_count * bar_w + (series_count - 1) * bar_gap
    wp_fill = "#15803d" if theme == "light" else "#4ade80"
    for i, r in enumerate(rows):
        sc = r.get("scenario", f"s{i}")
        lbl = html.escape(SCENARIO_LABELS.get(sc, sc))
        rust_rps = float(r.get("rust", {}).get("rps", {}).get("median", 0.0))
        rat_rps = float(r.get("rattle", {}).get("rps", {}).get("median", 0.0))
        wp_rps = float(r.get("rattle_wp", {}).get("rps", {}).get("median", 0.0)) if has_wp else 0.0
        rust_p99 = r.get("rust", {}).get("latency_ms", {}).get("p99")
        rat_p99 = r.get("rattle", {}).get("latency_ms", {}).get("p99")
        speedup = r.get("speedup_rps")
        if speedup is None and rust_rps > 0:
            speedup = rat_rps / rust_rps

        cx = px0 + (i + 0.5) * slot_w
        rx = cx - total_gw / 2
        tx = rx + bar_w + bar_gap
        rh = (rust_rps / y_ceil) * ph
        th = (rat_rps / y_ceil) * ph
        ry = py1 - rh
        ty = py1 - th

        bars_svg += f"""  <rect x="{rx:.1f}" y="{ry:.1f}" width="{bar_w:.1f}" height="{rh:.1f}" rx="3" fill="{p['slate_fill']}" stroke="{p['slate']}" stroke-width="1"/>
  <text x="{rx + bar_w/2:.1f}" y="{ry - 7:.1f}" text-anchor="middle" fill="{p['muted']}" font-size="8" font-family="{MONO}">{fmt_rps(rust_rps)}</text>
  <rect x="{tx:.1f}" y="{ty:.1f}" width="{bar_w:.1f}" height="{th:.1f}" rx="3" fill="{p['accent_fill']}" stroke="{p['accent']}" stroke-width="1"/>
  <text x="{tx + bar_w/2:.1f}" y="{ty - 7:.1f}" text-anchor="middle" fill="{p['accent']}" font-size="8" font-weight="600" font-family="{MONO}">{fmt_rps(rat_rps)}</text>
"""
        if has_wp:
            wx = tx + bar_w + bar_gap
            wh = (wp_rps / y_ceil) * ph
            wy = py1 - wh
            bars_svg += f"""  <rect x="{wx:.1f}" y="{wy:.1f}" width="{bar_w:.1f}" height="{wh:.1f}" rx="3" fill="{wp_fill}" fill-opacity="0.78" stroke="{wp_fill}" stroke-width="1"/>
  <text x="{wx + bar_w/2:.1f}" y="{wy - 7:.1f}" text-anchor="middle" fill="{wp_fill}" font-size="8" font-weight="600" font-family="{MONO}">{fmt_rps(wp_rps)}</text>
"""
        bars_svg += f'  <text x="{cx:.1f}" y="{py1 + 20}" text-anchor="middle" fill="{p["ink"]}" font-size="11.5" font-weight="600" font-family="{SANS}">{lbl}</text>\n'
        if speedup is not None:
            bars_svg += f'  <text x="{cx:.1f}" y="{py1 + 35}" text-anchor="middle" fill="{p["accent"]}" font-size="9" font-weight="600" font-family="{MONO}">{speedup:.2f}×</text>\n'
        if rust_p99 is not None and rat_p99 is not None:
            bars_svg += f'  <text x="{cx:.1f}" y="{py1 + 49}" text-anchor="middle" fill="{p["muted"]}" font-size="8" font-family="{MONO}">p99 {rust_p99:.2f}→{rat_p99:.2f}ms</text>\n'

    # Footprint summary strip from engines
    rust_e = data.get("engines", {}).get("rust", {})
    rat_e = data.get("engines", {}).get("rattle", {})
    strip_items = [
        ("BINARY SIZE", f"{fmt_bytes(rust_e.get('binary_size_bytes'))} → {fmt_bytes(rat_e.get('binary_size_bytes'))}"),
        ("IDLE RSS", f"{fmt_bytes(rust_e.get('rss_idle_bytes'))} → {fmt_bytes(rat_e.get('rss_idle_bytes'))}"),
        ("IMAGE SIZE", f"{fmt_bytes(rust_e.get('image_size_bytes'))} → {fmt_bytes(rat_e.get('image_size_bytes'))}"),
        ("FFI AXIOMS", f"unverified → {rat_e.get('verification', {}).get('ffi_axioms', '—')}"),
    ]
    strip_svg = ""
    sw_box = 240
    sgap = 16
    sx0 = 56
    for i, (k, v) in enumerate(strip_items):
        sx = sx0 + i * (sw_box + sgap)
        strip_svg += f"""  <rect x="{sx}" y="460" width="{sw_box}" height="42" rx="5" fill="{p['node_bg']}" stroke="{p['rule']}" stroke-width="0.9"/>
  <text x="{sx + 14}" y="476" fill="{p['muted']}" font-size="7.5" font-weight="600" font-family="{MONO}" letter-spacing="0.12em">{k}</text>
  <text x="{sx + 14}" y="493" fill="{p['ink']}" font-size="11" font-weight="600" font-family="{MONO}">{html.escape(str(v))}</text>
"""

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" aria-labelledby="{slug}-title {slug}-desc">
  <title id="{slug}-title">Rust vs Rattle Throughput Benchmark ({target_cores} Core)</title>
  <desc id="{slug}-desc">Grouped bar chart comparing median requests per second and p99 latency between Rust Axum 0.8 and verified Rattle O3 across six URL shortener scenarios on {cpu}.</desc>
  <defs>
    <clipPath id="{slug}-clip"><rect x="0.5" y="0.5" width="{w-1}" height="{h-1}" rx="10"/></clipPath>
  </defs>
  <g clip-path="url(#{slug}-clip)">
    <rect width="{w}" height="{h}" fill="{p['paper']}"/>
    <text x="28" y="29" fill="{p['accent']}" font-size="9" font-weight="600" font-family="{MONO}" letter-spacing="0.16em">BENCHMARKS · {target_cores}-CORE MEDIAN RPS · C={conc} · {dataset} ROWS</text>
    <text x="28" y="52" fill="{p['ink']}" font-size="20" font-weight="700" font-family="{SANS}" letter-spacing="-0.02em">Rust (Axum 0.8) vs. Rattle (Verified O3)</text>
    <text x="28" y="68" fill="{p['muted']}" font-size="11" font-family="{SANS}">{cpu} · disjoint taskset CPUs · PostgreSQL 15 · real measured bench/results.json</text>
    <line x1="0" y1="76" x2="{w}" y2="76" stroke="{p['rule']}" stroke-width="1"/>

    <text x="28" y="262" transform="rotate(-90 28 262)" text-anchor="middle" fill="{p['muted']}" font-size="8.5" font-weight="600" font-family="{MONO}" letter-spacing="0.12em">REQUESTS / SEC (MEDIAN)</text>
    <line x1="{px0}" y1="{py0}" x2="{px0}" y2="{py1}" stroke="{p['axis']}" stroke-width="1"/>
{grid_svg}
{bars_svg}
{strip_svg}

    <line x1="0" y1="516" x2="{w}" y2="516" stroke="{p['rule']}" stroke-width="1"/>
    <rect x="28" y="534" width="12" height="12" rx="2" fill="{p['slate_fill']}" stroke="{p['slate']}" stroke-width="1"/>
    <text x="48" y="544" fill="{p['muted']}" font-size="9.5" font-family="{MONO}">Rust baseline (Axum 0.8 + moka)</text>
    <rect x="284" y="534" width="12" height="12" rx="2" fill="{p['accent_fill']}" stroke="{p['accent']}" stroke-width="1"/>
    <text x="304" y="544" fill="{p['muted']}" font-size="9.5" font-family="{MONO}">Rattle o3</text>
    {f'<rect x="392" y="534" width="12" height="12" rx="2" fill="{wp_fill}" fill-opacity="0.78" stroke="{wp_fill}" stroke-width="1"/><text x="412" y="544" fill="{p["muted"]}" font-size="9.5" font-family="{MONO}">Rattle o3 + whole_program</text>' if has_wp else ''}
    <text x="1092" y="544" text-anchor="end" fill="{p['muted']}" font-size="9" font-family="{MONO}">Source: bench/results.json ({html.escape(str(data.get('generated_at', '')))})</text>
  </g>
  <rect x="0.5" y="0.5" width="{w-1}" height="{h-1}" rx="10" fill="none" stroke="{p['frame_border']}" stroke-width="1"/>
</svg>
"""


def render_png(svg_path: Path, png_path: Path, w: int, h: int, bg: str) -> None:
    html_doc = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>
    *{{margin:0;padding:0;}} html,body{{width:{w}px;height:{h}px;background:{bg};overflow:hidden;}}
    svg{{display:block;width:{w}px;height:{h}px;}}
    </style></head><body>{svg_path.read_text(encoding='utf-8')}</body></html>"""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(**({"executable_path": CHROME_PATH} if CHROME_PATH else {}))
        page = browser.new_page(viewport={"width": w, "height": h}, device_scale_factor=2)
        page.set_content(html_doc)
        page.wait_for_timeout(150)
        page.screenshot(path=str(png_path), full_page=False)
        browser.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default=str(ROOT / "bench" / "results.json"))
    args = ap.parse_args()
    in_path = Path(args.input)

    data = None
    reason = "bench/results.json not generated yet"
    if in_path.exists():
        loaded = json.loads(in_path.read_text(encoding="utf-8"))
        if loaded.get("status") == "complete" and loaded.get("results"):
            data = loaded
        else:
            reason = f"bench/results.json status={loaded.get('status')!r}"

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for theme in ("light", "dark"):
        if data is None:
            svg_text, w, h = build_pending_svg(theme, reason), 1120, 440
        else:
            svg_text, w, h = build_chart_svg(theme, data), 1120, 560
        svg_path = OUT_DIR / f"benchmarks-{theme}.svg"
        png_path = OUT_DIR / f"benchmarks-{theme}.png"
        svg_path.write_text(svg_text, encoding="utf-8")
        render_png(svg_path, png_path, w, h, palette(theme)["paper"])
        mode = "REAL DATA" if data else "PENDING (0 fake numbers)"
        print(f"Wrote {svg_path.name} + {png_path.name} [{mode}]")


if __name__ == "__main__":
    main()
