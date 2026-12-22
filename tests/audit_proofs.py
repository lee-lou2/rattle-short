#!/usr/bin/env python3
"""Static Formal Verification & Threat-Model Auditor for Rattle/AnTT repositories.

Enforces Rattle's THREAT_MODEL.md and THREAT_MODEL_DETAILS.md rules across:
  - MODULE.bazel, .bazelrc, BUILD.bazel (zero proved=False or non-True proved=<var>,
    unproved, rattle_join, cc_deps/rust_deps, axioms, checked=take; consistent
    rattle_logic ordering; comment-aware Starlark lexing)
  - *.verdict.axioms (must be strictly empty when present)
  - proofs/ (strictly .antt files, zero ?holes incl. bare ?, zero axiom/postulate)
  - specs/ and lemmas/ (zero imports of proofs/ incl. ../proofs/, zero axiom/postulate,
    required Allows.antt for every crate + root)
  - src/**/*.rt (comment-aware parsing, exact per-fn attribute blocks fixing 240-char
    lookback bugs, balanced nested-brace ensures/requires/panics_only_if checks,
    zero vacuous ensures or contradictory requires, zero panics_only_if { ⊤ } in prod,
    brace-less extern "C" fn detection, unsafe budget gate --max-unsafe, .collab/ leak gate)

Usage:
  python3 tests/audit_proofs.py --self-test
  python3 tests/audit_proofs.py --root . --max-unsafe 30 --json-out tests/audit_report.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

SKIP_DIRS = {
    ".git",
    ".collab",
    "bazel-bin",
    "bazel-out",
    "bazel-testlogs",
    "bazel-url-shortener-rattle",
    "__pycache__",
}

ANTT_COMMENT_RE = re.compile(r"(?<!\t)--.*$")
HOLE_RE = re.compile(
    r"(?<![A-Za-z0-9_])(\?[A-Za-z_][A-Za-z0-9_'-]*|\{\!.*?\!\})"
    r"|(?<=[\s=(,:;\[])\?(?=[\s),:;\]\n]|$)"
)
AXIOM_DECL_RE = re.compile(r"^\s*(?:pub\s+)?(?:axiom|postulate)\b", re.MULTILINE)
SPECS_IMPORT_PROOFS_RE = re.compile(
    r"\b(?:from|use|mod)\s+(?:[A-Za-z0-9_./]*\.\.?/)*proofs\b"
    r"|\b(?:from|use|mod)\s+[A-Za-z0-9_.]*\.proofs\b"
)
PROVED_ARG_RE = re.compile(r"\bproved\s*=\s*([A-Za-z0-9_().]+)")
STARLARK_ASSIGN_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+?)\s*$", re.MULTILINE)
UNPROVED_LIST_RE = re.compile(r"\bunproved\s*=\s*\[([^\]]*)\]", re.DOTALL)
AXIOMS_LIST_RE = re.compile(r"\baxioms\s*=\s*\[([^\]]*)\]", re.DOTALL)
FOREIGN_DEPS_RE = re.compile(r"\b(?:cc_deps|rust_deps)\s*=\s*\[([^\]]*)\]", re.DOTALL)
RATTLE_JOIN_RE = re.compile(r"\brattle_join\s*\(")
CHECKED_TAKE_RE = re.compile(r"checked\s*=\s*take\b")
RATTLE_LOGIC_RE = re.compile(r"rattle_logic\s*\((.*?)\n\)", re.DOTALL)

# .rt clause & anti-cheat checks
FN_SIG_RE = re.compile(
    r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?(?:const\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)",
    re.MULTILINE,
)
CLAUSE_KW_RE = re.compile(r"\b(ensures|requires|panics_only_if)(?:\s+[A-Za-z_][A-Za-z0-9_-]*)?\s*\{")
VACUOUS_ATOM_RE = re.compile(r"^(?:⊤|true|tt|Unit\s*\{\s*0\s*\})$")
CONTRA_ATOM_RE = re.compile(r"^(?:⊥|false)$")
OOM_CHEAT_RE = re.compile(r"\bout_of_memory\s*\(|from_elem\s*\([^,]+,\s*!0\s*\)")
REQUIRES_RUN_ENSURES_RE = re.compile(r"\brequires\s+run\s+ensures\b")
PATTERN_TRAP_CONST_RE = re.compile(r"\bSome\s+([A-Z][A-Z0-9_]{2,})\b")
PATTERN_TRAP_LIT_RE = re.compile(
    r"\bSome\s+(?:\d+(?:u8|u16|u32|u64|u128|usize|i8|i16|i32|i64|i128|isize)|-\d+|'[^']')"
)
PATTERN_TRAP_CONS_RE = re.compile(r"[A-Za-z0-9_]+∷\[\]")
TAB_DASH_RE = re.compile(r"\t--")
UNSAFE_BLOCK_RE = re.compile(r"\bunsafe\s*\{|\bunsafe\s+fn\b|\bunsafe\s+impl\b")
EXTERN_BLOCK_RE = re.compile(r"\bextern\s+(?:\"[^\"]+\"\s*)?\{|\bextern\s+(?:\"[^\"]+\"\s+)?fn\b")
ASM_FN_RE = re.compile(r"\basm\s+fn\b")
EQ_OPAQUE_TYPE_RE = re.compile(r"\b(?:Cell|RefCell|OnceCell|Mutex|RwLock|OnceLock|MaybeUninit)\b")
PUB_ANTT_DEF_RE = re.compile(
    r"^\s*(?:(?:abbrev|unfoldable)\s+)?pub\s+([A-Za-z_][A-Za-z0-9_'-]*)(?:\s*\{[^}]*\})?\s*:",
    re.MULTILINE,
)
COLLAB_REF_RE = re.compile(r"\.collab/")


@dataclass
class Finding:
    severity: str  # ERROR | WARN
    rule: str
    path: str
    line: int
    message: str


def line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def strip_antt_block_comments(text: str) -> str:
    out: list[str] = []
    i = 0
    depth = 0
    n = len(text)
    while i < n:
        if text[i : i + 2] == "{-":
            depth += 1
            out.append("  ")
            i += 2
        elif text[i : i + 2] == "-}" and depth > 0:
            depth -= 1
            out.append("  ")
            i += 2
        elif depth > 0:
            out.append("\n" if text[i] == "\n" else " ")
            i += 1
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def strip_antt_comments(text: str) -> str:
    no_block = strip_antt_block_comments(text)
    lines = []
    for line in no_block.splitlines():
        # Per THREAT_MODEL_DETAILS.md: `--` after a tab does NOT start an AnTT comment!
        m = ANTT_COMMENT_RE.search(line)
        if m and line.lstrip().startswith("--"):
            lines.append("")
        elif m:
            lines.append(line[: m.start()])
        else:
            lines.append(line)
    return "\n".join(lines)


def strip_starlark_comments(text: str) -> str:
    """Comment-aware Starlark stripper that preserves `#` inside single/double/triple quotes."""
    out: list[str] = []
    i = 0
    n = len(text)
    quote: str | None = None
    while i < n:
        ch = text[i]
        if quote is not None:
            out.append(ch)
            if ch == "\\" and i + 1 < n and len(quote) == 1:
                out.append(text[i + 1])
                i += 2
                continue
            if text[i : i + len(quote)] == quote:
                if len(quote) == 3:
                    out.append(text[i + 1 : i + 3])
                    i += 3
                else:
                    i += 1
                quote = None
                continue
            i += 1
            continue
        if text[i : i + 3] in ('"""', "'''"):
            quote = text[i : i + 3]
            out.append(quote)
            i += 3
            continue
        if ch in ('"', "'"):
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "#":
            while i < n and text[i] != "\n":
                out.append(" ")
                i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def strip_rt_comments(text: str) -> str:
    """Strips `//` and nested `/* ... */` comments in `.rt` files while preserving lines and strings."""
    out: list[str] = []
    i = 0
    n = len(text)
    block_depth = 0
    in_str = False
    while i < n:
        ch = text[i]
        nxt = text[i : i + 2]
        if block_depth > 0:
            if nxt == "/*":
                block_depth += 1
                out.append("  ")
                i += 2
            elif nxt == "*/":
                block_depth -= 1
                out.append("  ")
                i += 2
            else:
                out.append("\n" if ch == "\n" else " ")
                i += 1
            continue
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if nxt == "//":
            while i < n and text[i] != "\n":
                out.append(" ")
                i += 1
            continue
        if nxt == "/*":
            block_depth = 1
            out.append("  ")
            i += 2
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        # Handle char literals without confusing Rust lifetimes ('a).
        if ch == "'" and i + 2 < n:
            if text[i + 1] == "\\" and i + 3 < n and text[i + 3] == "'":
                out.append(text[i : i + 4])
                i += 4
                continue
            if text[i + 1] != "'" and text[i + 2] == "'":
                out.append(text[i : i + 3])
                i += 3
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def extract_balanced_clauses(text: str) -> list[tuple[str, str, int, int]]:
    """Extracts (kind, body, line, start_offset) for ensures/requires/panics_only_if supporting nested `{}`."""
    clauses: list[tuple[str, str, int, int]] = []
    for m in CLAUSE_KW_RE.finditer(text):
        kind = m.group(1)
        start = m.end()
        depth = 1
        i = start
        n = len(text)
        while i < n and depth > 0:
            ch = text[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            i += 1
        if depth == 0:
            clauses.append((kind, text[start : i - 1], line_of(text, m.start()), m.start()))
    return clauses


def strip_outer_parens(expr: str) -> str:
    s = expr.strip()
    while s.startswith("(") and s.endswith(")"):
        depth = 0
        wraps = True
        for idx, ch in enumerate(s):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx < len(s) - 1:
                    wraps = False
                    break
        if wraps and depth == 0:
            s = s[1:-1].strip()
        else:
            break
    return s


def split_top_level(expr: str, seps: tuple[str, ...]) -> list[str]:
    parts: list[str] = []
    depth = 0
    start = 0
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        if ch in "([{":
            depth += 1
            i += 1
            continue
        if ch in ")]}":
            depth = max(0, depth - 1)
            i += 1
            continue
        matched = None
        if depth == 0:
            for sep in seps:
                if expr[i : i + len(sep)] == sep:
                    matched = sep
                    break
        if matched is not None:
            parts.append(expr[start:i])
            i += len(matched)
            start = i
            continue
        i += 1
    parts.append(expr[start:])
    return parts


def is_vacuous_expr(expr: str) -> bool:
    s = strip_outer_parens(expr)
    if not s:
        return True
    if VACUOUS_ATOM_RE.match(s):
        return True
    conj = split_top_level(s, ("×", "&&"))
    if len(conj) > 1 and all(is_vacuous_expr(c) for c in conj):
        return True
    # elim <x> [ | pat => body | pat2 => body2 ] where ALL branches are vacuous
    em = re.match(r"^elim\b.*\[(.*)\]$", s, re.DOTALL)
    if em:
        inner = em.group(1).strip()
        branches = [b.strip() for b in split_top_level(inner, ("|",)) if b.strip()]
        if branches and all("↦" in b and is_vacuous_expr(b.split("↦", 1)[1]) for b in branches):
            return True
    return False


def is_contradictory_expr(expr: str) -> bool:
    s = strip_outer_parens(expr)
    if CONTRA_ATOM_RE.match(s):
        return True
    conj = split_top_level(s, ("×", "&&"))
    if len(conj) > 1 and any(is_contradictory_expr(c) for c in conj):
        return True
    return False


def compute_test_ranges(clean: str) -> list[tuple[int, int]]:
    """Finds byte spans of `#[cfg(test)]` items (modules/blocks) in comment-stripped `.rt`."""
    ranges: list[tuple[int, int]] = []
    for m in re.finditer(r"#\[\s*cfg\s*\(\s*test\s*\)\s*\]", clean):
        pos = m.end()
        n = len(clean)
        # Skip whitespace / additional attributes / item header until `{` or `;`.
        while pos < n and clean[pos] not in "{;":
            pos += 1
        if pos >= n:
            continue
        if clean[pos] == ";":
            ranges.append((m.start(), pos + 1))
            continue
        depth = 1
        i = pos + 1
        while i < n and depth > 0:
            if clean[i] == "{":
                depth += 1
            elif clean[i] == "}":
                depth -= 1
            i += 1
        ranges.append((m.start(), i))
    return ranges


def in_any_range(pos: int, ranges: list[tuple[int, int]]) -> bool:
    return any(s <= pos < e for s, e in ranges)


def extract_preceding_attrs(clean: str, fn_start: int) -> str:
    """Walks strictly backwards over contiguous `#[...]` attributes attached to one `fn`."""
    line_start = clean.rfind("\n", 0, fn_start) + 1
    prefix_same_line = clean[line_start:fn_start]
    attrs: list[str] = []
    if "#[" in prefix_same_line:
        attrs.append(prefix_same_line)
    # Walk backwards over preceding non-empty lines that are strictly attributes (`#[...]`).
    pos = line_start
    while pos > 0:
        prev_nl = clean.rfind("\n", 0, pos - 1)
        prev_line_start = prev_nl + 1
        line = clean[prev_line_start : pos - 1].strip()
        if not line:
            pos = prev_line_start
            continue
        if line.startswith("#[") and line.endswith("]"):
            attrs.append(line)
            pos = prev_line_start
            continue
        # Multi-line attribute ending with `]`
        if line.endswith("]"):
            # Search back up to 200 bytes for matching `#[`
            open_pos = clean.rfind("#[", max(0, prev_line_start - 200), pos)
            if open_pos >= 0 and clean[open_pos : prev_line_start].count(";") == 0:
                attrs.append(clean[open_pos:pos])
                pos = clean.rfind("\n", 0, open_pos) + 1
                continue
        break
    return "\n".join(reversed(attrs))


def iter_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("bazel-"))
        for fname in sorted(filenames):
            files.append(Path(dirpath) / fname)
    return files


