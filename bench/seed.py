#!/usr/bin/env python3
"""Deterministic PostgreSQL seed & key-list generator for URL shortener benchmarks.

Produces exact v2 length-prefixed SHA-256 `hashed_value` rows matching Rust `src/links.rs`,
mixing legacy 2-char `random_key` rows (ids 1..=500) and v1 4-char rows (ids 501..=rows),
with 80% plain 302 direct links and 20% rich HTML deep-link/OG links.

Zero external Python dependencies (stdlib only).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
GOLDEN_HASH_EXAMPLE = "23816ffeebf1a435bbd72fd2323da9724c70cd4f7837d81cf3a9de93f8fe185a"


def base62_encode(n: int) -> str:
    if n <= 0:
        raise ValueError(f"id must be positive, got {n}")
    chars: list[str] = []
    while n > 0:
        n, rem = divmod(n, 62)
        chars.append(ALPHABET[rem])
    return "".join(reversed(chars))


def encode_short_key(row_id: int, random_key: str) -> str:
    b62 = base62_encode(row_id)
    if len(random_key) == 4:
        return f"{random_key[:2]}{b62}{random_key[2:]}"
    if len(random_key) == 2:
        return f"{random_key[0]}{b62}{random_key[1]}"
    raise ValueError(f"invalid random_key length: {random_key!r}")


def dedupe_hash_v2(fields: dict[str, str | None]) -> str:
    """Exact replica of Rust `LinkFields::dedupe_hash` (b\"v2\\0\" + 9 length-prefixed fields)."""
    order = (
        "defaultFallbackUrl",
        "iosDeepLink",
        "iosFallbackUrl",
        "androidDeepLink",
        "androidFallbackUrl",
        "ogTitle",
        "ogDescription",
        "ogImageUrl",
        "webhookUrl",
    )
    h = hashlib.sha256()
    h.update(b"v2\x00")
    for name in order:
        val = fields.get(name)
        if val is not None:
            raw = val.encode("utf-8")
            h.update(b"\x01")
            h.update(struct.pack("<I", len(raw)))
            h.update(raw)
        else:
            h.update(b"\x00")
    return h.hexdigest()


def self_test() -> None:
    actual = dedupe_hash_v2({"defaultFallbackUrl": "https://example.com/"})
    assert actual == GOLDEN_HASH_EXAMPLE, f"hash mismatch: {actual} != {GOLDEN_HASH_EXAMPLE}"
    assert encode_short_key(1, "AZ") == "A1Z"
    assert encode_short_key(61, "AZ") == "AzZ"
    assert encode_short_key(132, "AZ") == "A28Z"
    assert encode_short_key(62, "AbXy") == "Ab10Xy"
    assert encode_short_key(12345, "AbXy") == "Ab3D7Xy"
    assert encode_short_key((1 << 63) - 1, "AbXy") == "AbAzL8n0Y58m7Xy"


def rand_key(rng: random.Random, length: int) -> str:
    return "".join(rng.choice(ALPHABET) for _ in range(length))


def pg_csv_escape(value: str | None) -> str:
    if value is None:
        return r"\N"
    return (
        value.replace("\\", "\\\\")
        .replace("\t", "\\t")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )


def build_row(row_id: int, rng: random.Random) -> tuple[str, str, dict[str, str | None], bool]:
    # Legacy 2-char random_key on ids 1..=500 (fixed golden anchors at 1, 61, 132)
    if row_id == 1:
        rk = "AZ"
    elif row_id == 61:
        rk = "AZ"
    elif row_id == 132:
        rk = "AZ"
    elif row_id <= 500:
        rk = rand_key(rng, 2)
    elif row_id == 12345:
        rk = "AbXy"
    else:
        rk = rand_key(rng, 4)

    is_rich = (row_id % 5 == 0)  # exactly 20% rich HTML, 80% plain 302
    default_url = f"https://example.com/item/{row_id}"
    if is_rich:
        fields: dict[str, str | None] = {
            "defaultFallbackUrl": default_url,
            "iosDeepLink": f"myapp://item/{row_id}",
            "iosFallbackUrl": f"https://apps.apple.com/app/id{100000 + row_id}",
            "androidDeepLink": f"myapp://android/item/{row_id}",
            "androidFallbackUrl": f"https://play.google.com/store/apps/details?id=com.example.app&r={row_id}",
            "ogTitle": f"Benchmark Item {row_id}",
            "ogDescription": f"Deterministic rich link payload for item {row_id} in URL shortener benchmark.",
            "ogImageUrl": f"https://cdn.example.com/og/{row_id % 200}.png",
            "webhookUrl": None,
        }
    else:
        fields = {"defaultFallbackUrl": default_url}

    short_key = encode_short_key(row_id, rk)
    return rk, short_key, fields, is_rich


def write_dataset(out_dir: Path, hot_rows: int, cold_rows: int, seed: int, db_url: str | None) -> None:
    self_test()
    total_rows = max(hot_rows, cold_rows)
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)

    hot_direct: list[str] = []
    hot_html: list[str] = []
    cold_direct: list[str] = []
    wrong_rk_keys: list[str] = []
    missing_id_keys: list[str] = []
    dup_payload: dict[str, str | None] | None = None
    dup_short_key = ""

    legacy_count = min(500, total_rows)
    v1_count = max(0, total_rows - legacy_count)
    rich_count = 0
    direct_count = 0

    with tempfile.NamedTemporaryFile("w", suffix=".tsv", delete=False, encoding="utf-8") as tsv:
        tsv_path = Path(tsv.name)
        for row_id in range(1, total_rows + 1):
            rk, sk, fields, is_rich = build_row(row_id, rng)
            h = dedupe_hash_v2(fields)
            if is_rich:
                rich_count += 1
            else:
                direct_count += 1

            cols = [
                str(row_id),
                rk,
                fields.get("iosDeepLink"),
                fields.get("iosFallbackUrl"),
                fields.get("androidDeepLink"),
                fields.get("androidFallbackUrl"),
                fields["defaultFallbackUrl"],
                h,
                fields.get("webhookUrl"),
                fields.get("ogTitle"),
                fields.get("ogDescription"),
                fields.get("ogImageUrl"),
                "t",
            ]
            tsv.write("\t".join(pg_csv_escape(c) for c in cols) + "\n")

            if row_id <= hot_rows:
                if is_rich:
                    hot_html.append(sk)
                else:
                    hot_direct.append(sk)
                if row_id == 501:
                    dup_payload = fields
                    dup_short_key = sk
                if len(wrong_rk_keys) < 2500 and not is_rich:
                    wrong_rk = ("zz" + rk[2:]) if len(rk) == 4 and rk[:2] != "zz" else (
                        ("yy" + rk[2:]) if len(rk) == 4 else ("z" + rk[1:] if rk[0] != "z" else "y" + rk[1:])
                    )
                    wrong_rk_keys.append(encode_short_key(row_id, wrong_rk))
            elif not is_rich:
                cold_direct.append(sk)

    # Valid-syntax IDs that do NOT exist in `urls` (for negative-cache / scan_404_mixed)
    for fake_id in range(total_rows + 1000, total_rows + 6000):
        missing_id_keys.append(encode_short_key(fake_id, "QxZw"))

    invalid_keys = [
        "ab",
        "a",
        "A0Z",
        "A01Z",
        "Ab0Xy",
        "Ab0001Xy",
        "Ab00001Xy",
        "AbAzL8n0Y58m8Xy",
        "AbAAAAAAAAAAAAXy",
        "Ab1-Xy",
        "robots.txt",
        "favicon.ico",
    ]

    # Mix for scan_404_mixed: 50% hot 302 (top 64 keys), 25% missing valid IDs, 25% wrong random_key
    scan_mixed: list[str] = []
    top_hot = hot_direct[:64] if len(hot_direct) >= 64 else hot_direct
    for i in range(4000):
        mod = i % 4
        if mod in (0, 1):
            scan_mixed.append(top_hot[i % len(top_hot)])
        elif mod == 2:
            scan_mixed.append(missing_id_keys[i % len(missing_id_keys)])
        else:
            scan_mixed.append(wrong_rk_keys[i % len(wrong_rk_keys)])

    (out_dir / "hot_direct_keys.txt").write_text("\n".join(hot_direct) + "\n", encoding="utf-8")
    (out_dir / "hot_html_keys.txt").write_text("\n".join(hot_html) + "\n", encoding="utf-8")
    (out_dir / "cold_direct_keys.txt").write_text("\n".join(cold_direct or hot_direct) + "\n", encoding="utf-8")
    (out_dir / "invalid_404_keys.txt").write_text("\n".join(invalid_keys) + "\n", encoding="utf-8")
    (out_dir / "scan_mixed_keys.txt").write_text("\n".join(scan_mixed) + "\n", encoding="utf-8")
    (out_dir / "dup_payload.json").write_text(
        json.dumps(dup_payload or {"defaultFallbackUrl": "https://example.com/item/1"}) + "\n",
        encoding="utf-8",
    )

    meta = {
        "seed": seed,
        "hot_rows": hot_rows,
        "cold_rows": cold_rows,
        "total_rows": total_rows,
        "dataset_mix": {
            "direct_302": direct_count,
            "html_200": rich_count,
            "legacy_2char": legacy_count,
            "v1_4char": v1_count,
        },
        "hot_direct_count": len(hot_direct),
        "hot_html_count": len(hot_html),
        "cold_direct_count": len(cold_direct),
        "dup_short_key": dup_short_key,
    }
    (out_dir / "seed_meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    try:
        if db_url:
            _load_into_postgres(db_url, tsv_path, total_rows)
        else:
            print(f"[seed.py] Generated {total_rows} rows (dry mode, no --db-url); metadata -> {out_dir / 'seed_meta.json'}")
    finally:
        tsv_path.unlink(missing_ok=True)


def _assert_safe_bench_db(db_url: str) -> None:
    db_name = db_url.rstrip("/").rsplit("/", 1)[-1].split("?", 1)[0]
    allowed = {"url_shortener", "url_shortener_test", "url_shortener_bench"}
    if db_name not in allowed:
        raise RuntimeError(
            f"Refusing to TRUNCATE unexpected database {db_name!r}; allowed: {sorted(allowed)}"
        )


def _load_into_postgres(db_url: str, tsv_path: Path, total_rows: int) -> None:
    _assert_safe_bench_db(db_url)
    sql = (
        "TRUNCATE TABLE urls RESTART IDENTITY;\n"
        f"\\copy urls (id, random_key, ios_deep_link, ios_fallback_url, android_deep_link, "
        f"android_fallback_url, default_fallback_url, hashed_value, webhook_url, og_title, "
        f"og_description, og_image_url, is_active) FROM '{tsv_path}' WITH (FORMAT text);\n"
        f"SELECT setval('urls_id_seq', {total_rows}, true);\n"
        "ANALYZE urls;\n"
    )
    print(f"[seed.py] Loading {total_rows} rows into PostgreSQL...")
    env = os.environ.copy()
    res = subprocess.run(
        ["psql", db_url, "-v", "ON_ERROR_STOP=1", "-q"],
        input=sql,
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )
    if res.returncode != 0:
        sys.stderr.write(res.stderr)
        raise RuntimeError(f"psql load failed (exit {res.returncode})")
    print(f"[seed.py] Seeded and ANALYZEd {total_rows} rows.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate deterministic URL shortener benchmark dataset")
    parser.add_argument("--out-dir", default="bench/data", help="Output directory for key lists and metadata")
    parser.add_argument("--rows", type=int, default=10_000, help="Primary hot/write working-set row count")
    parser.add_argument(
        "--cold-rows",
        type=int,
        default=10_000,
        help="Total seeded rows (set >= 250000 or 500000 for disjoint truly-cold DB miss runs)",
    )
    parser.add_argument("--seed", type=int, default=20261220, help="Deterministic PRNG seed")
    parser.add_argument("--db-url", default=None, help="Optional PostgreSQL URL to TRUNCATE+COPY+ANALYZE")
    parser.add_argument("--self-test", action="store_true", help="Run golden hash/codec self-test and exit")
    args = parser.parse_args()

    if args.self_test:
        self_test()
        print("seed.py self-test OK (golden v2 SHA-256 + Base62 v1/legacy vectors match Rust)")
        return

    if args.rows < 501:
        raise SystemExit("--rows must be >= 501 so both legacy 2-char and v1 4-char keys exist")
    write_dataset(Path(args.out_dir), args.rows, args.cold_rows, args.seed, args.db_url)


if __name__ == "__main__":
    main()
