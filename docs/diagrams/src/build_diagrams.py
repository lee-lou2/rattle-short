#!/usr/bin/env python3
"""Build dual-theme (light + dark) editorial SVG & 2x PNG diagrams for rattle-short.

Outputs into docs/diagrams/:
  - architecture-{light,dark}.{svg,png}
  - hot-path-flow-{light,dark}.{svg,png}
  - verification-chain-{light,dark}.{svg,png}

Palette (Proof Cobalt single accent):
  Light: paper=#f9fafb, paper2=#f2f4f6, ink=#19191a, muted=#475569, accent=#4a5deb, link=#2563eb, slate=#64748b
  Dark:  paper=#19191a, paper2=#303033, ink=#f9fafb, muted=#d8d8dd, accent=#7e8cf1, link=#60a5fa, slate=#94a3b8
"""
import os
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[3]
OUT_DIR = ROOT / "docs" / "diagrams"
OUT_DIR.mkdir(parents=True, exist_ok=True)
CHROME_PATH = os.environ.get("CHROME_PATH")

SANS = "'Asta Sans', 'Inter', -apple-system, BlinkMacSystemFont, 'Apple SD Gothic Neo', 'Segoe UI', sans-serif"
MONO = "'Geist Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace"


def palette(theme: str) -> dict:
    if theme == "light":
        return {
            "paper": "#f9fafb",
            "paper2": "#f2f4f6",
            "node_bg": "#ffffff",
            "ink": "#19191a",
            "muted": "#475569",
            "soft": "#757582",
            "rule": "rgba(25,25,26,0.12)",
            "rule_solid": "#d8d8dd",
            "zone_fill": "rgba(25,25,26,0.025)",
            "zone_stroke": "rgba(25,25,26,0.14)",
            "accent": "#4a5deb",
            "accent_tint": "rgba(74,93,235,0.08)",
            "accent_border": "rgba(74,93,235,0.52)",
            "link": "#2563eb",
            "slate": "#64748b",
            "slate_tint": "rgba(100,116,139,0.10)",
            "dot": "rgba(25,25,26,0.08)",
            "frame_border": "#d8d8dd",
            "ok": "#15803d",
            "ok_tint": "rgba(21,128,61,0.08)",
            "store_fill": "rgba(25,25,26,0.04)",
            "ext_fill": "rgba(25,25,26,0.025)",
            "ext_stroke": "rgba(25,25,26,0.28)",
            "tcb_fill": "rgba(100,116,139,0.05)",
            "tcb_stroke": "rgba(71,85,105,0.42)",
        }
    return {
        "paper": "#19191a",
        "paper2": "#232326",
        "node_bg": "#1e1e21",
        "ink": "#f9fafb",
        "muted": "#d8d8dd",
        "soft": "#a4a4af",
        "rule": "rgba(249,250,251,0.12)",
        "rule_solid": "rgba(216,216,221,0.25)",
        "zone_fill": "rgba(249,250,251,0.025)",
        "zone_stroke": "rgba(249,250,251,0.14)",
        "accent": "#7e8cf1",
        "accent_tint": "rgba(126,140,241,0.11)",
        "accent_border": "rgba(126,140,241,0.55)",
        "link": "#60a5fa",
        "slate": "#94a3b8",
        "slate_tint": "rgba(148,163,184,0.10)",
        "dot": "rgba(249,250,251,0.08)",
        "frame_border": "rgba(249,250,251,0.14)",
        "ok": "#4ade80",
        "ok_tint": "rgba(74,222,128,0.09)",
        "store_fill": "rgba(249,250,251,0.045)",
        "ext_fill": "rgba(249,250,251,0.03)",
        "ext_stroke": "rgba(249,250,251,0.26)",
        "tcb_fill": "rgba(148,163,184,0.045)",
        "tcb_stroke": "rgba(148,163,184,0.40)",
    }


def defs(slug: str, p: dict, w: int, h: int) -> str:
    return f"""  <defs>
    <clipPath id="{slug}-clip"><rect x="0.5" y="0.5" width="{w-1}" height="{h-1}" rx="10"/></clipPath>
    <pattern id="{slug}-dots" width="22" height="22" patternUnits="userSpaceOnUse">
      <circle cx="1" cy="1" r="0.85" fill="{p['dot']}"/>
    </pattern>
    <marker id="{slug}-arrow" markerWidth="8" markerHeight="6" refX="7" refY="3" orient="auto">
      <polygon points="0 0, 8 3, 0 6" fill="{p['muted']}"/>
    </marker>
    <marker id="{slug}-arrow-accent" markerWidth="8" markerHeight="6" refX="7" refY="3" orient="auto">
      <polygon points="0 0, 8 3, 0 6" fill="{p['accent']}"/>
    </marker>
    <marker id="{slug}-arrow-link" markerWidth="8" markerHeight="6" refX="7" refY="3" orient="auto">
      <polygon points="0 0, 8 3, 0 6" fill="{p['link']}"/>
    </marker>
    <marker id="{slug}-arrow-slate" markerWidth="8" markerHeight="6" refX="7" refY="3" orient="auto">
      <polygon points="0 0, 8 3, 0 6" fill="{p['slate']}"/>
    </marker>
  </defs>"""


