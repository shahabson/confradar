"""One-shot: normalize data/seed_raw/*.yaml into per-venue files in data/seed/.

- sets kind (platform for arr, journal for tacl, conference otherwise)
- normalizes tz labels and field tags
- validates: required fields, date ordering, tags, future dates carry sources
Run: python scripts/normalize_seed.py
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "seed_raw"
OUT = ROOT / "data" / "seed"
TODAY = date(2026, 8, 22)

ALLOWED_TAGS = {"NLP", "ML", "AI", "IR", "DM", "SEC"}
KIND = {"arr": "platform", "tacl": "journal"}

warnings: list[str] = []
errors: list[str] = []


def as_date(v):
    if v is None:
        return None
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v))
    except ValueError:
        return None


def check_cycle(slug: str, c: dict):
    a, s = as_date(c.get("abstract_deadline")), as_date(c.get("submission_deadline"))
    n, cr = as_date(c.get("notification")), as_date(c.get("camera_ready"))
    com = as_date(c.get("commitment_deadline"))
    name = f"{slug}/{c.get('name')}"
    if a and s and a > s:
        errors.append(f"{name}: abstract after submission")
    if s and n and s >= n:
        errors.append(f"{name}: submission not before notification")
    if n and cr and n > cr:
        errors.append(f"{name}: notification after camera-ready")
    if s and com and com <= s:
        errors.append(f"{name}: commitment not after submission")
    future = [d for d in (a, s, n, cr, com) if d and d >= TODAY]
    if future and not c.get("source_url"):
        warnings.append(f"{name}: future dates without source_url")
    if c.get("status") not in {"announced", "open", "closed", "decided", None}:
        errors.append(f"{name}: bad status {c.get('status')}")


def normalize(doc: dict) -> dict:
    slug = doc["slug"]
    doc.setdefault("kind", KIND.get(slug, "conference"))
    tags = []
    for t in doc.get("field_tags") or []:
        t = {"Data Mining": "DM", "Information Retrieval": "IR", "Web": "IR", "Statistics": "ML"}.get(t, t)
        if t not in ALLOWED_TAGS:
            warnings.append(f"{slug}: dropping unknown tag {t}")
            continue
        if t not in tags:
            tags.append(t)
    doc["field_tags"] = tags

    for e in doc.get("editions") or []:
        sd, ed = as_date(e.get("start_date")), as_date(e.get("end_date"))
        if sd and ed and sd > ed:
            errors.append(f"{slug}/{e.get('label')}: start after end")
        if e.get("status") not in {"announced", "upcoming", "completed"}:
            errors.append(f"{slug}/{e.get('label')}: bad edition status {e.get('status')}")
        for c in e.get("cycles") or []:
            c["tz_label"] = {"UTC-12": "AoE", "AoE (UTC-12)": "AoE"}.get(c.get("tz_label"), c.get("tz_label") or "AoE")
            check_cycle(slug, c)
    for c in doc.get("cycles") or []:
        c["tz_label"] = {"UTC-12": "AoE", "AoE (UTC-12)": "AoE"}.get(c.get("tz_label"), c.get("tz_label") or "AoE")
        check_cycle(slug, c)
    for req in ("slug", "acronym", "name"):
        if not doc.get(req):
            errors.append(f"{slug}: missing {req}")
    return doc


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    count = 0
    for raw in sorted(RAW.glob("*.yaml")):
        for doc in yaml.safe_load_all(raw.read_text()):
            if not doc:
                continue
            doc = normalize(doc)
            out_path = OUT / f"{doc['slug']}.yaml"
            out_path.write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, default_flow_style=False))
            count += 1
    print(f"wrote {count} venue files to {OUT}")
    for w in warnings:
        print(f"WARN  {w}")
    for e in errors:
        print(f"ERROR {e}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
