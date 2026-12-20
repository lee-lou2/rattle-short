#!/usr/bin/env python3
"""Render assets/hero.jpg by compositing crisp vector typography over the Muse obsidian plate."""
import base64
import os
import tempfile
from pathlib import Path
from playwright.sync_api import sync_playwright
from PIL import Image

ROOT = Path(__file__).resolve().parents[3]
SCRATCH = Path(os.environ.get("HERO_SCRATCH", tempfile.gettempdir()))
PLATE = Path(os.environ.get("HERO_PLATE", str(SCRATCH / "hero-plate.png")))
OUT_PNG = SCRATCH / "hero-2x.png"
OUT_JPG = ROOT / "assets" / "hero.jpg"

plate_b64 = base64.b64encode(PLATE.read_bytes()).decode("ascii")

HTML = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Asta+Sans:wght@400;500;600;700;800&family=Geist+Mono:wght@400;500;600&family=Inter:wght@400;500;600;700;800&display=swap">
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: 1600px;
    height: 760px;
    overflow: hidden;
    background: #08090a;
    font-family: 'Inter', 'Asta Sans', -apple-system, BlinkMacSystemFont, sans-serif;
    -webkit-font-smoothing: antialiased;
  }}
  .stage {{
    position: relative;
    width: 1600px;
    height: 760px;
    background: #08090a;
    overflow: hidden;
  }}
  .plate {{
    position: absolute;
    inset: -6px;
    width: calc(100% + 12px);
    height: calc(100% + 12px);
    object-fit: cover;
    opacity: 0.90;
    filter: blur(3px);
  }}
  /* Subtle radial vignette so edges sit cleanly at pure #08090a like bot-hub & bot-framework */
  .vignette {{
    position: absolute;
    inset: 0;
    background:
      radial-gradient(ellipse 68% 64% at 50% 47%, rgba(74, 93, 235, 0.14) 0%, rgba(8, 9, 10, 0.25) 55%, rgba(8, 9, 10, 0.92) 100%),
      linear-gradient(180deg, rgba(8,9,10,0.45) 0%, rgba(8,9,10,0.0) 22%, rgba(8,9,10,0.0) 78%, rgba(8,9,10,0.65) 100%);
  }}
  /* Delicate architectural grid overlay matching bot-framework */
  .grid {{
    position: absolute;
    inset: 0;
    background-image:
      linear-gradient(to right, rgba(255,255,255,0.028) 1px, transparent 1px),
      linear-gradient(to bottom, rgba(255,255,255,0.028) 1px, transparent 1px);
    background-size: 80px 80px;
    mask-image: radial-gradient(ellipse 80% 75% at 50% 50%, black 35%, transparent 100%);
  }}
  /* Corner crop marks */
  .crop {{
    position: absolute;
    width: 18px;
    height: 18px;
    border-color: rgba(255,255,255,0.18);
    border-style: solid;
  }}
  .crop.tl {{ top: 26px; left: 26px; border-width: 1px 0 0 1px; }}
  .crop.tr {{ top: 26px; right: 26px; border-width: 1px 1px 0 0; }}
  .crop.bl {{ bottom: 26px; left: 26px; border-width: 0 0 1px 1px; }}
  .crop.br {{ bottom: 26px; right: 26px; border-width: 0 1px 1px 0; }}

  /* Subtle top zone eyebrows matching bot-framework */
  .top-zones {{
    position: absolute;
    top: 34px;
    left: 120px;
    right: 120px;
    display: flex;
    justify-content: space-between;
    font-family: 'Geist Mono', 'JetBrains Mono', ui-monospace, monospace;
    font-size: 11px;
    font-weight: 500;
    letter-spacing: 0.22em;
    text-transform: uppercase;
    color: rgba(216, 216, 221, 0.42);
  }}
  .top-zones .mid {{
    color: rgba(126, 140, 241, 0.72);
  }}

  /* Connector SVG overlay */
  .connectors {{
    position: absolute;
    inset: 0;
    width: 1600px;
    height: 760px;
    pointer-events: none;
  }}

  /* Center lockup */
  .center {{
    position: absolute;
    inset: 0;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    padding-top: 12px;
  }}
  .brand-row {{
    display: flex;
    align-items: center;
    gap: 30px;
    margin-bottom: 30px;
  }}
  .icon-box {{
    position: relative;
    width: 116px;
    height: 116px;
    border-radius: 28px;
    background: linear-gradient(145deg, #6f80ff 0%, #4a5deb 58%, #3948c6 100%);
    box-shadow:
      0 0 64px rgba(94, 111, 247, 0.46),
      0 0 120px rgba(74, 93, 235, 0.24),
      inset 0 1.5px 0 rgba(255, 255, 255, 0.34),
      inset 0 -2px 0 rgba(10, 14, 48, 0.35);
    display: flex;
    align-items: center;
    justify-content: center;
  }}
  .wordmark {{
    font-family: 'Inter', 'Asta Sans', sans-serif;
    font-size: 116px;
    font-weight: 800;
    letter-spacing: -0.052em;
    line-height: 1;
    color: #f9fafb;
    text-shadow: 0 2px 32px rgba(0, 0, 0, 0.45);
  }}
  .subtitle {{
    font-size: 27px;
    font-weight: 400;
    letter-spacing: -0.018em;
    color: rgba(216, 216, 221, 0.72);
    margin-bottom: 36px;
    text-align: center;
  }}
  .subtitle strong {{
    font-weight: 650;
    color: #f9fafb;
  }}
  .badges {{
    display: flex;
    align-items: center;
    gap: 12px;
  }}
  .badge {{
    font-family: 'Geist Mono', 'JetBrains Mono', ui-monospace, monospace;
    font-size: 12.5px;
    font-weight: 500;
    letter-spacing: 0.11em;
    text-transform: uppercase;
    padding: 9px 18px;
    border-radius: 999px;
    background: rgba(14, 15, 20, 0.78);
    border: 1px solid rgba(255, 255, 255, 0.13);
    color: rgba(249, 250, 251, 0.84);
    backdrop-filter: blur(8px);
  }}
  .badge.accent {{
    background: rgba(74, 93, 235, 0.16);
    border-color: rgba(126, 140, 241, 0.48);
    color: #b7c0ff;
  }}

  /* Floating peripheral callout pills matching bot-hub & bot-framework */
  .callout {{
    position: absolute;
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 11px 20px;
    border-radius: 12px;
    background: rgba(14, 15, 20, 0.84);
    border: 1px solid rgba(255, 255, 255, 0.11);
    box-shadow: 0 10px 30px rgba(0, 0, 0, 0.45);
    font-family: 'Geist Mono', 'JetBrains Mono', ui-monospace, monospace;
    font-size: 14px;
    font-weight: 500;
    letter-spacing: -0.01em;
    color: rgba(242, 243, 245, 0.88);
    white-space: nowrap;
  }}
  .dot {{
    width: 8px;
    height: 8px;
    border-radius: 999px;
    background: #7e8cf1;
    box-shadow: 0 0 10px rgba(126, 140, 241, 0.85);
    flex-shrink: 0;
  }}
  .dot.green {{ background: #4ade80; box-shadow: 0 0 10px rgba(74, 222, 128, 0.7); }}
  .dot.sky {{ background: #60a5fa; box-shadow: 0 0 10px rgba(96, 165, 250, 0.7); }}
  .dot.amber {{ background: #cbd5e1; box-shadow: 0 0 8px rgba(203, 213, 225, 0.55); }}

  .c-tl {{ top: 180px; left: 96px; }}
  .c-bl {{ bottom: 162px; left: 96px; }}
  .c-tr {{ top: 180px; right: 96px; }}
  .c-br {{ bottom: 162px; right: 96px; }}
</style>
</head>
<body>
  <div class="stage">
    <img class="plate" src="data:image/png;base64,{plate_b64}" alt="" />
    <div class="vignette"></div>
    <div class="grid"></div>
    <div class="crop tl"></div>
    <div class="crop tr"></div>
    <div class="crop bl"></div>
    <div class="crop br"></div>

    <div class="top-zones">
      <span>RATTLE · ANTT PROOFS</span>
      <span class="mid">X86-64 MACHINE CODE VERIFIED</span>
      <span>THREAD-PER-CORE EPOLL</span>
    </div>

    <!-- Subtle hairline dashed connectors from 4 callouts to center lockup (never colliding with pills) -->
    <svg class="connectors" viewBox="0 0 1600 760" xmlns="http://www.w3.org/2000/svg">
      <!-- Top-left -->
      <line x1="294" y1="201" x2="492" y2="294" stroke="rgba(126,140,241,0.34)" stroke-width="1.2" stroke-dasharray="4,5"/>
      <circle cx="492" cy="294" r="3" fill="#7e8cf1"/>
      <!-- Bottom-left -->
      <line x1="266" y1="575" x2="444" y2="518" stroke="rgba(74,222,128,0.32)" stroke-width="1.2" stroke-dasharray="4,5"/>
      <circle cx="444" cy="518" r="3" fill="#4ade80"/>
      <!-- Top-right -->
      <line x1="1298" y1="201" x2="1116" y2="294" stroke="rgba(96,165,250,0.32)" stroke-width="1.2" stroke-dasharray="4,5"/>
      <circle cx="1116" cy="294" r="3" fill="#60a5fa"/>
      <!-- Bottom-right -->
      <line x1="1280" y1="575" x2="1164" y2="518" stroke="rgba(203,213,225,0.30)" stroke-width="1.2" stroke-dasharray="4,5"/>
      <circle cx="1164" cy="518" r="3" fill="#cbd5e1"/>
    </svg>

    <div class="callout c-tl"><span class="dot"></span>Base62 Bijection</div>
    <div class="callout c-bl"><span class="dot green"></span>0 FFI Axioms</div>
    <div class="callout c-tr"><span class="dot sky"></span>Single send_message()</div>
    <div class="callout c-br"><span class="dot amber"></span>Pure-Rattle PG v3</div>

    <div class="center">
      <div class="brand-row">
        <div class="icon-box">
          <!-- Minimal geometric turnstile + shortcut arrow monogram (⊢→) -->
          <svg width="68" height="68" viewBox="0 0 68 68" fill="none" xmlns="http://www.w3.org/2000/svg">
            <path d="M17 15V53" stroke="#08090a" stroke-width="7.4" stroke-linecap="round"/>
            <path d="M17 34H49" stroke="#08090a" stroke-width="7.4" stroke-linecap="round"/>
            <path d="M37 20L51 34L37 48" stroke="#08090a" stroke-width="7.4" stroke-linecap="round" stroke-linejoin="round"/>
          </svg>
        </div>
        <div class="wordmark">rattle-short</div>
      </div>

      <p class="subtitle">Formally verified URL shortener — proven in <strong>AnTT</strong> down to <strong>x86-64 bytes</strong>.</p>

      <div class="badges">
        <span class="badge accent">OPEN SOURCE · RATTLE PREVIEW</span>
        <span class="badge">X86-64 LINUX ELF</span>
        <span class="badge">ZERO FFI AXIOMS</span>
        <span class="badge">EPOLL · REUSEPORT</span>
        <span class="badge" style="text-transform:none;letter-spacing:0.06em;">LIVE · u.lou2.kr</span>
      </div>
    </div>
  </div>
</body>
</html>
"""

html_path = SCRATCH / "hero.html"
html_path.write_text(HTML, encoding="utf-8")

CHROME_PATH = os.environ.get("CHROME_PATH")
with sync_playwright() as p:
    browser = p.chromium.launch(**({"executable_path": CHROME_PATH} if CHROME_PATH else {}))
    page = browser.new_page(viewport={"width": 1600, "height": 760}, device_scale_factor=2)
    page.goto(f"file://{html_path}")
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(400)
    page.screenshot(path=str(OUT_PNG), full_page=False)
    browser.close()

img = Image.open(OUT_PNG).convert("RGB").resize((1920, 912), Image.Resampling.LANCZOS)
img.save(OUT_JPG, "JPEG", quality=92, optimize=True, progressive=True)
print(f"Wrote {OUT_JPG} ({OUT_JPG.stat().st_size:,} bytes, {img.size[0]}x{img.size[1]})")