def label_mask(x: int, y: int, w: int, text: str, p: dict, color_key: str = "muted", h: int = 16, size: float = 8.5) -> str:
    cx = x + w / 2
    return (
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="2" fill="{p["paper"]}"/>\n'
        f'  <text x="{cx}" y="{y + h/2 + 3}" text-anchor="middle" fill="{p[color_key]}" '
        f'font-size="{size}" font-weight="500" font-family="{MONO}" letter-spacing="0.06em">{text}</text>'
    )


def node_box(x: int, y: int, w: int, h: int, tag: str, title: str, lines: list[str], p: dict,
             kind: str = "backend") -> str:
    styles = {
        "focal": (p["accent_tint"], p["accent"], 1.4, p["accent"], p["accent"]),
        "backend": (p["node_bg"], p["ink"], 1.0, p["muted"], p["ink"]),
        "store": (p["store_fill"], p["muted"], 1.0, p["muted"], p["ink"]),
        "ext": (p["ext_fill"], p["ext_stroke"], 1.0, p["muted"], p["ink"]),
        "slate": (p["slate_tint"], p["slate"], 1.0, p["muted"], p["ink"]),
        "tcb": (p["tcb_fill"], p["tcb_stroke"], 1.0, p["muted"], p["ink"]),
        "ok": (p["ok_tint"], p["ok"], 1.1, p["ok"], p["ink"]),
    }
    fill, stroke, sw, tag_col, title_col = styles[kind]
    dash = ' stroke-dasharray="4,3"' if kind in ("tcb", "ext") else ""
    cx = x + w / 2
    tag_w = max(36, len(tag) * 6 + 14)
    # Center text block cleanly
    sub_svg = ""
    base_y = y + 60 if len(lines) >= 2 else y + 64
    for i, ln in enumerate(lines):
        sub_svg += (
            f'  <text x="{cx}" y="{base_y + i * 15}" text-anchor="middle" fill="{p["muted"]}" '
            f'font-size="9.5" font-family="{MONO}">{ln}</text>\n'
        )
    return f"""  <rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="{p['paper']}"/>
  <rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"{dash}/>
  <rect x="{x + 10}" y="{y + 10}" width="{tag_w}" height="15" rx="2" fill="none" stroke="{stroke}" stroke-width="0.8" stroke-opacity="0.55"/>
  <text x="{x + 10 + tag_w/2}" y="{y + 20.5}" text-anchor="middle" fill="{tag_col}" font-size="7.5" font-weight="600" font-family="{MONO}" letter-spacing="0.10em">{tag}</text>
  <text x="{cx}" y="{y + 44}" text-anchor="middle" fill="{title_col}" font-size="13" font-weight="700" font-family="{SANS}">{title}</text>
{sub_svg}"""