def rel_str(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def crate_name_for(path: Path, root: Path) -> str:
    rel = path.relative_to(root)
    parts = rel.parts
    if len(parts) >= 2 and parts[0] == "crates":
        return parts[1]
    return "root"


def audit_repo(root: Path, max_unsafe: int = 30) -> dict[str, Any]:
    findings: list[Finding] = []
    theorem_catalog: list[dict[str, Any]] = []
    logic_orders: list[tuple[str, str]] = []
    crates: dict[str, dict[str, Any]] = {}

    proven_functions = 0
    total_functions = 0
    partial_functions = 0
    unconfined_functions = 0
    unsafe_count = 0
    antt_theorems = 0
    axioms_count = 0
    ffi_axioms = 0
    unproved_items = 0
    saw_build_or_rt = False

    def ensure_crate(name: str) -> dict[str, Any]:
        if name not in crates:
            crates[name] = {
                "crate": name,
                "rt_files": [],
                "spec_files": [],
                "proof_files": [],
                "has_allows_antt": False,
                "total_fns": 0,
                "partial_fns": 0,
                "unconfined_fns": 0,
                "antt_theorems": 0,
                "proved_false": 0,
                "unproved": 0,
                "axioms": 0,
                "ffi_deps": 0,
            }
        return crates[name]

    files = iter_files(root)

    # Pre-scan crate roots (`src/lib.rt` / `src/main.rt`) for comment-stripped `#![total]`.
    crate_is_total: dict[str, bool] = {}
    for path in files:
        if path.name in ("lib.rt", "main.rt") and "src" in path.parts:
            cname = crate_name_for(path, root)
            raw = path.read_text(encoding="utf-8", errors="replace")
            clean = strip_rt_comments(raw)
            if re.search(r"#!\[\s*total\s*\]", clean):
                crate_is_total[cname] = True

    for path in files:
        rpath = rel_str(path, root)
        rel_parts = path.relative_to(root).parts

        # Check stale .cache directories anywhere under repo
        if ".cache" in rel_parts:
            findings.append(
                Finding("WARN", "stale-cache", rpath, 1, "AnTT .cache directory found in source tree; clean before release verdict")
            )

        # Check verdict axioms output files
        if path.name.endswith(".verdict.axioms") or path.name.endswith(".axioms"):
            content = path.read_text(encoding="utf-8", errors="replace").strip()
            if content:
                count = len([ln for ln in content.splitlines() if ln.strip()])
                axioms_count += count
                ffi_axioms += count
                findings.append(
                    Finding("ERROR", "nonzero-verdict-axioms", rpath, 1, f"{rpath} is non-empty ({count} line(s))")
                )
            continue

        # Enforce proofs/ contains ONLY .antt files and no BUILD.bazel sub-package
        if "proofs" in rel_parts:
            idx = rel_parts.index("proofs")
            if idx + 1 < len(rel_parts) and path.suffix != ".antt":
                findings.append(Finding("ERROR", "proofs-non-antt", rpath, 1, f"Non-.antt file inside proofs/: {rpath}"))
                continue

        # Bazel build files audit
        if path.name in ("BUILD.bazel", "BUILD", "MODULE.bazel", ".bazelrc"):
            saw_build_or_rt = True
            cname = crate_name_for(path, root)
            c = ensure_crate(cname)
            raw = path.read_text(encoding="utf-8", errors="replace")
            clean = strip_starlark_comments(raw)

            # Track top-level Starlark assignments to catch `P = False; ... proved = P`.
            assigns: dict[str, str] = {}
            for am in STARLARK_ASSIGN_RE.finditer(clean):
                assigns[am.group(1)] = am.group(2)

            for m in PROVED_ARG_RE.finditer(clean):
                val = m.group(1).strip()
                resolved = assigns.get(val, val)
                if resolved != "True":
                    unproved_items += 1
                    c["proved_false"] += 1
                    findings.append(
                        Finding(
                            "ERROR",
                            "proved-false",
                            rpath,
                            line_of(clean, m.start()),
                            f"Production target sets proved = {val} (resolved: {resolved})",
                        )
                    )

            for m in UNPROVED_LIST_RE.finditer(clean):
                items = [x.strip() for x in m.group(1).split(",") if x.strip()]
                if items:
                    unproved_items += len(items)
                    c["unproved"] += len(items)
                    findings.append(
                        Finding("ERROR", "unproved-modules", rpath, line_of(clean, m.start()), f"Target leaves unproved modules: {items}")
                    )

            for m in AXIOMS_LIST_RE.finditer(clean):
                items = [x.strip() for x in m.group(1).split(",") if x.strip()]
                if items:
                    axioms_count += len(items)
                    c["axioms"] += len(items)
                    findings.append(
                        Finding("ERROR", "declared-axioms", rpath, line_of(clean, m.start()), f"Target declares axioms: {items}")
                    )

            for m in FOREIGN_DEPS_RE.finditer(clean):
                items = [x.strip() for x in m.group(1).split(",") if x.strip()]
                if items:
                    ffi_axioms += len(items)
                    c["ffi_deps"] += len(items)
                    findings.append(
                        Finding(
                            "ERROR",
                            "foreign-deps",
                            rpath,
                            line_of(clean, m.start()),
                            f"Target links foreign code (downgrades to MIR-only verdict): {items}",
                        )
                    )

            for m in RATTLE_JOIN_RE.finditer(clean):
                unproved_items += 1
                findings.append(
                    Finding("ERROR", "rattle-join", rpath, line_of(clean, m.start()), "rattle_join always produces an unproved binary")
                )

            for m in CHECKED_TAKE_RE.finditer(clean):
                findings.append(
                    Finding("ERROR", "checked-take", rpath, line_of(clean, m.start()), "--define checked=take trusts external prechecked proofs")
                )

            for m in RATTLE_LOGIC_RE.finditer(clean):
                norm = re.sub(r"\s+", " ", m.group(1)).strip()
                logic_orders.append((rpath, norm))
            continue

        # .antt files audit (specs/, lemmas/, proofs/)
        if path.suffix == ".antt":
            saw_build_or_rt = True
            cname = crate_name_for(path, root)
            c = ensure_crate(cname)
            raw = path.read_text(encoding="utf-8", errors="replace")
            if TAB_DASH_RE.search(raw):
                findings.append(
                    Finding("ERROR", "tab-comment-trap", rpath, 1, "Tab immediately before `--` does not start an AnTT comment")
                )
            clean = strip_antt_comments(raw)

            in_proofs = "proofs" in rel_parts
            in_specs = "specs" in rel_parts
            in_lemmas = "lemmas" in rel_parts
            if in_specs or in_lemmas:
                c["spec_files"].append(rpath)
            if in_proofs:
                c["proof_files"].append(rpath)

            for m in COLLAB_REF_RE.finditer(raw):
                findings.append(
                    Finding("ERROR", "collab-leak", rpath, line_of(raw, m.start()), "Production .antt file references `.collab/`")
                )

            for m in HOLE_RE.finditer(clean):
                hole = m.group(0).strip()
                unproved_items += 1
                findings.append(
                    Finding("ERROR", "antt-hole", rpath, line_of(clean, m.start()), f"Unproved AnTT hole {hole!r}")
                )

            for m in AXIOM_DECL_RE.finditer(clean):
                axioms_count += 1
                c["axioms"] += 1
                findings.append(
                    Finding("ERROR", "antt-axiom", rpath, line_of(clean, m.start()), "Direct axiom/postulate declaration found")
                )

            if in_specs or in_lemmas:
                for m in SPECS_IMPORT_PROOFS_RE.finditer(clean):
                    findings.append(
                        Finding("ERROR", "spec-imports-proofs", rpath, line_of(clean, m.start()), f"spec/lemma imports proofs/: {m.group(0)!r}")
                    )

            if path.name == "Allows.antt" and in_specs:
                c["has_allows_antt"] = True
                if re.search(r'"main"', clean):
                    findings.append(
                        Finding("WARN", "allows-main", rpath, 1, "Allows.antt mentions 'main', which Rattle ignores (use limited_to or '')")
                    )

            if in_proofs and path.name != "Invariants.antt":
                for m in PUB_ANTT_DEF_RE.finditer(clean):
                    tname = m.group(1)
                    if tname in ("default_tactic",):
                        continue
                    antt_theorems += 1
                    c["antt_theorems"] += 1
                    spec_guess = rpath.replace("/proofs/", "/specs/")
                    theorem_catalog.append({
                        "crate": cname,
                        "name": tname,
                        "kind": "theorem",
                        "rt_path": "",
                        "spec_path": spec_guess if (root / spec_guess).exists() else "",
                        "proof_path": rpath,
                        "axioms": 0,
                        "proved": True,
                    })
            continue

        # .rt files audit
        if path.suffix == ".rt":
            saw_build_or_rt = True
            cname = crate_name_for(path, root)
            c = ensure_crate(cname)
            c["rt_files"].append(rpath)
            raw = path.read_text(encoding="utf-8", errors="replace")
            clean = strip_rt_comments(raw)
            is_test_file = path.name == "tests.rt"
            test_ranges = compute_test_ranges(clean)

            if TAB_DASH_RE.search(raw):
                findings.append(
                    Finding("WARN", "tab-comment-trap", rpath, 1, "Tab immediately before `--` in .rt file (verify AnTT clause parsing)")
                )

            if not is_test_file:
                for m in COLLAB_REF_RE.finditer(raw):
                    findings.append(
                        Finding("ERROR", "collab-leak", rpath, line_of(raw, m.start()), "Production .rt file references `.collab/`")
                    )

            for m in OOM_CHEAT_RE.finditer(clean):
                findings.append(
                    Finding("ERROR", "oom-cheat", rpath, line_of(clean, m.start()), f"Potential trivial OOM contract bypass: {m.group(0)!r}")
                )

            for m in REQUIRES_RUN_ENSURES_RE.finditer(clean):
                findings.append(
                    Finding("ERROR", "requires-run-ensures", rpath, line_of(clean, m.start()), "spec ending in `requires run ensures` silently replaces #![total]/#![never_panics]")
                )

            for m in UNSAFE_BLOCK_RE.finditer(clean):
                unsafe_count += 1
                findings.append(
                    Finding("WARN", "unsafe-rust", rpath, line_of(clean, m.start()), f"Manual unsafe code requires by-hand proof review: {m.group(0)!r}")
                )

            for m in EXTERN_BLOCK_RE.finditer(clean):
                ffi_axioms += 1
                findings.append(
                    Finding("ERROR", "extern-block", rpath, line_of(clean, m.start()), f"Foreign extern declaration introduces FFI axioms: {m.group(0)!r}")
                )

            for m in ASM_FN_RE.finditer(clean):
                findings.append(
                    Finding("WARN", "asm-fn", rpath, line_of(clean, m.start()), "asm fn excludes target from Claim {0,0} independent recheck.sh")
                )

            # Balanced nested-brace clause checks
            for kind, body, ln, offset in extract_balanced_clauses(clean):
                in_test = is_test_file or in_any_range(offset, test_ranges)
                if kind == "ensures":
                    if is_vacuous_expr(body):
                        findings.append(
                            Finding("ERROR", "vacuous-ensures", rpath, ln, f"Vacuous postcondition: ensures {{ {body.strip()} }}")
                        )
                    for pm in PATTERN_TRAP_CONST_RE.finditer(body):
                        findings.append(
                            Finding("ERROR", "pattern-const-trap", rpath, ln, f"`Some {pm.group(1)}` binds a variable instead of matching constant; use `result ≡ Some types.{pm.group(1)}`")
                        )
                    for pm in PATTERN_TRAP_LIT_RE.finditer(body):
                        findings.append(
                            Finding("ERROR", "pattern-lit-trap", rpath, ln, f"`{pm.group(0)}` binds a variable in AnTT pattern")
                        )
                    for pm in PATTERN_TRAP_CONS_RE.finditer(body):
                        findings.append(
                            Finding("ERROR", "pattern-space-trap", rpath, ln, f"`{pm.group(0)}` lacks spaces around ∷ and parses as one variable")
                        )
                    if EQ_OPAQUE_TYPE_RE.search(body):
                        findings.append(
                            Finding("WARN", "opaque-eq-clause", rpath, ln, "Clause references Cell/Mutex/MaybeUninit-family type (verify equality is not vacuous)")
                        )
                elif kind == "requires":
                    if is_contradictory_expr(body):
                        findings.append(
                            Finding("ERROR", "contradictory-requires", rpath, ln, f"Contradictory precondition: requires {{ {body.strip()} }}")
                        )
                    if ".new" in body:
                        findings.append(
                            Finding("ERROR", "requires-dot-new", rpath, ln, "`.new` inside precondition may render contract unsatisfiable")
                        )
                    for pm in PATTERN_TRAP_CONST_RE.finditer(body):
                        findings.append(
                            Finding("ERROR", "pattern-const-trap", rpath, ln, f"`Some {pm.group(1)}` binds a variable instead of matching constant")
                        )
                    for pm in PATTERN_TRAP_LIT_RE.finditer(body):
                        findings.append(
                            Finding("ERROR", "pattern-lit-trap", rpath, ln, f"`{pm.group(0)}` binds a variable in AnTT pattern")
                        )
                elif kind == "panics_only_if":
                    if not in_test and is_vacuous_expr(body):
                        findings.append(
                            Finding("ERROR", "panics-only-if-top", rpath, ln, f"Unbounded panic contract in non-test code: panics_only_if {{ {body.strip()} }}")
                        )

            # Count functions & attributes strictly from each fn's own attribute block.
            file_is_total = bool(re.search(r"#!\[\s*total\s*\]", clean)) or crate_is_total.get(cname, False)
            for fm in FN_SIG_RE.finditer(clean):
                if is_test_file or in_any_range(fm.start(), test_ranges):
                    continue
                fn_name = fm.group(1)
                attrs = extract_preceding_attrs(clean, fm.start())
                if re.search(r"#\[\s*test\s*\]", attrs):
                    continue
                total_functions += 1
                is_partial = bool(re.search(r"#\[\s*partial\s*\]", attrs))
                is_unconfined = bool(re.search(r"#\[\s*unconfined\s*\]", attrs))
                is_total_attr = bool(re.search(r"#\[\s*total\s*\]", attrs))
                # Explicit #[partial] / #[unconfined] ALWAYS overrides file/crate #![total].
                is_total = (is_total_attr or file_is_total) and not is_partial and not is_unconfined
                if is_partial or is_unconfined:
                    partial_functions += 1
                    c["partial_fns"] += 1
                if is_unconfined:
                    unconfined_functions += 1
                    c["unconfined_fns"] += 1
                if is_total:
                    proven_functions += 1
                    c["total_fns"] += 1
                    theorem_catalog.append({
                        "crate": cname,
                        "name": fn_name,
                        "kind": "total_fn",
                        "rt_path": rpath,
                        "spec_path": "",
                        "proof_path": "",
                        "axioms": 0,
                        "proved": True,
                    })

    # Enforce specs/Allows.antt presence for every crate with .rt files (including root).
    for cname, cdata in sorted(crates.items()):
        if cdata["rt_files"] and not cdata["has_allows_antt"]:
            expected_path = "specs/Allows.antt" if cname == "root" else f"crates/{cname}/specs/Allows.antt"
            findings.append(
                Finding("ERROR", "missing-allows-antt", expected_path, 1, f"Crate {cname!r} is missing {expected_path}")
            )

    # Enforce unsafe budget gate.
    if unsafe_count > max_unsafe:
        findings.append(
            Finding(
                "ERROR",
                "unsafe-budget-exceeded",
                ".",
                1,
                f"unsafe occurrences ({unsafe_count}) exceed budget --max-unsafe ({max_unsafe})",
            )
        )

    # Verify rattle_logic order consistency across crates.
    unique_orders = {order for _, order in logic_orders}
    if len(unique_orders) > 1:
        findings.append(
            Finding("ERROR", "inconsistent-rattle-logic", "BUILD.bazel", 1, f"Multiple different rattle_logic lists across {len(logic_orders)} files")
        )

    errors = [f for f in findings if f.severity == "ERROR"]
    warnings = [f for f in findings if f.severity == "WARN"]

    if not saw_build_or_rt:
        status = "PENDING"
    elif errors:
        status = "FAIL"
    else:
        status = "PASS"

    return {
        "engine": "rattle",
        "audit_status": status,
        "proven_functions": proven_functions,
        "total_functions": total_functions,
        "partial_functions": partial_functions,
        "unconfined_functions": unconfined_functions,
        "unsafe_count": unsafe_count,
        "max_unsafe": max_unsafe,
        "antt_theorems": antt_theorems,
        "axioms_count": axioms_count,
        "ffi_axioms": ffi_axioms,
        "unproved_items": unproved_items,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "crates": sorted(crates.values(), key=lambda x: x["crate"]),
        "violations": [asdict(f) for f in errors],
        "warnings": [asdict(f) for f in warnings],
        "theorem_catalog": theorem_catalog,
    }


def self_test() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        # 1. Clean crate (including # in string name & Allows.antt & long doc comment before #[partial])
        root = Path(tmp) / "clean"
        clean_dir = root / "crates" / "good"
        (clean_dir / "src").mkdir(parents=True)
        (clean_dir / "specs").mkdir(parents=True)
        (clean_dir / "proofs").mkdir(parents=True)
        (clean_dir / "BUILD.bazel").write_text(
            'rattle_library(name = "good#1", proved = True, deps = ["@rattle//library/std"])\n',
            encoding="utf-8",
        )
        (clean_dir / "specs" / "Allows.antt").write_text(
            'abbrev pub allowances = [ ("", allocations) ]\n',
            encoding="utf-8",
        )
        (clean_dir / "src" / "lib.rt").write_text(
            "#![total]\n"
            "#[total]\n"
            "pub fn add(a: u64, b: u64) -> u64\n  ensures { result ≡ a + b }\n{ a + b }\n"
            "/// " + ("x" * 300) + "\n"
            "#[partial]\n"
            "#[never_panics]\n"
            "pub fn peek_after_total(a: u64) -> u64 { a }\n"
            "#[cfg(test)]\n"
            "mod tests {\n"
            "  #[test]\n"
            "  fn t() panics_only_if { ⊤ } { }\n"
            "}\n",
            encoding="utf-8",
        )
        (clean_dir / "specs" / "Lib.antt").write_text("abbrev pub spec_add : ℕ → ℕ → ℕ\n", encoding="utf-8")
        (clean_dir / "proofs" / "Lib.antt").write_text("pub add-comm : (a b : ℕ) → a + b ≡ b + a\n", encoding="utf-8")
        res_clean = audit_repo(root, max_unsafe=0)
        assert res_clean["audit_status"] == "PASS", res_clean
        assert res_clean["proven_functions"] == 1, res_clean
        assert res_clean["partial_functions"] == 1, res_clean
        assert res_clean["proven_functions"] + res_clean["partial_functions"] == res_clean["total_functions"]
        assert res_clean["antt_theorems"] == 1
        assert res_clean["axioms_count"] == 0

        # 2. Planted cheats covering ALL previously reproduced bypasses MUST be caught!
        bad_root = Path(tmp) / "bad"
        bad_dir = bad_root / "crates" / "bad"
        (bad_dir / "src").mkdir(parents=True)
        (bad_dir / "specs").mkdir(parents=True)
        (bad_dir / "proofs").mkdir(parents=True)
        (bad_dir / "BUILD.bazel").write_text(
            'FLAG = False\n'
            'rattle_library(name = "a#b", proved = False, unproved = ["m"], axioms = ["Prim.Axiom.lem"], cc_deps = [":c"])\n'
            'rattle_library(name = "indirect", proved = FLAG)\n',
            encoding="utf-8",
        )
        (bad_dir / "src" / "lib.rt").write_text(
            '// #![total]\n'
            '// see .collab/SECRET.md\n'
            'extern "C" fn sneaked();\n'
            "pub fn f1(x: u8) -> Option<u8> ensures { (⊤) } { None }\n"
            "pub fn f2(x: Option<u8>) ensures { elim x [ | Some _ ↦ ⊤ | None ↦ ⊤ ] } { }\n"
            "pub fn f3() ensures { ⊤ × ⊤ } { }\n"
            "pub fn f4() requires { ⊥ × true } { }\n"
            "#[partial]\npub fn f5() panics_only_if { ⊤ } { }\n"
            "pub fn g(x: &mut u8) requires { x.new ≡ 1 } { }\n"
            "pub fn h(x: Option<u8>) ensures { Some LIMIT } { }\n"
            "pub fn u() { unsafe { } }\n"
            "pub fn oom() { std::alloc::out_of_memory(); }\n",
            encoding="utf-8",
        )
        (bad_dir / "proofs" / "notes.md").write_text("illegal\n", encoding="utf-8")
        (bad_dir / "proofs" / "Bad.antt").write_text(
            "axiom cheat : ⊥\npub thm : ⊥ = ?hole\npub thm2 : ℕ = ?\n",
            encoding="utf-8",
        )
        (bad_dir / "specs" / "Bad.antt").write_text(
            "from Rattle.bad.proofs.Bad use cheat\nfrom ../proofs/Bad use thm\n",
            encoding="utf-8",
        )
        (bad_root / "bad.verdict.axioms").write_text("extern fn getpid() -> u32\n", encoding="utf-8")

        res_bad = audit_repo(bad_root, max_unsafe=0)
        assert res_bad["audit_status"] == "FAIL"
        rules = {v["rule"] for v in res_bad["violations"]}
        expected_rules = {
            "proved-false",
            "unproved-modules",
            "declared-axioms",
            "foreign-deps",
            "vacuous-ensures",
            "contradictory-requires",
            "panics-only-if-top",
            "requires-dot-new",
            "pattern-const-trap",
            "oom-cheat",
            "extern-block",
            "collab-leak",
            "missing-allows-antt",
            "unsafe-budget-exceeded",
            "proofs-non-antt",
            "antt-axiom",
            "antt-hole",
            "spec-imports-proofs",
            "nonzero-verdict-axioms",
        }
        missing = expected_rules - rules
        assert not missing, f"Audit missed planted violations: {missing}; got {rules}"
        # Confirm vacuous checks caught all 3 forms (nested parens, elim-all-top, conj-top).
        vac_msgs = [v["message"] for v in res_bad["violations"] if v["rule"] == "vacuous-ensures"]
        assert len(vac_msgs) == 3, f"Expected 3 vacuous ensures, got {vac_msgs}"
        # Confirm bare `?` and `?hole` both caught.
        hole_msgs = [v["message"] for v in res_bad["violations"] if v["rule"] == "antt-hole"]
        assert len(hole_msgs) == 2, f"Expected 2 AnTT holes, got {hole_msgs}"
        # Confirm `#![total]` inside comment did NOT inflate proven_functions.
        assert res_bad["proven_functions"] == 0, res_bad
        # Confirm indirect proved=FLAG and hash-in-string proved=False both caught.
        pf_msgs = [v["message"] for v in res_bad["violations"] if v["rule"] == "proved-false"]
        assert len(pf_msgs) == 2, f"Expected 2 proved-false violations, got {pf_msgs}"
        print(json.dumps({"self_test": "PASS", "caught_rules": sorted(rules)}, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Static Formal Proof & Threat-Model Auditor")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--root", default=".")
    parser.add_argument("--max-unsafe", type=int, default=30)
    parser.add_argument("--json-out")
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    report = audit_repo(Path(args.root).resolve(), max_unsafe=args.max_unsafe)
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "theorem_catalog"}, indent=2))
    return 1 if report["audit_status"] == "FAIL" else 0


if __name__ == "__main__":
    sys.exit(main())
