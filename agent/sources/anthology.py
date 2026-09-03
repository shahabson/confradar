"""ACL Anthology source — authoritative proceedings metadata for *ACL venues.

The Anthology's data repo (github.com/acl-org/acl-anthology) keeps one XML
file per collection: `{year}.{code}.xml` holds the venue's own volumes, and
`{year}.findings.xml` holds the Findings volumes for every venue that year
(volume id == venue code). From those files we derive, per edition:

- proceedings facts: the main-volume URL on aclanthology.org, the publisher
  venue ("ACL Anthology"), and the publication month;
- accepted-paper counts: papers in the main volumes ("long"+"short", or
  "main"/"1"), and in the venue's Findings volume — a citable *accepted*
  number. The Anthology never knows submission counts, so no rate is ever
  derived here.

Like every source, this only produces Facts; the diff turns them into
review-queue proposals — nothing is applied without a human.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import date

from agent.facts import MONTHS, Fact

SOURCE = "official:aclanthology"

# volume ids that make up a venue's *main* proceedings in modern collections
MAIN_VOLUME_IDS = {"1", "long", "short", "main"}

# how far back to look: proceedings appear around the event, sometimes late
YEARS_BACK = 2


def volume_url(collection_id: str, vol_id: str) -> str:
    return f"https://aclanthology.org/volumes/{collection_id}-{vol_id}/"


def _month_num(s: str | None) -> int | None:
    if not s:
        return None
    s = s.strip().lower()
    if s.isdigit() and 1 <= int(s) <= 12:
        return int(s)
    # "March" / "mar" / "March-April" -> first month
    head = s.split("-")[0].split("–")[0].strip()
    return MONTHS.get(head) or MONTHS.get(head[:3])


def _paper_count(vol: ET.Element) -> int:
    return sum(1 for p in vol.findall("paper") if p.get("id") != "0")


def parse_collection(xml_text: str, slug: str, year: int) -> list[Fact]:
    """Facts from a venue's own collection file ({year}.{code}.xml)."""
    root = ET.fromstring(xml_text)
    coll_id = root.get("id") or ""
    main_vols: list[tuple[str, ET.Element]] = []
    for vol in root.findall("volume"):
        vid = vol.get("id") or ""
        if vid in MAIN_VOLUME_IDS:
            main_vols.append((vid, vol))
    if not main_vols:
        return []

    facts: list[Fact] = []
    first_id, first_vol = main_vols[0]
    meta = first_vol.find("meta")
    url = volume_url(coll_id, first_id)

    month = _month_num(meta.findtext("month") if meta is not None else None)
    try:
        meta_year = int((meta.findtext("year") or year) if meta is not None else year)
    except ValueError:
        meta_year = year
    data: dict = {"proceedings_url": url, "proceedings_venue": "ACL Anthology"}
    if month:
        data["proceedings_published_on"] = date(meta_year, month, 1)
    facts.append(Fact(slug=slug, kind="proceedings", source=SOURCE,
                      source_url=url, year=year, data=data))

    accepted = sum(_paper_count(v) for _, v in main_vols)
    if accepted > 0:
        vols = "+".join(vid for vid, _ in main_vols)
        facts.append(Fact(
            slug=slug, kind="stat", source=SOURCE, source_url=url, year=year,
            data={"track": "main", "accepted": accepted,
                  "note": f"papers in ACL Anthology volume(s) {coll_id}-{vols}"},
        ))
    return facts


def parse_findings(xml_text: str, slug: str, year: int, code: str) -> list[Fact]:
    """Accepted count from the shared Findings file ({year}.findings.xml)."""
    root = ET.fromstring(xml_text)
    coll_id = root.get("id") or f"{year}.findings"
    for vol in root.findall("volume"):
        if (vol.get("id") or "") != code:
            continue
        n = _paper_count(vol)
        if n == 0:
            return []
        url = volume_url(coll_id, code)
        return [Fact(
            slug=slug, kind="stat", source=SOURCE, source_url=url, year=year,
            data={"track": "findings", "accepted": n,
                  "note": f"papers in ACL Anthology volume {coll_id}-{code}"},
        )]
    return []