# ---------------------------------------------------------------------------
# 1. ARCHITECTURE: Compile-Time Proof Pipeline + Runtime Request Flow
# ---------------------------------------------------------------------------
def build_architecture(theme: str) -> str:
    p = palette(theme)
    slug = f"arch-{theme}"
    w, h = 1120, 696
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" aria-labelledby="{slug}-title {slug}-desc">
  <title id="{slug}-title">rattle-short Architecture and Formal Verification Pipeline</title>
  <desc id="{slug}-desc">Two-tier architecture showing compile-time AnTT proof checking and verified O3 compilation producing a static x86-64 ELF binary, which serves HTTP/1.1 redirects over thread-per-core epoll, L0/L1 pre-baked wire caching, single send_message syscalls, and a pure-Rattle PostgreSQL v3 wire pool.</desc>
{defs(slug, p, w, h)}
  <g clip-path="url(#{slug}-clip)">
    <rect width="{w}" height="{h}" fill="{p['paper']}"/>
    <rect x="0" y="76" width="{w}" height="556" fill="url(#{slug}-dots)" opacity="0.55"/>

    <!-- Header -->
    <text x="28" y="29" fill="{p['accent']}" font-size="9" font-weight="600" font-family="{MONO}" letter-spacing="0.16em">ARCHITECTURE · RATTLE-SHORT · COMPILE-TIME PROOFS &amp; RUNTIME HOT PATH</text>
    <text x="28" y="52" fill="{p['ink']}" font-size="20" font-weight="700" font-family="{SANS}" letter-spacing="-0.02em">End-to-End Request Flow &amp; Verification Pipeline</text>
    <text x="28" y="68" fill="{p['muted']}" font-size="11" font-family="{SANS}">Verified self-hosted O3 emits one zero-glibc static ELF; each pinned epoll core serves cached 302/HTML via single send_message(MSG_NOSIGNAL).</text>
    <line x1="0" y1="76" x2="{w}" y2="76" stroke="{p['rule']}" stroke-width="1"/>

    <!-- Zone 1: Compile-time proof pipeline -->
    <rect x="28" y="100" width="1064" height="164" rx="8" fill="{p['zone_fill']}" stroke="{p['zone_stroke']}" stroke-width="0.9"/>
    <rect x="48" y="93" width="286" height="14" rx="2" fill="{p['paper']}"/>
    <text x="191" y="103" text-anchor="middle" fill="{p['accent']}" font-size="8" font-weight="600" font-family="{MONO}" letter-spacing="0.14em">COMPILE TIME · FORMAL VERIFICATION PIPELINE</text>

    <!-- Zone 2: Runtime thread-per-core x86-64 (label sits right of arrow drop at x=392) -->
    <rect x="248" y="308" width="844" height="304" rx="8" fill="{p['zone_fill']}" stroke="{p['zone_stroke']}" stroke-width="0.9"/>
    <rect x="520" y="301" width="328" height="14" rx="2" fill="{p['paper']}"/>
    <text x="684" y="311" text-anchor="middle" fill="{p['muted']}" font-size="8" font-weight="600" font-family="{MONO}" letter-spacing="0.14em">RUNTIME · STATIC X86-64 ELF (FROM SCRATCH · ZERO GLIBC)</text>

    <!-- Connectors (drawn BEFORE nodes) -->
    <!-- Top pipeline left -> right -->
    <line x1="252" y1="190" x2="312" y2="190" stroke="{p['accent']}" stroke-width="1.3" marker-end="url(#{slug}-arrow-accent)"/>
    <line x1="528" y1="190" x2="588" y2="190" stroke="{p['accent']}" stroke-width="1.3" marker-end="url(#{slug}-arrow-accent)"/>
    <line x1="808" y1="190" x2="868" y2="190" stroke="{p['accent']}" stroke-width="1.3" marker-end="url(#{slug}-arrow-accent)"/>

    <!-- ELF deploys down into epoll worker (orthogonal elbow) -->
    <path d="M 968,242 V 280 Q 968,288 960,288 H 400 Q 392,288 392,296 V 344" fill="none" stroke="{p['accent']}" stroke-width="1.2" stroke-dasharray="5,4" marker-end="url(#{slug}-arrow-accent)"/>

    <!-- Runtime horizontal hot path -->
    <line x1="188" y1="400" x2="276" y2="400" stroke="{p['link']}" stroke-width="1.3" marker-end="url(#{slug}-arrow-link)"/>
    <line x1="492" y1="400" x2="564" y2="400" stroke="{p['accent']}" stroke-width="1.5" marker-end="url(#{slug}-arrow-accent)"/>
    <line x1="796" y1="400" x2="868" y2="400" stroke="{p['accent']}" stroke-width="1.5" marker-end="url(#{slug}-arrow-accent)"/>

    <!-- Cache miss / write path down to PG v3 -->
    <line x1="680" y1="452" x2="680" y2="488" stroke="{p['muted']}" stroke-width="1.2" marker-end="url(#{slug}-arrow)"/>
    <!-- Worker POST /v1/urls -> Security/Views -> PG v3 -->
    <line x1="392" y1="452" x2="392" y2="488" stroke="{p['muted']}" stroke-width="1.2" marker-end="url(#{slug}-arrow)"/>
    <line x1="492" y1="532" x2="564" y2="532" stroke="{p['muted']}" stroke-width="1.2" marker-end="url(#{slug}-arrow)"/>
    <!-- PG v3 -> PostgreSQL 15 external/store -->
    <line x1="796" y1="532" x2="868" y2="532" stroke="{p['muted']}" stroke-width="1.2" marker-end="url(#{slug}-arrow)"/>

    <!-- Return webhook async from Security/Views (subtle bottom note inside box; avoid extra crossing arrow!) -->

    <!-- Edge labels (opaque masks with 6-10px clearance) -->
    {label_mask(258, 166, 48, "MIR", p, "accent")}
    {label_mask(534, 166, 48, "PROVED", p, "accent")}
    {label_mask(814, 166, 48, "EMIT", p, "accent")}
    {label_mask(618, 266, 128, "DEPLOYS STATIC ELF", p, "accent")}

    {label_mask(194, 376, 76, "HTTP / TLS", p, "link")}
    {label_mask(500, 376, 56, "ID + RK", p, "accent")}
    {label_mask(804, 376, 56, "WIRE HIT", p, "accent")}
    {label_mask(688, 462, 76, "MISS / WARM", p, "muted")}
    {label_mask(300, 462, 84, "POST / GUARD", p, "muted")}
    {label_mask(500, 508, 56, "BIND TX", p, "muted")}
    {label_mask(804, 508, 56, "PG V3", p, "muted")}

    <!-- Nodes: Top Compile-Time Row -->
    {node_box(52, 136, 200, 108, "SOURCE", "Rattle + Contracts", [".rt · specs/*.antt", "proofs/*.antt · BUILD.bazel", "0 unsafe · 0 FFI deps"], p, "backend")}
    {node_box(312, 136, 216, 108, "FOCAL · ANTT", "AnTT Proof Checker", ["Cubical dependent types", "0 FFI axioms · 0 holes", "Miracles/lem/ac rejected"], p, "focal")}
    {node_box(588, 136, 220, 108, "BACKEND", "Verified O3 Backend", ["Self-hosted O3 compiler", "MIR → x86-model semantics", "Proved byte preservation"], p, "backend")}
    {node_box(868, 136, 200, 108, "ARTIFACT", "Static x86-64 ELF", ["Zero libc / zero glibc", "Single binary in scratch", "SHA-256 · rattle-proofs.json"], p, "ok")}

    <!-- Nodes: External Client -->
    {node_box(28, 344, 160, 112, "INGRESS", "Client / Edge", ["u.lou2.kr · HTTPS", "Cloudflare Tunnel", "Traefik v3.7 failover"], p, "ext")}

    <!-- Nodes: Runtime Row 1 (Hot Path) -->
    {node_box(276, 344, 216, 108, "EPOLL CORE", "SO_REUSEPORT Worker", ["Per-core slab &amp; parser", "Base62 &[u8] (no UTF-8)", "OriginGuard · GCRA · Date"], p, "backend")}
    {node_box(564, 344, 232, 108, "FOCAL · CACHE", "L0 + Sharded L1 Wire", ["1024-slot L0 (0 locks/xadd)", "128 × align(128) L1 shards", "Pre-baked HTTP/1.1 bytes"], p, "focal")}
    {node_box(868, 344, 200, 108, "SYSCALL", "send_message()", ["MSG_NOSIGNAL (no SIGPIPE)", "Pre-baked wire + 1s Date", "302 / 200 HTML / HEAD"], p, "backend")}

    <!-- Nodes: Runtime Row 2 (Write & DB Path) -->
    {node_box(276, 488, 216, 108, "GUARD", "Security &amp; Views", ["URL/SSRF 21+ IP blocks", "9-field SHA-256 · CSP", "Async webhook (GET only)"], p, "backend")}
    {node_box(564, 488, 232, 108, "WIRE CLIENT", "Pure-Rattle PG v3", ["Cleartext / MD5 / SCRAM", "Prepared Bind · zero SQLi", "SELECT before INSERT"], p, "backend")}
    {node_box(868, 488, 200, 108, "ORIGIN DB", "PostgreSQL 15", ["urls_pkey B-Tree lookup", "10 existing migrations", "0 seq burn on duplicates"], p, "store")}

    <!-- Legend strip -->
    <line x1="0" y1="636" x2="{w}" y2="636" stroke="{p['rule']}" stroke-width="1"/>
    <rect x="28" y="657" width="12" height="12" rx="2" fill="{p['accent_tint']}" stroke="{p['accent']}" stroke-width="1.3"/>
    <text x="48" y="667" fill="{p['muted']}" font-size="9.5" font-family="{MONO}">Focal verified core</text>
    <rect x="196" y="657" width="12" height="12" rx="2" fill="{p['ok_tint']}" stroke="{p['ok']}" stroke-width="1.1"/>
    <text x="216" y="667" fill="{p['muted']}" font-size="9.5" font-family="{MONO}">Static ELF output</text>
    <rect x="358" y="657" width="12" height="12" rx="2" fill="{p['store_fill']}" stroke="{p['muted']}" stroke-width="1"/>
    <text x="378" y="667" fill="{p['muted']}" font-size="9.5" font-family="{MONO}">Persistent store</text>
    <rect x="514" y="657" width="12" height="12" rx="2" fill="{p['ext_fill']}" stroke="{p['ext_stroke']}" stroke-width="1" stroke-dasharray="3,2"/>
    <text x="534" y="667" fill="{p['muted']}" font-size="9.5" font-family="{MONO}">External / edge</text>
    <line x1="664" y1="663" x2="694" y2="663" stroke="{p['accent']}" stroke-width="1.5" marker-end="url(#{slug}-arrow-accent)"/>
    <text x="702" y="667" fill="{p['muted']}" font-size="9.5" font-family="{MONO}">Hot / proof path</text>
    <line x1="836" y1="663" x2="866" y2="663" stroke="{p['link']}" stroke-width="1.3" marker-end="url(#{slug}-arrow-link)"/>
    <text x="874" y="667" fill="{p['muted']}" font-size="9.5" font-family="{MONO}">Ingress</text>
    <line x1="952" y1="663" x2="982" y2="663" stroke="{p['muted']}" stroke-width="1.2" marker-end="url(#{slug}-arrow)"/>
    <text x="990" y="667" fill="{p['muted']}" font-size="9.5" font-family="{MONO}">Miss / write</text>
  </g>
  <rect x="0.5" y="0.5" width="{w-1}" height="{h-1}" rx="10" fill="none" stroke="{p['frame_border']}" stroke-width="1"/>
