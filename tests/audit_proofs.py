#!/usr/bin/env python3
"""Static Formal Verification & Threat-Model Auditor for Rattle/AnTT repositories.

Enforces Rattle's THREAT_MODEL.md and THREAT_MODEL_DETAILS.md rules across:
  - MODULE.bazel, .bazelrc, BUILD.bazel (zero proved=False, unproved, rattle_join,
    cc_deps/rust_deps, axioms, checked=take; consistent rattle_logic ordering)
  - *.verdict.axioms (must be strictly empty when present)
  - proofs/ (strictly .antt files, zero sub-packages, zero ?holes, zero axiom/postulate)
  - specs/ and lemmas/ (zero imports of proofs/, zero axiom/postulate, Allows.antt audit)
  - src/**/*.rt (zero vacuous ensures { ⊤ }, contradictory requires { ⊥ },
    pattern-binding traps, OOM cheats, requires run ensures, unsafe/extern/asm fn,
    tab-before-`--` comment traps, Cell/MaybeUninit equality warnings)

Outputs machine-readable JSON matching bench/results.json engines.rattle.verification
plus theorem_catalog for README/diagram generation.

Usage:
  python3 tests/audit_proofs.py --self-test
  python3 tests/audit_proofs.py --root . --json-out tests/audit_report.json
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

SKIP_DIRS = {".git", ".collab", "bazel-bin", "bazel-out", "bazel-testlogs", "bazel-url-shortener-rattle", "__pycache__"}

ANTT_COMMENT_RE = re.compile(r"(?<!\t)--.*$")
HOLE_RE = re.compile(r"(?<![A-Za-z0-9_])(\?[A-Za-z_][A-Za-z0-9_'-]*|\{\!.*?\!\})")
AXIOM_DECL_RE = re.compile(r"^\s*(?:pub\s+)?(?:axiom|postulate)\b", re.MULTILINE)
SPECS_IMPORT_PROOFS_RE = re.compile(r"\b(?:from|use|mod)\s+[A-Za-z0-9_.]*\.proofs\b|\b(?:from|use)\s+proofs\b")
PROVED_FALSE_RE = re.compile(r"\bproved\s*=\s*False\b")
UNPROVED_LIST_RE = re.compile(r"\bunproved\s*=\s*\[([^\]]*)\]", re.DOTALL)
AXIOMS_LIST_RE = re.compile(r"\baxioms\s*=\s*\[([^\]]*)\]", re.DOTALL)
FOREIGN_DEPS_RE = re.compile(r"\b(?:cc_deps|rust_deps)\s*=\s*\[([^\]]*)\]", re.DOTALL)
RATTLE_JOIN_RE = re.compile(r"\brattle_join\s*\(")
CHECKED_TAKE_RE = re.compile(r"checked\s*=\s*take\b")
RATTLE_LOGIC_RE = re.compile(r"rattle_logic\s*\((.*?)\n\)", re.DOTALL)

# .rt clause & anti-cheat checks
FN_SIG_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?(?:const\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE)
ENSURES_BLOCK_RE = re.compile(r"\bensures(?:\s+[A-Za-z_][A-Za-z0-9_-]*)?\s*\{([^{}]*)\}")
REQUIRES_BLOCK_RE = re.compile(r"\brequires(?:\s+[A-Za-z_][A-Za-z0-9_-]*)?\s*\{([^{}]*)\}")
VACUOUS_BODY_RE = re.compile(r"^\s*(?:⊤|true|tt|Unit\s*\{\s*0\s*\})\s*$")
CONTRA_BODY_RE = re.compile(r"^\s*(?:⊥|false)\s*$")
OOM_CHEAT_RE = re.compile(r"\bout_of_memory\s*\(|from_elem\s*\([^,]+,\s*!0\s*\)")
REQUIRES_RUN_ENSURES_RE = re.compile(r"\brequires\s+run\s+ensures\b")
PATTERN_TRAP_CONST_RE = re.compile(r"\bSome\s+([A-Z][A-Z0-9_]{2,})\b")
PATTERN_TRAP_LIT_RE = re.compile(r"\bSome\s+(?:\d+(?:u8|u16|u32|u64|u128|usize|i8|i16|i32|i64|i128|isize)|-\d+|'[^']')")
PATTERN_TRAP_CONS_RE = re.compile(r"[A-Za-z0-9_]+∷\[\]")
TAB_DASH_RE = re.compile(r"\t--")
UNSAFE_BLOCK_RE = re.compile(r"\bunsafe\s*\{|\bunsafe\s+fn\b|\bunsafe\s+impl\b")
EXTERN_BLOCK_RE = re.compile(r"\bextern\s+(?:\"[^\"]+\"\s*)?\{")
ASM_FN_RE = re.compile(r"\basm\s+fn\b")
EQ_OPAQUE_TYPE_RE = re.compile(r"\b(?:Cell|RefCell|OnceCell|Mutex|RwLock|OnceLock|MaybeUninit)\b")
PUB_ANTT_DEF_RE = re.compile(
    r"^\s*(?:(?:abbrev|unfoldable)\s+)?pub\s+([A-Za-z_][A-Za-z0-9_'-]*)(?:\s*\{[^}]*\})?\s*:",
    re.MULTILINE,
)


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
    # Replace {- ... -} preserving newlines for line numbering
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
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())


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


def audit_repo(root: Path) -> dict[str, Any]:
    findings: list[Finding] = []
    theorem_catalog: list[dict[str, Any]] = []
    logic_orders: list[tuple[str, str]] = []
    crates: dict[str, dict[str, Any]] = {}

    proven_functions = 0
    total_functions = 0
    partial_functions = 0
    unconfined_functions = 0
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

    # Pre-scan crate roots (`src/lib.rt` / `src/main.rt`) for crate-level `#![total]`.
    crate_is_total: dict[str, bool] = {}
    for path in files:
        if path.name in ("lib.rt", "main.rt") and "src" in path.parts:
            cname = crate_name_for(path, root)
            raw = path.read_text(encoding="utf-8", errors="replace")
            if "#![total]" in raw:
                crate_is_total[cname] = True

    for path in files:
        rpath = rel_str(path, root)
        parts = path.relative_to(root).parts

        # Check stale .cache directories anywhere under repo
        if ".cache" in parts:
            findings.append(Finding("WARN", "stale-cache", rpath, 1, "AnTT .cache directory found in source tree; clean before release verdict"))

        # Check verdict axioms output files
        if path.name.endswith(".verdict.axioms"):
            content = path.read_text(encoding="utf-8", errors="replace").strip()
            if content:
                count = len([ln for ln in content.splitlines() if ln.strip()])
                axioms_count += count
                ffi_axioms += count
                findings.append(Finding("ERROR", "nonzero-verdict-axioms", rpath, 1, f"{rpath} is non-empty ({count} line(s))"))
            continue

        # Enforce proofs/ contains ONLY .antt files and no BUILD.bazel sub-package
        if "proofs" in parts:
            idx = parts.index("proofs")
            if idx + 1 < len(parts) and path.suffix != ".antt":
                findings.append(Finding("ERROR", "proofs-non-antt", rpath, 1, f"Non-.antt file inside proofs/: {rpath}"))
                continue

        # Bazel build files audit
        if path.name in ("BUILD.bazel", "BUILD", "MODULE.bazel", ".bazelrc"):
            saw_build_or_rt = True
            cname = crate_name_for(path, root)
            c = ensure_crate(cname)
            raw = path.read_text(encoding="utf-8", errors="replace")
            clean = strip_starlark_comments(raw)

            for m in PROVED_FALSE_RE.finditer(clean):
                unproved_items += 1
                c["proved_false"] += 1
                findings.append(Finding("ERROR", "proved-false", rpath, line_of(clean, m.start()), "Production target sets proved = False"))

            for m in UNPROVED_LIST_RE.finditer(clean):
                items = [x.strip() for x in m.group(1).split(",") if x.strip()]
                if items:
                    unproved_items += len(items)
                    c["unproved"] += len(items)
                    findings.append(Finding("ERROR", "unproved-modules", rpath, line_of(clean, m.start()), f"Target leaves unproved modules: {items}"))

            for m in AXIOMS_LIST_RE.finditer(clean):
                items = [x.strip() for x in m.group(1).split(",") if x.strip()]
                if items:
                    axioms_count += len(items)
                    c["axioms"] += len(items)
                    findings.append(Finding("ERROR", "declared-axioms", rpath, line_of(clean, m.start()), f"Target declares axioms: {items}"))

            for m in FOREIGN_DEPS_RE.finditer(clean):
                items = [x.strip() for x in m.group(1).split(",") if x.strip()]
                if items:
                    ffi_axioms += len(items)
                    c["ffi_deps"] += len(items)
                    findings.append(Finding("ERROR", "foreign-deps", rpath, line_of(clean, m.start()), f"Target links foreign code (downgrades to MIR-only verdict): {items}"))

            for m in RATTLE_JOIN_RE.finditer(clean):
                unproved_items += 1
                findings.append(Finding("ERROR", "rattle-join", rpath, line_of(clean, m.start()), "rattle_join always produces an unproved binary"))

            for m in CHECKED_TAKE_RE.finditer(clean):
                findings.append(Finding("ERROR", "checked-take", rpath, line_of(clean, m.start()), "--define checked=take trusts external prechecked proofs"))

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
                findings.append(Finding("ERROR", "tab-comment-trap", rpath, 1, "Tab immediately before `--` does not start an AnTT comment"))
            clean = strip_antt_comments(raw)

            in_proofs = "proofs" in parts
            in_specs = "specs" in parts
            in_lemmas = "lemmas" in parts
            if in_specs or in_lemmas:
                c["spec_files"].append(rpath)
            if in_proofs:
                c["proof_files"].append(rpath)

            for m in HOLE_RE.finditer(clean):
                unproved_items += 1
                findings.append(Finding("ERROR", "antt-hole", rpath, line_of(clean, m.start()), f"Unproved AnTT hole {m.group(0)!r}"))

            for m in AXIOM_DECL_RE.finditer(clean):
                axioms_count += 1
                c["axioms"] += 1
                findings.append(Finding("ERROR", "antt-axiom", rpath, line_of(clean, m.start()), "Direct axiom/postulate declaration found"))

            if in_specs or in_lemmas:
                for m in SPECS_IMPORT_PROOFS_RE.finditer(clean):
                    findings.append(Finding("ERROR", "spec-imports-proofs", rpath, line_of(clean, m.start()), f"spec/lemma imports proofs/: {m.group(0)!r}"))

            # Audit Allows.antt entries carefully
            if path.name == "Allows.antt":
                if re.search(r'"main"', clean):
                    findings.append(Finding("WARN", "allows-main", rpath, 1, "Allows.antt mentions 'main', which Rattle ignores (use limited_to on main)"))

            # Record pub theorem / lemma declarations (excluding Invariants.antt / Lib.antt glue)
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

            if TAB_DASH_RE.search(raw):
                findings.append(Finding("WARN", "tab-comment-trap", rpath, 1, "Tab immediately before `--` in .rt file (verify AnTT clause parsing)"))

            for m in OOM_CHEAT_RE.finditer(raw):
                findings.append(Finding("ERROR", "oom-cheat", rpath, line_of(raw, m.start()), f"Potential trivial OOM contract bypass: {m.group(0)!r}"))

            for m in REQUIRES_RUN_ENSURES_RE.finditer(raw):
                findings.append(Finding("ERROR", "requires-run-ensures", rpath, line_of(raw, m.start()), "spec ending in `requires run ensures` silently replaces #![total]/#![never_panics]"))

            for m in UNSAFE_BLOCK_RE.finditer(raw):
                findings.append(Finding("WARN", "unsafe-rust", rpath, line_of(raw, m.start()), f"Manual unsafe code requires by-hand proof review: {m.group(0)!r}"))

            for m in EXTERN_BLOCK_RE.finditer(raw):
                ffi_axioms += 1
                findings.append(Finding("ERROR", "extern-block", rpath, line_of(raw, m.start()), "Foreign extern block introduces FFI axioms"))

            for m in ASM_FN_RE.finditer(raw):
                findings.append(Finding("WARN", "asm-fn", rpath, line_of(raw, m.start()), "asm fn excludes target from Claim {0,0} independent recheck.sh"))

            for m in ENSURES_BLOCK_RE.finditer(raw):
                body = m.group(1)
                ln = line_of(raw, m.start())
                if VACUOUS_BODY_RE.match(body):
                    findings.append(Finding("ERROR", "vacuous-ensures", rpath, ln, f"Vacuous postcondition: ensures {{ {body.strip()} }}"))
                for pm in PATTERN_TRAP_CONST_RE.finditer(body):
                    findings.append(Finding("ERROR", "pattern-const-trap", rpath, ln, f"`Some {pm.group(1)}` binds a variable instead of matching constant; use `result ≡ Some types.{pm.group(1)}`"))
                for pm in PATTERN_TRAP_LIT_RE.finditer(body):
                    findings.append(Finding("ERROR", "pattern-lit-trap", rpath, ln, f"`{pm.group(0)}` binds a variable in AnTT pattern"))
                for pm in PATTERN_TRAP_CONS_RE.finditer(body):
                    findings.append(Finding("ERROR", "pattern-space-trap", rpath, ln, f"`{pm.group(0)}` lacks spaces around ∷ and parses as one variable"))
                if EQ_OPAQUE_TYPE_RE.search(body):
                    findings.append(Finding("WARN", "opaque-eq-clause", rpath, ln, "Clause references Cell/Mutex/MaybeUninit-family type (verify equality is not vacuous)"))

            for m in REQUIRES_BLOCK_RE.finditer(raw):
                body = m.group(1)
                ln = line_of(raw, m.start())
                if CONTRA_BODY_RE.match(body):
                    findings.append(Finding("ERROR", "contradictory-requires", rpath, ln, f"Contradictory precondition: requires {{ {body.strip()} }}"))
                if ".new" in body:
                    findings.append(Finding("ERROR", "requires-dot-new", rpath, ln, "`.new` inside precondition may render contract unsatisfiable"))
                for pm in PATTERN_TRAP_CONST_RE.finditer(body):
                    findings.append(Finding("ERROR", "pattern-const-trap", rpath, ln, f"`Some {pm.group(1)}` binds a variable instead of matching constant"))
                for pm in PATTERN_TRAP_LIT_RE.finditer(body):
                    findings.append(Finding("ERROR", "pattern-lit-trap", rpath, ln, f"`{pm.group(0)}` binds a variable in AnTT pattern"))

            # Count functions & attributes (#[total], #[partial], #[unconfined]), skipping #[test]
            file_is_total = "#![total]" in raw or crate_is_total.get(cname, False)
            test_mod_pos = raw.find("#[cfg(test)]")
            for fm in FN_SIG_RE.finditer(raw):
                if test_mod_pos >= 0 and fm.start() > test_mod_pos:
                    continue
                fn_name = fm.group(1)
                window_start = max(0, fm.start() - 240)
                attrs = raw[window_start : fm.start()]
                if "#[test]" in attrs:
                    continue
                total_functions += 1
                is_partial = "#[partial]" in attrs
                is_unconfined = "#[unconfined]" in attrs
                is_total = "#[total]" in attrs or (file_is_total and not is_partial and not is_unconfined)
                if is_partial:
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

    # Verify rattle_logic order consistency across crates
    unique_orders = {order for _, order in logic_orders}
    if len(unique_orders) > 1:
        findings.append(Finding("ERROR", "inconsistent-rattle-logic", "BUILD.bazel", 1, f"Multiple different rattle_logic lists across {len(logic_orders)} files"))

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
        root = Path(tmp)
        # 1. Clean crate must PASS with 0 errors and accurate counts
        clean_dir = root / "crates" / "good"
        (clean_dir / "src").mkdir(parents=True)
        (clean_dir / "specs").mkdir(parents=True)
        (clean_dir / "proofs").mkdir(parents=True)
        (clean_dir / "BUILD.bazel").write_text('rattle_library(name = "good", deps = ["@rattle//library/std"])\n', encoding="utf-8")
        (clean_dir / "src" / "lib.rt").write_text(
            "#![total]\npub fn add(a: u64, b: u64) -> u64\n  ensures { result ≡ a + b }\n{ a + b }\n",
            encoding="utf-8",
        )
        (clean_dir / "specs" / "Lib.antt").write_text("abbrev pub spec_add : ℕ → ℕ → ℕ\n", encoding="utf-8")
        (clean_dir / "proofs" / "Lib.antt").write_text("pub add-comm : (a b : ℕ) → a + b ≡ b + a\n", encoding="utf-8")
        res_clean = audit_repo(root)
        assert res_clean["audit_status"] == "PASS", res_clean
        assert res_clean["proven_functions"] == 1
        assert res_clean["antt_theorems"] == 1
        assert res_clean["axioms_count"] == 0

        # 2. Planted cheats must ALL be caught
        bad_dir = root / "crates" / "bad"
        (bad_dir / "src").mkdir(parents=True)
        (bad_dir / "specs").mkdir(parents=True)
        (bad_dir / "proofs").mkdir(parents=True)
        (bad_dir / "BUILD.bazel").write_text(
            'rattle_library(name = "bad", proved = False, unproved = ["m"], axioms = ["Prim.Axiom.lem"], cc_deps = [":c"])\n',
            encoding="utf-8",
        )
        (bad_dir / "src" / "lib.rt").write_text(
            "pub fn f(x: u8) -> Option<u8> ensures { ⊤ } { None }\n"
            "pub fn g(x: &mut u8) requires { x.new ≡ 1 } { }\n"
            "pub fn h(x: Option<u8>) ensures { Some LIMIT } { }\n"
            "pub fn oom() { std::alloc::out_of_memory(); }\n",
            encoding="utf-8",
        )
        (bad_dir / "proofs" / "notes.md").write_text("illegal\n", encoding="utf-8")
        (bad_dir / "proofs" / "Bad.antt").write_text("axiom cheat : ⊥\npub thm : ⊥ = ?hole\n", encoding="utf-8")
        (bad_dir / "specs" / "Bad.antt").write_text("from Rattle.bad.proofs.Bad use cheat\n", encoding="utf-8")
        (root / "bad.verdict.axioms").write_text("extern fn getpid() -> u32\n", encoding="utf-8")

        res_bad = audit_repo(root)
        assert res_bad["audit_status"] == "FAIL"
        rules = {v["rule"] for v in res_bad["violations"]}
        expected_rules = {
            "proved-false",
            "unproved-modules",
            "declared-axioms",
            "foreign-deps",
            "vacuous-ensures",
            "requires-dot-new",
            "pattern-const-trap",
            "oom-cheat",
            "proofs-non-antt",
            "antt-axiom",
            "antt-hole",
            "spec-imports-proofs",
            "nonzero-verdict-axioms",
        }
        missing = expected_rules - rules
        assert not missing, f"Audit missed planted violations: {missing}; got {rules}"
        print(json.dumps({"self_test": "PASS", "caught_rules": sorted(rules)}, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Static Formal Proof & Threat-Model Auditor")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--root", default=".")
    parser.add_argument("--json-out")
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    report = audit_repo(Path(args.root).resolve())
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "theorem_catalog"}, indent=2))
    return 1 if report["audit_status"] == "FAIL" else 0


if __name__ == "__main__":
    sys.exit(main())
