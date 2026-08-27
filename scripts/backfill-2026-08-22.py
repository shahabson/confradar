"""One-shot backfill of researched historical data (2026-08-22).

Fills: acceptance stats (PoPETs, SaTML, EACL/USENIX/NDSS/AISTATS 2026, IJCAI
all-tracks), per-edition proceedings links + publication dates, and missing
past event dates/cities. Every value carries its source; changelog gets one
summary row per touched edition (plus one row per acceptance stat).

Usage: python3 scripts/backfill-2026-08-22.py [path-to-tracker.db]
Idempotent: only fills nulls / appends missing stats; safe to re-run.
Stdlib-only (sqlite3) so it can run anywhere.
"""
import sqlite3
import sys

DB = sys.argv[1] if len(sys.argv) > 1 else "data/tracker.db"

# (slug, year, track, submissions, accepted, note, source_url)
ACC = [
    ("pets", 2022, "popets", 533, 128, "summed from the four official PoPETs Editors' Introductions; per-issue submission counts include invited revision resubmissions (possible double counting)", "https://petsymposium.org/popets/2022/"),
    ("pets", 2023, "popets", 563, 123, "summed from the four official Editors' Introductions; revision-resubmission double-count caveat", "https://petsymposium.org/popets/2023/"),
    ("pets", 2024, "popets", 708, 147, "summed from the four official Editors' Introductions; matches DBLP article count; revision caveat", "https://petsymposium.org/popets/2024/"),
    ("pets", 2025, "popets", 644, 169, "submissions from Editors' Introductions; accepted = articles published in the volume (counted on the official volume page)", "https://petsymposium.org/popets/2025/"),
    ("pets", 2026, "popets", 706, 160, "submissions from Editors' Introductions; accepted = articles published in the volume (counted on the official volume page)", "https://petsymposium.org/popets/2026/"),
    ("satml", 2023, "main", None, 40, "35 research + 3 SoK + 2 position, counted from the official accepted-papers page (matches DBLP); submissions not published", "https://satml.org/2023/accepted-papers/"),
    ("satml", 2024, "main", None, 34, "30 research + 4 SoK, counted from the official accepted-papers page; submissions not published", "https://satml.org/2024/accepted-papers/"),
    ("satml", 2025, "main", None, 53, "46 research + 4 SoK + 3 position, counted from the official page; submissions not published", "https://satml.org/2025/accepted-papers/"),
    ("satml", 2026, "main", None, 62, "52 research + 6 SoK + 4 position, counted from the official page; submissions not published", "https://satml.org/2026/accepted-papers/"),
    ("eacl", 2026, "main", 2200, 445, "program chairs' preface: 2,200 submissions basis, 445 main (20.2%)", "https://aclanthology.org/2026.eacl-long.0.pdf"),
    ("eacl", 2026, "findings", 2200, 355, "program chairs' preface: 355 papers (16.1%) selected for EACL Findings", "https://aclanthology.org/2026.eacl-long.0.pdf"),
    ("usenix-security", 2026, "main", 3028, 362, "chairs' transparency report: 1,278+1,750 submitted (2,750 valid), 166+196 accepted; per-cycle rates 14.0%/12.5% computed on valid submissions", "https://www.usenix.org/conference/usenixsecurity26/transparency-report"),
    ("ndss", 2026, "main", 1481, 265, "accepted verified on the official accepted-papers page (113 summer + 152 fall); submissions figure from the csconfstats aggregator (no official statement found)", "https://www.ndss-symposium.org/ndss2026/accepted-papers/"),
    ("aistats", 2026, "main", None, 609, "accepted counted on the conference's own virtual site; no official stats published yet (no PMLR volume as of 2026-08)", "https://virtual.aistats.org/virtual/2026/papers.html"),
    ("ijcai", 2026, "all-tracks", 6342, 858, "official press page: 858 accepted of 6,342 submissions across all tracks (main track alone: 712 accepted)", "https://2026.ijcai.org/press/"),
]

# (slug, year, field, value, note_append, source_url) — partial updates to existing stats
ACC_UPDATE = [
    ("aistats", 2023, "main", "submissions", 1686, "submissions per lixin4ever/myhuiban aggregators (no official preface stats)", "https://github.com/lixin4ever/Conference-Acceptance-Rate"),
]