</svg>
"""


# ---------------------------------------------------------------------------
# 2. HOT-PATH COMPARISON: Rust (Axum/Hyper/Tower/Tokio/moka) vs Rattle
# ---------------------------------------------------------------------------
def build_hot_path(theme: str) -> str:
    p = palette(theme)
    slug = f"hot-{theme}"
    w, h = 1120, 560

    rust_steps = [
        ("1", "Tokio Reactor", "work-stealing", "poll / waker"),
        ("2", "Hyper HTTP/1.1", "URI + Headers", "alloc per req"),
        ("3", "Tower Layers", "Timeout + Trace", "span + timer"),
        ("4", "Axum Router", "Path&lt;String&gt;", "UTF-8 extract"),
        ("5", "moka TinyLFU", "global Arc&lt;T&gt;", "xadd bounce"),
        ("6", "Response Build", "HeaderMap clone", "Askama / meta"),
        ("7", "Hyper Writev", "chunk + Date", "socket flush"),
    ]

    rattle_steps = [
        ("01", "SO_REUSEPORT + epoll", "accept4 · per-core slab", "Zero cross-core accept lock"),
        ("02", "Zero-Copy Parser", "Bounded HTTP/1.1 · #[total]", "Smuggling &amp; CRLF proven off"),
        ("03", "Base62 + L0/L1 Cache", "Branchless LUT · L0 1024", "128-shard wire · 0 Arc xadd"),
        ("04", "send_message()", "MSG_NOSIGNAL · single call", "Pre-baked wire + 1s Date"),
    ]

    rx_arrows = ""
    rx_nodes = ""
    bx = 44
    bw = 132
    gap = 18
    for i, (num, title, l1, l2) in enumerate(rust_steps):
        x = bx + i * (bw + gap)
        if i < len(rust_steps) - 1:
            rx_arrows += f'  <line x1="{x + bw}" y1="196" x2="{x + bw + gap}" y2="196" stroke="{p["slate"]}" stroke-width="1.2" marker-end="url(#{slug}-arrow-slate)"/>\n'
        rx_nodes += f"""  <rect x="{x}" y="152" width="{bw}" height="88" rx="6" fill="{p['paper']}"/>
  <rect x="{x}" y="152" width="{bw}" height="88" rx="6" fill="{p['slate_tint']}" stroke="{p['slate']}" stroke-width="1"/>
  <text x="{x + 10}" y="170" fill="{p['muted']}" font-size="8" font-weight="600" font-family="{MONO}" letter-spacing="0.08em">STAGE {num}</text>
  <text x="{x + bw/2}" y="194" text-anchor="middle" fill="{p['ink']}" font-size="11.5" font-weight="700" font-family="{SANS}">{title}</text>
  <text x="{x + bw/2}" y="212" text-anchor="middle" fill="{p['muted']}" font-size="8.5" font-family="{MONO}">{l1}</text>
  <text x="{x + bw/2}" y="226" text-anchor="middle" fill="{p['muted']}" font-size="8.5" font-family="{MONO}">{l2}</text>
