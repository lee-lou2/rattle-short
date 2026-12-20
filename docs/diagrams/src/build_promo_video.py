#!/usr/bin/env python3
"""Render Linear-style launch promo video (assets/launch.mp4) and preview (assets/demo.gif).

Hybrid Path B per muse-media/references/linear-launch-video.md:
  - Background plate: Muse Video 2.0 optical cobalt routing motion (bg-motion.mp4, ping-pong looped to 14s)
  - Foreground motion graphics: deterministic 24fps HTML/SVG/CSS overlay rendered via Playwright Chromium
  - Audio: subtle synthesized 128 BPM minimal sub-bass pulse + tactile cut ticks, mastered to -14 LUFS
  - Data integrity: reads bench/results.json; NEVER renders fake/placeholder benchmark numbers!
"""
from __future__ import annotations
import argparse
import json
import math
import os
import shutil
import struct
import subprocess
import tempfile
import wave
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[3]
CHROME_PATH = os.environ.get("CHROME_PATH")
OUT_MP4 = ROOT / "assets" / "launch.mp4"
OUT_GIF = ROOT / "assets" / "demo.gif"

FPS = 24
DURATION = 14.0
TOTAL_FRAMES = int(FPS * DURATION)  # 336 frames
WIDTH, HEIGHT = 1280, 720


def load_bench(path: Path) -> dict | None:
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("status") == "complete" and data.get("results"):
            return data
    return None