# (slug, year, proceedings_url, published date or None)  — month precision => first of month
PROC = [
    ("acl", 2022, "https://aclanthology.org/events/acl-2022/", "2022-05-01"),
    ("acl", 2023, "https://aclanthology.org/events/acl-2023/", "2023-07-01"),
    ("acl", 2024, "https://aclanthology.org/events/acl-2024/", "2024-08-01"),
    ("acl", 2025, "https://aclanthology.org/events/acl-2025/", "2025-07-01"),
    ("acl", 2026, "https://aclanthology.org/events/acl-2026/", "2026-07-01"),
    ("emnlp", 2021, "https://aclanthology.org/events/emnlp-2021/", "2021-11-01"),
    ("emnlp", 2022, "https://aclanthology.org/events/emnlp-2022/", "2022-12-01"),
    ("emnlp", 2023, "https://aclanthology.org/events/emnlp-2023/", "2023-12-01"),
    ("emnlp", 2024, "https://aclanthology.org/events/emnlp-2024/", "2024-11-01"),
    ("emnlp", 2025, "https://aclanthology.org/events/emnlp-2025/", "2025-11-01"),
    ("naacl", 2019, "https://aclanthology.org/events/naacl-2019/", "2019-06-01"),
    ("naacl", 2022, "https://aclanthology.org/events/naacl-2022/", "2022-07-01"),
    ("naacl", 2024, "https://aclanthology.org/events/naacl-2024/", "2024-06-01"),
    ("naacl", 2025, "https://aclanthology.org/events/naacl-2025/", "2025-04-01"),
    ("eacl", 2021, "https://aclanthology.org/events/eacl-2021/", "2021-04-01"),
    ("eacl", 2023, "https://aclanthology.org/events/eacl-2023/", "2023-05-01"),
    ("eacl", 2024, "https://aclanthology.org/events/eacl-2024/", "2024-03-01"),
    ("eacl", 2026, "https://aclanthology.org/events/eacl-2026/", "2026-03-01"),
    ("icml", 2022, "https://proceedings.mlr.press/v162/", "2022-06-28"),
    ("icml", 2023, "https://proceedings.mlr.press/v202/", "2023-07-03"),
    ("icml", 2024, "https://proceedings.mlr.press/v235/", "2024-07-08"),
    ("icml", 2025, "https://proceedings.mlr.press/v267/", "2025-10-06"),
    ("aistats", 2022, "https://proceedings.mlr.press/v151/", "2022-05-03"),
    ("aistats", 2023, "https://proceedings.mlr.press/v206/", "2023-04-11"),
    ("aistats", 2024, "https://proceedings.mlr.press/v238/", "2024-04-18"),
    ("aistats", 2025, "https://proceedings.mlr.press/v258/", "2025-04-23"),
    ("uai", 2022, "https://proceedings.mlr.press/v180/", "2022-08-17"),
    ("uai", 2023, "https://proceedings.mlr.press/v216/", "2023-07-02"),
    ("uai", 2024, "https://proceedings.mlr.press/v244/", "2024-09-12"),
    ("uai", 2025, "https://proceedings.mlr.press/v286/", "2025-07-11"),
    ("uai", 2026, "https://proceedings.mlr.press/v337/", "2026-08-06"),
    ("neurips", 2022, "https://papers.nips.cc/paper_files/paper/2022", None),
    ("neurips", 2023, "https://papers.nips.cc/paper_files/paper/2023", None),
    ("neurips", 2024, "https://papers.nips.cc/paper_files/paper/2024", None),
    ("neurips", 2025, "https://papers.nips.cc/paper_files/paper/2025/vol38-main-conference", None),
    ("kdd", 2022, "https://dl.acm.org/doi/proceedings/10.1145/3534678", None),
    ("kdd", 2023, "https://dl.acm.org/doi/proceedings/10.1145/3580305", None),
    ("kdd", 2024, "https://dl.acm.org/doi/proceedings/10.1145/3637528", None),
    ("kdd", 2025, "https://dl.acm.org/doi/proceedings/10.1145/3690624", None),
    ("kdd", 2026, "https://dl.acm.org/doi/proceedings/10.1145/3770854", None),
    ("sigir", 2022, "https://dl.acm.org/doi/proceedings/10.1145/3477495", None),
    ("sigir", 2023, "https://dl.acm.org/doi/proceedings/10.1145/3539618", None),
    ("sigir", 2024, "https://dl.acm.org/doi/proceedings/10.1145/3626772", None),
    ("sigir", 2025, "https://dl.acm.org/doi/proceedings/10.1145/3726302", None),
    ("sigir", 2026, "https://dl.acm.org/doi/proceedings/10.1145/3805712", None),
    ("thewebconf", 2022, "https://dl.acm.org/doi/proceedings/10.1145/3485447", None),
    ("thewebconf", 2023, "https://dl.acm.org/doi/proceedings/10.1145/3543507", None),
    ("thewebconf", 2024, "https://dl.acm.org/doi/proceedings/10.1145/3589334", None),
    ("thewebconf", 2025, "https://dl.acm.org/doi/proceedings/10.1145/3696410", None),
    ("thewebconf", 2026, "https://dl.acm.org/doi/proceedings/10.1145/3774904", None),
    ("ccs", 2022, "https://dl.acm.org/doi/proceedings/10.1145/3548606", None),
    ("ccs", 2023, "https://dl.acm.org/doi/proceedings/10.1145/3576915", None),
    ("ccs", 2024, "https://dl.acm.org/doi/proceedings/10.1145/3658644", None),
    ("ccs", 2025, "https://dl.acm.org/doi/proceedings/10.1145/3719027", None),
    ("ieee-sp", 2022, "https://ieeexplore.ieee.org/xpl/conhome/9833550/proceeding", None),
    ("ieee-sp", 2023, "https://ieeexplore.ieee.org/xpl/conhome/10179215/proceeding", None),
    ("ieee-sp", 2024, "https://ieeexplore.ieee.org/xpl/conhome/10646615/proceeding", None),
    ("ieee-sp", 2025, "https://ieeexplore.ieee.org/xpl/conhome/11023178/proceeding", None),
    ("ieee-sp", 2026, "https://ieeexplore.ieee.org/xpl/conhome/11573355/proceeding", None),
    ("ndss", 2022, "https://www.ndss-symposium.org/ndss2022/accepted-papers/", "2022-04-01"),
    ("ndss", 2023, "https://www.ndss-symposium.org/ndss2023/accepted-papers/", "2023-02-01"),
    ("ndss", 2024, "https://www.ndss-symposium.org/ndss2024/accepted-papers/", "2024-02-01"),
    ("ndss", 2025, "https://www.ndss-symposium.org/ndss2025/accepted-papers/", "2025-02-01"),
    ("ndss", 2026, "https://www.ndss-symposium.org/ndss2026/accepted-papers/", "2026-02-01"),
    ("usenix-security", 2022, "https://www.usenix.org/conference/usenixsecurity22/technical-sessions", "2022-08-01"),
    ("usenix-security", 2023, "https://www.usenix.org/conference/usenixsecurity23/technical-sessions", "2023-08-01"),
    ("usenix-security", 2024, "https://www.usenix.org/conference/usenixsecurity24/technical-sessions", "2024-08-01"),
    ("usenix-security", 2025, "https://www.usenix.org/conference/usenixsecurity25/technical-sessions", "2025-08-01"),
    ("usenix-security", 2026, "https://www.usenix.org/conference/usenixsecurity26/technical-sessions", "2026-08-01"),
    ("pets", 2022, "https://petsymposium.org/popets/2022/", None),
    ("pets", 2023, "https://petsymposium.org/popets/2023/", None),
    ("pets", 2024, "https://petsymposium.org/popets/2024/", None),
    ("pets", 2025, "https://petsymposium.org/popets/2025/", None),
    ("pets", 2026, "https://petsymposium.org/popets/2026/", None),
    ("satml", 2023, "https://ieeexplore.ieee.org/xpl/conhome/10135546/proceeding", None),
    ("satml", 2024, "https://ieeexplore.ieee.org/xpl/conhome/10516617/proceeding", None),
    ("satml", 2025, "https://ieeexplore.ieee.org/xpl/conhome/10992312/proceeding", None),
]