"""

    rt_arrows = ""
    rt_nodes = ""
    rbx = 44
    rbw = 240
    rgap = 24
    for i, (num, title, l1, l2) in enumerate(rattle_steps):
        x = rbx + i * (rbw + rgap)
        is_focal = i in (2, 3)
        fill = p["accent_tint"] if is_focal else p["node_bg"]
        stroke = p["accent"] if is_focal else p["ink"]
        sw = 1.4 if is_focal else 1.0
        tag_col = p["accent"] if is_focal else p["muted"]
        if i < len(rattle_steps) - 1:
            rt_arrows += f'  <line x1="{x + rbw}" y1="364" x2="{x + rbw + rgap}" y2="364" stroke="{p["accent"]}" stroke-width="1.5" marker-end="url(#{slug}-arrow-accent)"/>\n'
        rt_nodes += f"""  <rect x="{x}" y="316" width="{rbw}" height="96" rx="6" fill="{p['paper']}"/>
  <rect x="{x}" y="316" width="{rbw}" height="96" rx="6" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"/>
  <text x="{x + 12}" y="336" fill="{tag_col}" font-size="8" font-weight="600" font-family="{MONO}" letter-spacing="0.10em">STEP {num}</text>
  <text x="{x + rbw/2}" y="361" text-anchor="middle" fill="{p['ink']}" font-size="13" font-weight="700" font-family="{SANS}">{title}</text>
  <text x="{x + rbw/2}" y="381" text-anchor="middle" fill="{p['muted']}" font-size="9" font-family="{MONO}">{l1}</text>
  <text x="{x + rbw/2}" y="397" text-anchor="middle" fill="{p['muted']}" font-size="9" font-family="{MONO}">{l2}</text>