def make_overlay_html(bench_data: dict | None) -> str:
    if bench_data:
        rows = [r for r in bench_data["results"] if not r.get("pipelined", False) and int(r.get("cores", 1)) == 1]
        if not rows:
            rows = bench_data["results"][:4]
        hot = next((r for r in rows if r["scenario"] == "hot_302"), rows[0])
        cold = next((r for r in rows if r["scenario"] == "cold_miss"), None)
        rust_hot = float(hot["rust"]["rps"]["median"])
        rat_hot = float(hot["rattle"]["rps"]["median"])
        max_v = max(rust_hot, rat_hot, 1.0)
        speedup = hot.get("speedup_rps") or (rat_hot / max(rust_hot, 1.0))
        bench_json = json.dumps({
            "real": True,
            "label": "1-CORE HOT 302 · MEDIAN RPS",
            "rust_rps": f"{rust_hot/1000:.1f}k" if rust_hot >= 1000 else f"{rust_hot:.0f}",
            "rattle_rps": f"{rat_hot/1000:.1f}k" if rat_hot >= 1000 else f"{rat_hot:.0f}",
            "rust_pct": round(rust_hot / max_v * 100, 1),
            "rattle_pct": round(rat_hot / max_v * 100, 1),
            "speedup": f"{speedup:.2f}×",
            "cold_note": (
                f"Cold miss p99: {cold['rust']['latency_ms']['p99']:.2f}ms → {cold['rattle']['latency_ms']['p99']:.2f}ms"
                if cold else ""
            ),
            "cpu": bench_data.get("environment", {}).get("cpu_model", "x86-64 Linux"),
        })
    else:
        bench_json = json.dumps({"real": False})

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Geist+Mono:wght@400;500;600&family=Inter:wght@400;500;600;700;800&display=swap">
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: {WIDTH}px;
    height: {HEIGHT}px;
    overflow: hidden;
    background: transparent;
    font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
    color: #f9fafb;
    -webkit-font-smoothing: antialiased;
  }}
  .stage {{
    position: relative;
    width: {WIDTH}px;
    height: {HEIGHT}px;
    background: radial-gradient(ellipse 80% 70% at 50% 48%, rgba(8,9,10,0.18) 0%, rgba(8,9,10,0.72) 100%);
  }}
  .grid {{
    position: absolute; inset: 0;
    background-image:
      linear-gradient(to right, rgba(255,255,255,0.03) 1px, transparent 1px),
      linear-gradient(to bottom, rgba(255,255,255,0.03) 1px, transparent 1px);
    background-size: 64px 64px;
    mask-image: radial-gradient(ellipse 85% 80% at 50% 50%, black 30%, transparent 100%);
  }}
  .frame-border {{
    position: absolute; inset: 22px;
    border: 1px solid rgba(255,255,255,0.08);
    border-radius: 12px;
    pointer-events: none;
  }}
  .topbar {{
    position: absolute; top: 38px; left: 48px; right: 48px;
    display: flex; justify-content: space-between; align-items: center;
    font-family: 'Geist Mono', ui-monospace, monospace;
    font-size: 11px; letter-spacing: 0.16em; text-transform: uppercase;
    color: rgba(216,216,221,0.58);
  }}
  .topbar .accent {{ color: #8b98ff; }}
  .progress-track {{
    position: absolute; bottom: 0; left: 0; right: 0; height: 3px;
    background: rgba(255,255,255,0.06);
  }}
  .progress-fill {{
    height: 100%; width: 0%;
    background: linear-gradient(90deg, #4a5deb, #7e8cf1);
    box-shadow: 0 0 12px rgba(126,140,241,0.8);
  }}
  .scene {{
    position: absolute; inset: 0;
    display: flex; flex-direction: column;
    align-items: center; justify-content: center;
    opacity: 0;
    pointer-events: none;
  }}
  /* Scene 1: Hero Hook (visible sharp at t=0.0!) */
  .brand-row {{
    display: flex; align-items: center; gap: 26px; margin-bottom: 24px;
  }}
  .icon-box {{
    width: 96px; height: 96px; border-radius: 24px;
    background: linear-gradient(145deg, #6f80ff 0%, #4a5deb 60%, #3948c6 100%);
    box-shadow: 0 0 56px rgba(94,111,247,0.50), inset 0 1.5px 0 rgba(255,255,255,0.34);
    display: flex; align-items: center; justify-content: center;
  }}
  .wordmark {{
    font-size: 96px; font-weight: 800; letter-spacing: -0.052em; line-height: 1;
  }}
  .hero-sub {{
    font-size: 28px; font-weight: 400; color: rgba(216,216,221,0.82);
    letter-spacing: -0.02em; margin-bottom: 30px;
  }}
  .hero-sub strong {{ color: #fff; font-weight: 650; }}
  .pill-row {{ display: flex; gap: 12px; }}
  .pill {{
    font-family: 'Geist Mono', ui-monospace, monospace;
    font-size: 12px; letter-spacing: 0.10em; text-transform: uppercase;
    padding: 8px 16px; border-radius: 999px;
    background: rgba(14,15,20,0.78);
    border: 1px solid rgba(255,255,255,0.14);
    color: rgba(249,250,251,0.88);
  }}
  .pill.ac {{
    background: rgba(74,93,235,0.20);
    border-color: rgba(126,140,241,0.58);
    color: #c2caff;
  }}

  /* Scene 2: Before -> After Hot-Path Collapse */
  .s2-wrap {{ width: 1080px; }}
  .eyebrow {{
    font-family: 'Geist Mono', ui-monospace, monospace;
    font-size: 12px; font-weight: 600; letter-spacing: 0.18em;
    color: #8b98ff; text-transform: uppercase; margin-bottom: 10px;
  }}
  .h2 {{
    font-size: 46px; font-weight: 800; letter-spacing: -0.04em; margin-bottom: 34px;
  }}
  .lane {{
    border-radius: 12px; padding: 20px 24px; margin-bottom: 20px;
    background: rgba(14,15,20,0.76);
    border: 1px solid rgba(255,255,255,0.10);
  }}
  .lane.rattle {{
    background: rgba(74,93,235,0.12);
    border-color: rgba(126,140,241,0.50);
    box-shadow: 0 0 40px rgba(74,93,235,0.16);
  }}
  .lane-head {{
    display: flex; justify-content: space-between; margin-bottom: 14px;
    font-family: 'Geist Mono', ui-monospace, monospace; font-size: 11px;
    letter-spacing: 0.12em; text-transform: uppercase; color: rgba(216,216,221,0.65);
  }}
  .lane.rattle .lane-head {{ color: #b7c0ff; }}
  .chips {{ display: flex; gap: 10px; align-items: center; }}
  .chip {{
    flex: 1; text-align: center; padding: 14px 6px; border-radius: 8px;
    background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.12);
    font-size: 13px; font-weight: 600;
  }}
  .chip small {{
    display: block; margin-top: 4px; font-family: 'Geist Mono', ui-monospace, monospace;
    font-size: 10px; font-weight: 400; color: rgba(216,216,221,0.55);
  }}
  .chip.rt {{
    background: rgba(25,25,30,0.85); border-color: rgba(126,140,241,0.45);
    padding: 18px 10px; font-size: 16px;
  }}
  .chip.rt.focal {{
    background: rgba(74,93,235,0.28); border-color: #7e8cf1;
    box-shadow: 0 0 24px rgba(126,140,241,0.32);
  }}
  .arrow-sm {{ color: rgba(216,216,221,0.4); font-family: 'Geist Mono', monospace; font-size: 13px; }}
  .arrow-ac {{ color: #7e8cf1; font-family: 'Geist Mono', monospace; font-size: 16px; font-weight: 700; }}
  .s2-foot {{
    margin-top: 16px; font-family: 'Geist Mono', ui-monospace, monospace;
    font-size: 16px; color: #b7c0ff; letter-spacing: 0.02em; text-align: right;
  }}

  /* Scene 3: 5 AnTT Theorems Lock-In */
  .s3-wrap {{ width: 1020px; }}
  .proof-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 14px; margin-bottom: 26px; }}
  .pcard {{
    display: flex; align-items: center; gap: 16px;
    padding: 18px 22px; border-radius: 10px;
    background: rgba(14,15,20,0.82); border: 1px solid rgba(255,255,255,0.12);
  }}
  .pcard.wide {{ grid-column: 1 / -1; }}
  .pcheck {{
    width: 30px; height: 30px; border-radius: 8px;
    background: rgba(74,222,128,0.16); border: 1px solid rgba(74,222,128,0.55);
    color: #4ade80; display: flex; align-items: center; justify-content: center;
    font-weight: 800; font-size: 15px; flex-shrink: 0;
  }}
  .pname {{ font-size: 19px; font-weight: 700; letter-spacing: -0.02em; }}
  .psub {{
    font-family: 'Geist Mono', ui-monospace, monospace;
    font-size: 12px; color: rgba(216,216,221,0.68); margin-top: 2px;
  }}
  .pcard.bug {{
    border-color: rgba(126,140,241,0.55); background: rgba(74,93,235,0.14);
  }}
  .pcard.bug .psub {{ color: #c2caff; }}
  .s3-bar {{
    padding: 16px 24px; border-radius: 10px;
    background: rgba(74,93,235,0.20); border: 1px solid rgba(126,140,241,0.55);
    display: flex; justify-content: space-between; align-items: center;
    font-family: 'Geist Mono', ui-monospace, monospace; font-size: 15px; font-weight: 600;
  }}
  .s3-bar .green {{ color: #4ade80; }}

  /* Scene 4: Benchmark Slot */
  .s4-wrap {{ width: 980px; }}
  .bench-card {{
    padding: 36px 40px; border-radius: 14px;
    background: rgba(14,15,20,0.84); border: 1px solid rgba(255,255,255,0.12);
  }}
  .bar-row {{ margin-bottom: 24px; }}
  .bar-meta {{
    display: flex; justify-content: space-between; margin-bottom: 10px;
    font-family: 'Geist Mono', ui-monospace, monospace; font-size: 14px;
  }}
  .bar-track {{
    height: 36px; border-radius: 6px; background: rgba(255,255,255,0.06); overflow: hidden;
  }}
  .bar-fill {{ height: 100%; border-radius: 6px; width: 0%; }}
  .bar-fill.rust {{ background: #64748b; }}
  .bar-fill.rattle {{ background: linear-gradient(90deg, #4a5deb, #7e8cf1); box-shadow: 0 0 24px rgba(126,140,241,0.45); }}
  .big-speed {{
    font-size: 54px; font-weight: 800; letter-spacing: -0.04em; color: #8b98ff;
  }}
  .tbd-grid {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; margin-top: 22px; }}
  .tbd-cell {{
    padding: 16px; border-radius: 8px;
    border: 1px dashed rgba(255,255,255,0.20); background: rgba(255,255,255,0.025);
    text-align: center;
  }}
  .tbd-cell strong {{ display: block; font-size: 15px; margin-bottom: 4px; }}
  .tbd-cell span {{ font-family: 'Geist Mono', monospace; font-size: 11px; color: #8b98ff; }}

  /* Scene 5: Outro CTA */
  .cta-url {{
    font-family: 'Geist Mono', ui-monospace, monospace;
    font-size: 22px; font-weight: 600; color: #c2caff;
    padding: 12px 26px; border-radius: 999px;
    background: rgba(74,93,235,0.18); border: 1px solid rgba(126,140,241,0.52);
    margin: 18px 0 14px;
  }}
  .cta-repo {{
    font-family: 'Geist Mono', ui-monospace, monospace;
    font-size: 16px; color: rgba(249,250,251,0.82); margin-bottom: 18px;
  }}
  .cta-note {{
    font-size: 13px; color: rgba(216,216,221,0.55);
  }}
</style>
</head>
<body>
  <div class="stage">
    <div class="grid"></div>
    <div class="frame-border"></div>
    <div class="topbar">
      <span>RATTLE · ANTT · X86-64 ELF</span>
      <span class="accent" id="top-step">01 / INTRO</span>
    </div>

    <!-- SCENE 1: HERO HOOK (sharp & fully visible at t=0.0s!) -->
    <div class="scene" id="s1" style="opacity:1">
      <div class="brand-row">
        <div class="icon-box">
          <svg width="56" height="56" viewBox="0 0 68 68" fill="none">
            <path d="M17 15V53" stroke="#08090a" stroke-width="7.4" stroke-linecap="round"/>
            <path d="M17 34H49" stroke="#08090a" stroke-width="7.4" stroke-linecap="round"/>
            <path d="M37 20L51 34L37 48" stroke="#08090a" stroke-width="7.4" stroke-linecap="round" stroke-linejoin="round"/>
          </svg>
        </div>
        <div class="wordmark">rattle-short</div>
      </div>
      <div class="hero-sub">Formally verified URL shortener — down to <strong>x86-64 bytes</strong>.</div>
      <div class="pill-row">
        <span class="pill ac">0 FFI AXIOMS</span>
        <span class="pill">EPOLL · REUSEPORT</span>
        <span class="pill">PURE-RATTLE PG V3</span>
        <span class="pill" style="text-transform:none">u.lou2.kr</span>
      </div>
    </div>

    <!-- SCENE 2: BEFORE -> AFTER -->
    <div class="scene" id="s2">
      <div class="s2-wrap">
        <div class="eyebrow">HOT PATH · GET /&#123;short_key&#125;</div>
        <div class="h2">7 middleware layers → 4 verified layers.</div>
        <div class="lane" id="s2-rust">
          <div class="lane-head"><span>Rust Baseline · Axum 0.8 + Tokio + moka</span><span>allocs + Arc xadd</span></div>
          <div class="chips">
            <div class="chip">Tokio<small>queue</small></div><span class="arrow-sm">→</span>
            <div class="chip">Hyper<small>parse</small></div><span class="arrow-sm">→</span>
            <div class="chip">Tower<small>spans</small></div><span class="arrow-sm">→</span>
            <div class="chip">Axum<small>UTF-8</small></div><span class="arrow-sm">→</span>
            <div class="chip">moka<small>Arc</small></div><span class="arrow-sm">→</span>
            <div class="chip">Headers<small>clone</small></div><span class="arrow-sm">→</span>
            <div class="chip">Writev<small>flush</small></div>
          </div>
        </div>
        <div class="lane rattle" id="s2-rattle">
          <div class="lane-head"><span>Rattle Verified · Direct epoll</span><span>0 heap alloc · 0 Arc xadd</span></div>
          <div class="chips">
            <div class="chip rt">epoll + accept4<small>SO_REUSEPORT slab</small></div><span class="arrow-ac">→</span>
            <div class="chip rt">Zero-Copy Parser<small>smuggling-free</small></div><span class="arrow-ac">→</span>
            <div class="chip rt focal">Base62 + L0/L1<small>LUT · 128-shard wire</small></div><span class="arrow-ac">→</span>
            <div class="chip rt focal">send_message()<small>MSG_NOSIGNAL · 1s Date</small></div>
          </div>
        </div>
        <div class="s2-foot" id="s2-foot">1s-cached Date header parity · zero glibc</div>
      </div>
    </div>

    <!-- SCENE 3: PROOF CHAIN -->
    <div class="scene" id="s3">
      <div class="s3-wrap">
        <div class="eyebrow">ANTT FORMAL PROOFS</div>
        <div class="h2">Verified contracts — caught a real Rust bug.</div>
        <div class="proof-grid">
          <div class="pcard bug" id="p0"><div class="pcheck">✓</div><div><div class="pname">Base62 Bijectivity</div><div class="psub">Caught Rust id=3844 Legacy "A100Z" bug</div></div></div>
          <div class="pcard" id="p1"><div class="pcheck">✓</div><div><div class="pname">Zero-CRLF / XSS URLs</div><div class="psub">HTML escape + SHA-256 CSP</div></div></div>
          <div class="pcard" id="p2"><div class="pcheck">✓</div><div><div class="pname">SSRF Global-IP Guard</div><div class="psub">21+ IPv4/IPv6 ranges blocked</div></div></div>
          <div class="pcard" id="p3"><div class="pcheck">✓</div><div><div class="pname">GCRA Overflow-Free</div><div class="psub">Monotonic rate + IPv6 /64 bucket</div></div></div>
          <div class="pcard wide" id="p4"><div class="pcheck">✓</div><div><div class="pname">HTTP/1.1 Parser Bounds &amp; Smuggling Rejection</div><div class="psub">Zero OOB · Content-Length vs Transfer-Encoding blocked · nosniff proven</div></div></div>
        </div>
        <div class="s3-bar" id="pbar">
          <span>Verified self-hosted O3 backend → x86-64 ELF</span>
          <span class="green">0 FFI AXIOMS · 0 HOLES</span>
        </div>
      </div>
    </div>

    <!-- SCENE 4: BENCHMARK -->
    <div class="scene" id="s4">
      <div class="s4-wrap">
        <div class="eyebrow" id="b-eye">APPLES-TO-APPLES · X86-64 AVX2</div>
        <div class="h2" id="b-title">Head-to-head vs. Axum 0.8.</div>
        <div class="bench-card" id="b-card"></div>
      </div>
    </div>

    <!-- SCENE 5: CTA -->
    <div class="scene" id="s5">
      <div class="icon-box" style="margin-bottom:22px;width:82px;height:82px;border-radius:20px;">
        <svg width="48" height="48" viewBox="0 0 68 68" fill="none">
          <path d="M17 15V53" stroke="#08090a" stroke-width="7.4" stroke-linecap="round"/>
          <path d="M17 34H49" stroke="#08090a" stroke-width="7.4" stroke-linecap="round"/>
          <path d="M37 20L51 34L37 48" stroke="#08090a" stroke-width="7.4" stroke-linecap="round" stroke-linejoin="round"/>
        </svg>
      </div>
      <div class="wordmark" style="font-size:74px;">rattle-short</div>
      <div class="cta-url">https://u.lou2.kr</div>
      <div class="cta-repo">github.com/lee-lou2/rattle-short</div>
      <div class="cta-note">Experimental Rattle preview · Honest TCB &amp; reproducible bench/ included</div>
    </div>

    <div class="progress-track"><div class="progress-fill" id="prog"></div></div>
  </div>

<script>
const BENCH = {bench_json};
const bCard = document.getElementById('b-card');
if (BENCH.real) {{
  document.getElementById('b-eye').textContent = BENCH.label + ' · ' + BENCH.cpu;
  bCard.innerHTML = `
    <div class="bar-row">
      <div class="bar-meta"><span>Rust (Axum 0.8 + moka)</span><span>${{BENCH.rust_rps}} RPS</span></div>
      <div class="bar-track"><div class="bar-fill rust" id="bar-rust"></div></div>
    </div>
    <div class="bar-row">
      <div class="bar-meta"><span style="color:#b7c0ff;font-weight:600">Rattle (verified self-hosted O3)</span><span style="color:#8b98ff;font-weight:700">${{BENCH.rattle_rps}} RPS</span></div>
      <div class="bar-track"><div class="bar-fill rattle" id="bar-rat"></div></div>
    </div>
    <div style="display:flex;justify-content:space-between;align-items:baseline;margin-top:16px">
      <span class="big-speed">${{BENCH.speedup}}</span>
      <span style="font-family:'Geist Mono',monospace;font-size:14px;color:rgba(216,216,221,0.72)">${{BENCH.cold_note}}</span>
    </div>
  `;
}} else {{
  document.getElementById('b-eye').textContent = 'DRAFT PREVIEW · ZERO PLACEHOLDER NUMBERS';
  document.getElementById('b-title').textContent = 'Awaiting real bench/results.json.';
  bCard.innerHTML = `
    <div style="font-family:'Geist Mono',monospace;font-size:14px;color:#b7c0ff;letter-spacing:0.06em;text-align:center;">
      FINAL CUT POPULATES AUTOMATICALLY FROM MEASURED EPYC AVX2 RUNS
    </div>
    <div class="tbd-grid">
      <div class="tbd-cell"><strong>Hot 302</strong><span>PENDING</span></div>
      <div class="tbd-cell"><strong>Hot HTML</strong><span>PENDING</span></div>
      <div class="tbd-cell"><strong>Cold Miss</strong><span>PENDING</span></div>
      <div class="tbd-cell"><strong>Invalid 404</strong><span>PENDING</span></div>
      <div class="tbd-cell"><strong>POST New</strong><span>PENDING</span></div>
      <div class="tbd-cell"><strong>POST Dup</strong><span>PENDING</span></div>
    </div>
  `;
}}

function clamp(v, lo, hi) {{ return Math.max(lo, Math.min(hi, v)); }}
function easeOutCubic(x) {{ return 1 - Math.pow(1 - clamp(x, 0, 1), 3); }}

window.setFrame = function(t) {{
  const total = {DURATION};
  document.getElementById('prog').style.width = (clamp(t / total, 0, 1) * 100).toFixed(2) + '%';

  const scenes = [
    ['s1', 0.0, 2.6, '01 / INTRO'],
    ['s2', 2.6, 5.8, '02 / HOT PATH'],
    ['s3', 5.8, 9.0, '03 / ANTT PROOFS'],
    ['s4', 9.0, 12.0, BENCH.real ? '04 / BENCHMARKS' : '04 / BENCHMARK SLOT'],
    ['s5', 12.0, 14.1, '05 / LIVE'],
  ];

  for (const [id, a, b, label] of scenes) {{
    const el = document.getElementById(id);
    if (t >= a && t < b) {{
      document.getElementById('top-step').textContent = label;
      // Sharp visible frame at t=0.0 for s1 (no fade-in!)
      const enter = (id === 's1') ? 1.0 : easeOutCubic((t - a) / 0.24);
      const exit = (id === 's5') ? 1.0 : clamp((b - t) / 0.16, 0, 1);
      el.style.opacity = (enter * exit).toFixed(3);
      const sc = id === 's1' ? (1 + (t / 2.6) * 0.025) : (0.98 + enter * 0.02);
      el.style.transform = `scale(${{sc.toFixed(4)}})`;
    }} else {{
      el.style.opacity = '0';
    }}
  }}

  // Scene 2 internal choreography
  if (t >= 2.6 && t < 5.8) {{
    const dt = t - 2.6;
    const rustEl = document.getElementById('s2-rust');
    rustEl.style.opacity = clamp(1 - (dt - 0.8) * 0.35, 0.52, 1).toFixed(3);
    const ratEl = document.getElementById('s2-rattle');
    const rp = easeOutCubic((dt - 0.45) / 0.45);
    ratEl.style.opacity = rp.toFixed(3);
    ratEl.style.transform = `translateY(${{(1 - rp) * 18}}px)`;
    document.getElementById('s2-foot').style.opacity = easeOutCubic((dt - 1.1) / 0.35).toFixed(3);
  }}

  // Scene 3 staggered theorem lock-in
  if (t >= 5.8 && t < 9.0) {{
    const dt = t - 5.8;
    for (let i = 0; i < 5; i++) {{
      const p = easeOutCubic((dt - i * 0.22) / 0.28);
      const el = document.getElementById('p' + i);
      el.style.opacity = p.toFixed(3);
      el.style.transform = `translateY(${{(1 - p) * 14}}px)`;
    }}
    const pb = easeOutCubic((dt - 1.25) / 0.35);
    document.getElementById('pbar').style.opacity = pb.toFixed(3);
  }}

  // Scene 4 real animated bars
  if (BENCH.real && t >= 9.0 && t < 12.0) {{
    const p = easeOutCubic((t - 9.25) / 0.85);
    document.getElementById('bar-rust').style.width = (BENCH.rust_pct * p).toFixed(2) + '%';
    document.getElementById('bar-rat').style.width = (BENCH.rattle_pct * p).toFixed(2) + '%';
  }}
}};
window.setFrame(0);
</script>
</body>
</html>
"""


def generate_audio(wav_path: Path) -> None:
    """Synthesize subtle minimal 128 BPM sub-bass pulse + soft UI click ticks at cut points."""
    sr = 48000
    n_samples = int(sr * DURATION)
    beat_period = 60.0 / 128.0  # 0.46875s
    cuts = [0.0, 2.6, 5.8, 9.0, 12.0]
    ticks = [5.8 + i * 0.22 for i in range(5)]

    buf = bytearray(n_samples * 2)
    for i in range(n_samples):
        t = i / sr
        sample = 0.0
        # Soft deep sub-bass pulse at 128 BPM (55 Hz A1)
        bp = t % beat_period
        pulse_env = math.exp(-bp * 9.0) * 0.16
        sample += math.sin(2 * math.pi * 55.0 * t) * pulse_env
        # Subtle warm air pad (110 Hz + 165 Hz fifth)
        pad_env = min(1.0, t / 0.4) * min(1.0, (DURATION - t) / 0.6)
        sample += (math.sin(2 * math.pi * 110.0 * t) * 0.018 + math.sin(2 * math.pi * 164.8 * t) * 0.012) * pad_env
        # Tactile click on hard scene cuts
        for c in cuts:
            dc = t - c
            if 0.0 <= dc < 0.055:
                sample += math.sin(2 * math.pi * 980.0 * dc) * math.exp(-dc * 110.0) * 0.12
        # Soft high tick on theorem lock-in
        for tk in ticks:
            dk = t - tk
            if 0.0 <= dk < 0.035:
                sample += math.sin(2 * math.pi * 1480.0 * dk) * math.exp(-dk * 160.0) * 0.07
        val = max(-0.98, min(0.98, sample))
        struct.pack_into("<h", buf, i * 2, int(val * 32767))

    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(buf)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bench", default=str(ROOT / "bench" / "results.json"))
    ap.add_argument("--bg-video", default=os.environ.get("BG_VIDEO"))
    args = ap.parse_args()

    bg_video = Path(args.bg_video) if args.bg_video else None
    if bg_video and not bg_video.exists():
        bg_video = None

    bench_data = load_bench(Path(args.bench))
    scratch_dir = Path(tempfile.mkdtemp(prefix="rattle-short-promo-"))
    frames_dir = scratch_dir / "promo_frames"
    frames_dir.mkdir(parents=True)

    html_path = scratch_dir / "promo_overlay.html"
    html_path.write_text(make_overlay_html(bench_data), encoding="utf-8")

    # 1. Render 336 transparent RGBA overlay PNG frames via Playwright
    print(f"Rendering {TOTAL_FRAMES} overlay frames ({WIDTH}x{HEIGHT} @ {FPS}fps)...")
    with sync_playwright() as p:
        browser = p.chromium.launch(**({"executable_path": CHROME_PATH} if CHROME_PATH else {}))
        page = browser.new_page(viewport={"width": WIDTH, "height": HEIGHT}, device_scale_factor=1)
        page.goto(f"file://{html_path}")
        page.wait_for_load_state("networkidle")
        page.wait_for_timeout(300)
        for i in range(TOTAL_FRAMES):
            t = i / FPS
            page.evaluate(f"window.setFrame({t:.5f})")
            page.screenshot(path=str(frames_dir / f"f_{i:04d}.png"), omit_background=True)
        browser.close()

    # 2. Synthesize minimal 128 BPM tactile audio bed
    wav_path = scratch_dir / "promo_audio.wav"
    generate_audio(wav_path)

    # 3. Composite background motion plate (ping-pong looped 6s -> 14s) + RGBA overlay + -14 LUFS audio
    OUT_MP4.parent.mkdir(parents=True, exist_ok=True)
    if bg_video:
        filter_complex = (
            "[0:v]split=3[v1][v2][v3];"
            "[v2]reverse[v2r];"
            "[v3]trim=0:2,setpts=PTS-STARTPTS[v3t];"
            "[v1][v2r][v3t]concat=n=3:v=1:a=0,scale=1280:720,format=rgba[bg];"
            "[bg][1:v]overlay=0:0:shortest=1,format=yuv420p[vout];"
            "[2:a]loudnorm=I=-14:TP=-1.5:LRA=7[aout]"
        )
        cmd = [
            "ffmpeg", "-y",
            "-i", str(bg_video),
            "-framerate", str(FPS), "-i", str(frames_dir / "f_%04d.png"),
            "-i", str(wav_path),
            "-filter_complex", filter_complex,
            "-map", "[vout]", "-map", "[aout]",
            "-t", str(DURATION),
            "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-movflags", "+faststart",
            "-c:a", "aac", "-ar", "48000", "-b:a", "128k",
            str(OUT_MP4),
        ]
    else:
        filter_complex = (
            "[0:v][1:v]overlay=0:0:shortest=1,format=yuv420p[vout];"
            "[2:a]loudnorm=I=-14:TP=-1.5:LRA=7[aout]"
        )
        cmd = [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", f"color=c=#08090a:s={WIDTH}x{HEIGHT}:r={FPS}:d={DURATION}",
            "-framerate", str(FPS), "-i", str(frames_dir / "f_%04d.png"),
            "-i", str(wav_path),
            "-filter_complex", filter_complex,
            "-map", "[vout]", "-map", "[aout]",
            "-t", str(DURATION),
            "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-movflags", "+faststart",
            "-c:a", "aac", "-ar", "48000", "-b:a", "128k",
            str(OUT_MP4),
        ]
    subprocess.run(cmd, check=True)

    # 4. Generate lightweight optimized 2-pass palette GIF for inline GitHub README autoplay
    # Target <= 1.8 MB (use 640px, 6fps, 48 colors, no heavy dithering so dark obsidian stays compact)
    palette_png = scratch_dir / "demo_palette.png"
    subprocess.run([
        "ffmpeg", "-y", "-i", str(OUT_MP4),
        "-vf", "fps=6,scale=640:-1:flags=lanczos,palettegen=max_colors=48:stats_mode=single",
        "-update", "1", "-frames:v", "1",
        str(palette_png),
    ], check=True)
    subprocess.run([
        "ffmpeg", "-y", "-i", str(OUT_MP4), "-i", str(palette_png),
        "-lavfi", "fps=6,scale=640:-1:flags=lanczos[x];[x][1:v]paletteuse=dither=none:diff_mode=rectangle",
        str(OUT_GIF),
    ], check=True)
    shutil.rmtree(scratch_dir, ignore_errors=True)

    mode = "REAL BENCHMARKS" if bench_data else "DRAFT (pending bench/results.json)"
    print(f"Wrote {OUT_MP4} ({OUT_MP4.stat().st_size:,} B) [{mode}]")
    print(f"Wrote {OUT_GIF} ({OUT_GIF.stat().st_size:,} B)")


if __name__ == "__main__":
    main()