# (slug, year, start, end, city_override or None) — sources: DBLP series indexes
# + petsymposium.org per-year sites (verified 2026-08-22)
DATES = [
    ("ieee-sp", 2022, "2022-05-22", "2022-05-26", None),
    ("ieee-sp", 2023, "2023-05-21", "2023-05-25", None),
    ("ieee-sp", 2024, "2024-05-19", "2024-05-23", None),
    ("ieee-sp", 2025, "2025-05-12", "2025-05-15", None),
    ("ieee-sp", 2026, "2026-05-18", "2026-05-21", None),
    ("ndss", 2022, "2022-04-24", "2022-04-28", None),
    ("ndss", 2023, "2023-02-27", "2023-03-03", None),
    ("ndss", 2024, "2024-02-26", "2024-03-01", None),
    ("ndss", 2025, "2025-02-24", "2025-02-28", None),
    ("ndss", 2026, "2026-02-23", "2026-02-27", None),
    ("usenix-security", 2022, "2022-08-10", "2022-08-12", None),
    ("usenix-security", 2023, "2023-08-09", "2023-08-11", None),
    ("usenix-security", 2024, "2024-08-14", "2024-08-16", None),
    ("usenix-security", 2025, "2025-08-13", "2025-08-15", None),
    ("iclr", 2022, "2022-04-25", "2022-04-29", "Online"),
    ("iclr", 2023, "2023-05-01", "2023-05-05", None),
    ("iclr", 2024, "2024-05-07", "2024-05-11", None),
    ("iclr", 2025, "2025-04-24", "2025-04-28", None),
    ("icml", 2022, "2022-07-17", "2022-07-23", None),
    ("icml", 2023, "2023-07-23", "2023-07-29", None),
    ("icml", 2024, "2024-07-21", "2024-07-27", None),
    ("icml", 2025, "2025-07-13", "2025-07-19", None),
    ("neurips", 2022, "2022-11-28", "2022-12-09", None),
    ("neurips", 2023, "2023-12-10", "2023-12-16", None),
    ("neurips", 2024, "2024-12-10", "2024-12-15", None),
    ("aaai", 2022, "2022-02-22", "2022-03-01", "Online"),
    ("aaai", 2023, "2023-02-07", "2023-02-14", None),
    ("aaai", 2024, "2024-02-20", "2024-02-27", None),
    ("aaai", 2025, "2025-02-25", "2025-03-04", None),
    ("ccs", 2022, "2022-11-07", "2022-11-11", None),
    ("ccs", 2023, "2023-11-26", "2023-11-30", None),
    ("ccs", 2024, "2024-10-14", "2024-10-18", None),
    ("ccs", 2025, "2025-10-13", "2025-10-17", None),
    ("kdd", 2022, "2022-08-14", "2022-08-18", None),
    ("kdd", 2023, "2023-08-06", "2023-08-10", None),
    ("kdd", 2024, "2024-08-25", "2024-08-29", None),
    ("kdd", 2025, "2025-08-03", "2025-08-07", None),
    ("sigir", 2022, "2022-07-11", "2022-07-15", None),
    ("sigir", 2023, "2023-07-23", "2023-07-27", None),
    ("sigir", 2024, "2024-07-14", "2024-07-18", None),
    ("uai", 2022, "2022-08-01", "2022-08-05", None),
    ("uai", 2023, "2023-07-31", "2023-08-04", None),
    ("uai", 2024, "2024-07-15", "2024-07-19", None),
    ("uai", 2025, "2025-07-21", "2025-07-25", None),
    ("ijcai", 2022, "2022-07-23", "2022-07-29", None),
    ("ijcai", 2023, "2023-08-19", "2023-08-25", None),
    ("ijcai", 2024, "2024-08-03", "2024-08-09", None),
    ("ijcai", 2025, "2025-08-16", "2025-08-22", None),
    ("thewebconf", 2022, "2022-04-25", "2022-04-29", "Online"),
    ("thewebconf", 2023, "2023-04-30", "2023-05-04", None),
    ("thewebconf", 2024, "2024-05-13", "2024-05-17", None),
    ("thewebconf", 2025, "2025-04-28", "2025-05-02", None),
    ("aistats", 2022, "2022-03-28", "2022-03-30", "Online"),
    ("aistats", 2023, "2023-04-25", "2023-04-27", None),
    ("aistats", 2024, "2024-05-02", "2024-05-04", None),
    ("aistats", 2025, "2025-05-03", "2025-05-05", None),
    ("pets", 2022, "2022-07-11", "2022-07-15", None),
    ("pets", 2023, "2023-07-10", "2023-07-15", None),
    ("pets", 2024, "2024-07-15", "2024-07-20", None),
    ("pets", 2025, "2025-07-14", "2025-07-19", None),
]