"""

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" aria-labelledby="{slug}-title {slug}-desc">
  <title id="{slug}-title">Hot-Path Comparison: Rust Axum vs Rattle epoll</title>
  <desc id="{slug}-desc">Side-by-side comparison of a cached GET short-key redirect showing seven layers in the Rust Axum/Hyper/Tower/Tokio/moka baseline collapsed into four direct, allocation-free verified layers in rattle-short.</desc>
{defs(slug, p, w, h)}
  <g clip-path="url(#{slug}-clip)">
    <rect width="{w}" height="{h}" fill="{p['paper']}"/>
    <rect x="0" y="76" width="{w}" height="420" fill="url(#{slug}-dots)" opacity="0.50"/>

    <!-- Header -->
    <text x="28" y="29" fill="{p['accent']}" font-size="9" font-weight="600" font-family="{MONO}" letter-spacing="0.16em">HOT-PATH FLOW · GET /&#123;short_key&#125; CACHE HIT</text>
    <text x="28" y="52" fill="{p['ink']}" font-size="20" font-weight="700" font-family="{SANS}" letter-spacing="-0.02em">Rust (Axum 0.8) vs. Rattle (Direct epoll)</text>
    <text x="28" y="68" fill="{p['muted']}" font-size="11" font-family="{SANS}">Every eliminated layer removes heap allocation, middleware indirection, atomic refcount contention, or header cloning.</text>
    <line x1="0" y1="76" x2="{w}" y2="76" stroke="{p['rule']}" stroke-width="1"/>

    <!-- Lane 1: Rust Baseline -->
    <rect x="28" y="108" width="1064" height="156" rx="8" fill="{p['zone_fill']}" stroke="{p['zone_stroke']}" stroke-width="0.9"/>
    <rect x="44" y="101" width="320" height="14" rx="2" fill="{p['paper']}"/>
    <text x="204" y="111" text-anchor="middle" fill="{p['muted']}" font-size="8" font-weight="600" font-family="{MONO}" letter-spacing="0.14em">RUST BASELINE · URL-SHORTENER (7 STAGES)</text>
    <text x="1068" y="136" text-anchor="end" fill="{p['muted']}" font-size="9" font-family="{MONO}">allocs + Arc refcount + Tower layers + Date header</text>
{rx_arrows}
{rx_nodes}

    <!-- Lane 2: Rattle Verified -->
    <rect x="28" y="284" width="1064" height="184" rx="8" fill="{p['accent_tint']}" stroke="{p['accent_border']}" stroke-width="1"/>
    <rect x="44" y="277" width="340" height="14" rx="2" fill="{p['paper']}"/>
    <text x="214" y="287" text-anchor="middle" fill="{p['accent']}" font-size="8" font-weight="600" font-family="{MONO}" letter-spacing="0.14em">RATTLE VERIFIED · RATTLE-SHORT (4 LAYERS)</text>
    <text x="1068" y="304" text-anchor="end" fill="{p['accent']}" font-size="9" font-weight="600" font-family="{MONO}">0 heap alloc · 0 Arc xadd · 1s-cached Date parity</text>
{rt_arrows}
{rt_nodes}

    <!-- Eliminated overhead chips (clean bottom bar aligned to 4 layers) -->
    <rect x="44" y="428" width="240" height="24" rx="4" fill="{p['paper']}" stroke="{p['rule']}" stroke-width="0.8"/>
    <text x="164" y="444" text-anchor="middle" fill="{p['muted']}" font-size="8.5" font-family="{MONO}">No Tokio work-stealing queue</text>

    <rect x="308" y="428" width="240" height="24" rx="4" fill="{p['paper']}" stroke="{p['rule']}" stroke-width="0.8"/>
    <text x="428" y="444" text-anchor="middle" fill="{p['muted']}" font-size="8.5" font-family="{MONO}">No Tower / Trace / UTF-8 alloc</text>

    <rect x="572" y="428" width="240" height="24" rx="4" fill="{p['paper']}" stroke="{p['rule']}" stroke-width="0.8"/>
    <text x="692" y="444" text-anchor="middle" fill="{p['muted']}" font-size="8.5" font-family="{MONO}">No TinyLFU lock / Arc bounce</text>

    <rect x="836" y="428" width="240" height="24" rx="4" fill="{p['paper']}" stroke="{p['rule']}" stroke-width="0.8"/>
    <text x="956" y="444" text-anchor="middle" fill="{p['muted']}" font-size="8.5" font-family="{MONO}">No HeaderMap clone / SIGPIPE</text>

    <!-- Legend / fairness note -->
    <line x1="0" y1="496" x2="{w}" y2="496" stroke="{p['rule']}" stroke-width="1"/>
    <rect x="28" y="520" width="12" height="12" rx="2" fill="{p['slate_tint']}" stroke="{p['slate']}" stroke-width="1"/>
    <text x="48" y="530" fill="{p['muted']}" font-size="9.5" font-family="{MONO}">Rust baseline stage</text>
    <rect x="216" y="520" width="12" height="12" rx="2" fill="{p['node_bg']}" stroke="{p['ink']}" stroke-width="1"/>
    <text x="236" y="530" fill="{p['muted']}" font-size="9.5" font-family="{MONO}">Rattle direct step</text>
    <rect x="396" y="520" width="12" height="12" rx="2" fill="{p['accent_tint']}" stroke="{p['accent']}" stroke-width="1.3"/>
    <text x="416" y="530" fill="{p['muted']}" font-size="9.5" font-family="{MONO}">Focal zero-copy step</text>
    <text x="1092" y="530" text-anchor="end" fill="{p['muted']}" font-size="9" font-family="{MONO}">Measured RPS &amp; p99: see benchmarks-{theme}.svg (real data only)</text>
  </g>
  <rect x="0.5" y="0.5" width="{w-1}" height="{h-1}" rx="10" fill="none" stroke="{p['frame_border']}" stroke-width="1"/>
</svg>
"""


# ---------------------------------------------------------------------------
# 3. VERIFICATION CHAIN: AnTT Contracts -> x86-64 Bytes + Honest TCB Boundary
# ---------------------------------------------------------------------------
def build_verification_chain(theme: str) -> str:
    p = palette(theme)
    slug = f"vchain-{theme}"
    w, h = 1120, 680

    contracts = [
        ("Base62 Bijectivity", "codec/short_key.rt", "Catches Rust id=3844 bug"),
        ("Zero-CRLF / XSS URLs", "views · response.rt", "HTML escape + CSP SHA-256"),
        ("SSRF Global-IP", "security/ssrf.rt", "21+ IPv4/IPv6 ranges blocked"),
        ("GCRA Overflow-Free", "security/guard.rt", "Monotonic rate + IPv6 /64"),
        ("HTTP Parser Bounds", "http_engine/parser.rt", "Smuggling-safe + nosniff"),
    ]

    c_nodes = ""
    c_arrows = ""
    cy_start = 122
    ch = 58
    cgap = 10
    bus_y = cy_start + 2 * (ch + cgap) + ch / 2  # 287.0
    for i, (title, path, note) in enumerate(contracts):
        y = cy_start + i * (ch + cgap)
        mid_y = y + ch / 2
        c_nodes += f"""  <rect x="44" y="{y}" width="248" height="{ch}" rx="6" fill="{p['paper']}"/>
  <rect x="44" y="{y}" width="248" height="{ch}" rx="6" fill="{p['node_bg']}" stroke="{p['ink']}" stroke-width="1"/>
  <text x="58" y="{y + 21}" fill="{p['ink']}" font-size="11.5" font-weight="700" font-family="{SANS}">{title}</text>
  <text x="58" y="{y + 36}" fill="{p['accent']}" font-size="8.5" font-family="{MONO}">{path}</text>
  <text x="58" y="{y + 49}" fill="{p['muted']}" font-size="8.3" font-family="{MONO}">{note}</text>
"""
        if abs(mid_y - bus_y) < 1:
            c_arrows += f'  <line x1="292" y1="{mid_y}" x2="364" y2="{bus_y}" stroke="{p["accent"]}" stroke-width="1.3" marker-end="url(#{slug}-arrow-accent)"/>\n'
        else:
            step = 8 if mid_y < bus_y else -8
            c_arrows += (
                f'  <path d="M 292,{mid_y} H 316 Q 324,{mid_y} 324,{mid_y + step} '
                f'V {bus_y - step} Q 324,{bus_y} 332,{bus_y} H 364" fill="none" stroke="{p["accent"]}" stroke-width="1.1"/>\n'
            )

    tcb_items = [
        ("Frontend &amp; AnTT", ".rt → MIR is trusted", "Unaudited research preview"),
        ("x86-model vs Silicon", "Tested, not proved", "Hardware errata excluded"),
        ("Linux Kernel", "epoll · TCP · scheduler", "Syscalls assumed faithful"),
        ("PostgreSQL &amp; TLS", "DB engine · CF Tunnel", "External process boundary"),
        ("Out of Scope", "Constant-time · OOM", "Stack/heap abort unproven"),
    ]
    tcb_svg = ""
    tx = 44
    tw = 196
    tgap = 13
    for i, (t, l1, l2) in enumerate(tcb_items):
        x = tx + i * (tw + tgap)
        tcb_svg += f"""  <rect x="{x}" y="528" width="{tw}" height="74" rx="6" fill="{p['paper']}"/>
  <rect x="{x}" y="528" width="{tw}" height="74" rx="6" fill="{p['tcb_fill']}" stroke="{p['tcb_stroke']}" stroke-width="1" stroke-dasharray="4,3"/>
  <text x="{x + tw/2}" y="552" text-anchor="middle" fill="{p['ink']}" font-size="11.5" font-weight="700" font-family="{SANS}">{t}</text>
  <text x="{x + tw/2}" y="570" text-anchor="middle" fill="{p['muted']}" font-size="8.8" font-family="{MONO}">{l1}</text>
  <text x="{x + tw/2}" y="586" text-anchor="middle" fill="{p['muted']}" font-size="8.5" font-family="{MONO}">{l2}</text>
"""

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" aria-labelledby="{slug}-title {slug}-desc">
  <title id="{slug}-title">Formal Verification Chain and Honest TCB Boundary</title>
  <desc id="{slug}-desc">Five pure-Rattle AnTT contracts compose through MIR semantics, the AnTT proof checker with zero FFI axioms, and Rattle's verified self-hosted O3 backend into a static x86-64 ELF binary, separated from an explicit external TCB boundary listing what is trusted or not proven.</desc>
{defs(slug, p, w, h)}
  <g clip-path="url(#{slug}-clip)">
    <rect width="{w}" height="{h}" fill="{p['paper']}"/>
    <rect x="0" y="76" width="{w}" height="544" fill="url(#{slug}-dots)" opacity="0.50"/>

    <!-- Header -->
    <text x="28" y="29" fill="{p['accent']}" font-size="9" font-weight="600" font-family="{MONO}" letter-spacing="0.16em">VERIFICATION CHAIN · ANTT TO X86-64 MACHINE CODE</text>
    <text x="28" y="52" fill="{p['ink']}" font-size="20" font-weight="700" font-family="{SANS}" letter-spacing="-0.02em">Proof Chain &amp; Honest Trusted Computing Base</text>
    <text x="28" y="68" fill="{p['muted']}" font-size="11" font-family="{SANS}">Every proven guarantee states both what AnTT checks mathematically and where the unverified real-world boundary begins.</text>
    <line x1="0" y1="76" x2="{w}" y2="76" stroke="{p['rule']}" stroke-width="1"/>

    <!-- Zone 1: Proven Inside Binary -->
    <rect x="28" y="98" width="1064" height="378" rx="8" fill="{p['zone_fill']}" stroke="{p['accent_border']}" stroke-width="1"/>
    <rect x="48" y="91" width="376" height="14" rx="2" fill="{p['paper']}"/>
    <text x="236" y="101" text-anchor="middle" fill="{p['accent']}" font-size="8" font-weight="600" font-family="{MONO}" letter-spacing="0.14em">PROVEN WITH 0 FFI AXIOMS · MIR → X86-64 ELF BYTES</text>

    <!-- Arrows (behind nodes) -->
{c_arrows}
    <line x1="564" y1="{bus_y}" x2="624" y2="{bus_y}" stroke="{p['accent']}" stroke-width="1.5" marker-end="url(#{slug}-arrow-accent)"/>
    <line x1="824" y1="{bus_y}" x2="884" y2="{bus_y}" stroke="{p['accent']}" stroke-width="1.5" marker-end="url(#{slug}-arrow-accent)"/>

    <!-- Edge labels -->
    {label_mask(300, 261, 56, "COMPOSE", p, "accent")}
    {label_mask(570, 261, 48, "PROVE", p, "accent")}
    {label_mask(830, 261, 48, "EMIT", p, "accent")}

    <!-- Left column: 5 contracts -->
{c_nodes}

    <!-- Main proof pipeline boxes (vertically centered at bus_y=287) -->
    {node_box(364, 219, 200, 136, "FOCAL · ANTT", "MIR + Contracts", ["requires / ensures", "specs/*.antt · proofs/", "0 proved=False · 0 holes", "no lem / ac / FFI axioms"], p, "focal")}
    {node_box(624, 219, 200, 136, "COMPILER", "Verified O3 Backend", ["Self-hosted O3 compiler", "Preserves MIR semantics", "Lowers to x86-model", "ISA + Linux process spec"], p, "backend")}
    {node_box(884, 219, 188, 136, "OUTPUT", "x86-64 ELF Bytes", ["Static binary · no glibc", "IsBuiltFrom verdict", "rattle-proofs.json", "FROM scratch ready"], p, "ok")}

    <!-- Pure-Rattle syscall isolation pill -->
    <rect x="364" y="408" width="708" height="44" rx="6" fill="{p['paper']}" stroke="{p['rule']}" stroke-width="0.9"/>
    <text x="384" y="434" fill="{p['accent']}" font-size="9" font-weight="600" font-family="{MONO}" letter-spacing="0.08em">SPECS/ALLOWS.ANTT</text>
    <text x="530" y="434" fill="{p['muted']}" font-size="9.2" font-family="{MONO}">codec: no_more · common/views/security: allocations · csprng: getrandom</text>

    <!-- Zone 2: External TCB Boundary (32px clear gap!) -->
    <rect x="28" y="508" width="1064" height="104" rx="8" fill="{p['tcb_fill']}" stroke="{p['tcb_stroke']}" stroke-width="1" stroke-dasharray="5,4"/>
    <rect x="48" y="501" width="380" height="14" rx="2" fill="{p['paper']}"/>
    <text x="238" y="511" text-anchor="middle" fill="{p['muted']}" font-size="8" font-weight="600" font-family="{MONO}" letter-spacing="0.14em">EXTERNAL TCB &amp; NOT PROVEN · EXPLICIT TRUST BOUNDARY</text>
{tcb_svg}

    <!-- Legend strip -->
    <line x1="0" y1="624" x2="{w}" y2="624" stroke="{p['rule']}" stroke-width="1"/>
    <rect x="28" y="645" width="12" height="12" rx="2" fill="{p['accent_tint']}" stroke="{p['accent']}" stroke-width="1.3"/>
    <text x="48" y="655" fill="{p['muted']}" font-size="9.5" font-family="{MONO}">AnTT proof kernel</text>
    <rect x="200" y="645" width="12" height="12" rx="2" fill="{p['node_bg']}" stroke="{p['ink']}" stroke-width="1"/>
    <text x="220" y="655" fill="{p['muted']}" font-size="9.5" font-family="{MONO}">Proven contract / stage</text>
    <rect x="408" y="645" width="12" height="12" rx="2" fill="{p['ok_tint']}" stroke="{p['ok']}" stroke-width="1.1"/>
    <text x="428" y="655" fill="{p['muted']}" font-size="9.5" font-family="{MONO}">Static verified binary</text>
    <rect x="616" y="645" width="12" height="12" rx="2" fill="{p['tcb_fill']}" stroke="{p['tcb_stroke']}" stroke-width="1" stroke-dasharray="3,2"/>
    <text x="636" y="655" fill="{p['muted']}" font-size="9.5" font-family="{MONO}">Trusted / out of scope</text>
    <text x="1092" y="655" text-anchor="end" fill="{p['muted']}" font-size="9" font-family="{MONO}">Ref: rattle/docs/THREAT_MODEL.md</text>
  </g>
  <rect x="0.5" y="0.5" width="{w-1}" height="{h-1}" rx="10" fill="none" stroke="{p['frame_border']}" stroke-width="1"/>