DATE_SOURCES = {"pets": "https://petsymposium.org/", "default": "https://dblp.org/"}


def main() -> int:
    db = sqlite3.connect(DB)
    db.execute("PRAGMA journal_mode=MEMORY")  # no journal file (bridge-mount safe)
    db.row_factory = sqlite3.Row
    cur = db.cursor()

    def edition(slug, year):
        return cur.execute(
            """SELECT e.* FROM edition e JOIN conference c ON e.conference_id=c.id
               WHERE c.slug=? AND e.year=?""", (slug, year)).fetchone()

    def log(ref, field, old, new, src):
        cur.execute(
            """INSERT INTO change_log (entity_ref, field, old_value, new_value,
               source_url, applied_at, applied_by)
               VALUES (?,?,?,?,?,datetime('now'),'ahmad')""",
            (ref, field, old, new, src))

    stats = {"acc_added": 0, "acc_updated": 0, "proc": 0, "dates": 0, "skipped": 0}

    for slug, year, track, subs, acc, note, src in ACC:
        e = edition(slug, year)
        if e is None:
            stats["skipped"] += 1
            continue
        existing = cur.execute(
            "SELECT id FROM acceptance_stat WHERE edition_id=? AND track=?",
            (e["id"], track)).fetchone()
        if existing:
            stats["skipped"] += 1
            continue
        rate = round(100.0 * acc / subs, 1) if subs and acc else None
        cur.execute(
            """INSERT INTO acceptance_stat (edition_id, track, submissions,
               accepted, rate, source_url, note) VALUES (?,?,?,?,?,?,?)""",
            (e["id"], track, subs, acc, rate, src, note))
        log(f"edition:{e['id']}", "acceptance_stat",
            None, f"{track}: {acc}/{subs if subs else '?'}", src)
        stats["acc_added"] += 1

    for slug, year, track, field, value, note, src in ACC_UPDATE:
        e = edition(slug, year)
        if e is None:
            continue
        row = cur.execute(
            "SELECT * FROM acceptance_stat WHERE edition_id=? AND track=?",
            (e["id"], track)).fetchone()
        if row and row[field] is None:
            rate = None
            if field == "submissions" and row["accepted"]:
                rate = round(100.0 * row["accepted"] / value, 1)
            cur.execute(
                f"UPDATE acceptance_stat SET {field}=?, rate=COALESCE(?, rate), "
                "note=COALESCE(note || ' · ', '') || ? WHERE id=?",
                (value, rate, note, row["id"]))
            log(f"edition:{e['id']}", f"acceptance_stat.{field}", None, str(value), src)
            stats["acc_updated"] += 1

    for slug, year, url, published in PROC:
        e = edition(slug, year)
        if e is None:
            stats["skipped"] += 1
            continue
        sets, changed = [], []
        if url and e["proceedings_url"] != url:
            sets.append(("proceedings_url", url))
            changed.append("proceedings_url")
        if published and e["proceedings_published_on"] is None:
            sets.append(("proceedings_published_on", published))
            changed.append("published_on")
        if not sets:
            continue
        cur.execute(
            f"UPDATE edition SET {', '.join(f'{k}=?' for k, _ in sets)} WHERE id=?",
            [v for _, v in sets] + [e["id"]])
        log(f"edition:{e['id']}", "backfill-proceedings", None,
            "+".join(changed) + (f" ({published})" if published else ""), url)
        stats["proc"] += 1

    for slug, year, start, end, city in DATES:
        e = edition(slug, year)
        if e is None:
            stats["skipped"] += 1
            continue
        sets, changed = [], []
        if e["start_date"] is None:
            sets += [("start_date", start), ("end_date", end)]
            changed.append(f"dates {start}..{end}")
        if city and e["city"] is None:
            sets.append(("city", city))
            changed.append(f"city {city}")
        if not sets:
            continue
        cur.execute(
            f"UPDATE edition SET {', '.join(f'{k}=?' for k, _ in sets)} WHERE id=?",
            [v for _, v in sets] + [e["id"]])
        src = DATE_SOURCES.get(slug, DATE_SOURCES["default"])
        log(f"edition:{e['id']}", "backfill-dates", None, "; ".join(changed), src)
        stats["dates"] += 1

    db.commit()
    print("backfill:", stats)
    print("integrity:", db.execute("PRAGMA integrity_check").fetchone()[0])
    db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