</svg>
"""


def render_png(svg_path: Path, png_path: Path, w: int, h: int, bg: str) -> None:
    html = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>
    *{{margin:0;padding:0;}} html,body{{width:{w}px;height:{h}px;background:{bg};overflow:hidden;}}
    svg{{display:block;width:{w}px;height:{h}px;}}
    </style></head><body>{svg_path.read_text(encoding='utf-8')}</body></html>"""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(**({"executable_path": CHROME_PATH} if CHROME_PATH else {}))
        page = browser.new_page(viewport={"width": w, "height": h}, device_scale_factor=2)
        page.set_content(html)
        page.wait_for_timeout(150)
        page.screenshot(path=str(png_path), full_page=False)
        browser.close()


def main() -> None:
    specs = [
        ("architecture", build_architecture, 1120, 696),
        ("hot-path-flow", build_hot_path, 1120, 560),
        ("verification-chain", build_verification_chain, 1120, 680),
    ]
    for name, builder, w, h in specs:
        for theme in ("light", "dark"):
            svg_text = builder(theme)
            svg_path = OUT_DIR / f"{name}-{theme}.svg"
            png_path = OUT_DIR / f"{name}-{theme}.png"
            svg_path.write_text(svg_text, encoding="utf-8")
            render_png(svg_path, png_path, w, h, palette(theme)["paper"])
            print(f"Wrote {svg_path.name} ({svg_path.stat().st_size:,} B) + {png_path.name} ({png_path.stat().st_size:,} B)")


if __name__ == "__main__":
    main()
