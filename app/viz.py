"""The /map page's server-rendered SVG chart.

Selectivity vs size: x = submissions (log scale), y = acceptance rate,
bubble area = submissions, color = CORE rank, label = venue + next edition.

Colors come from the site's CSS custom properties so the map always matches
the design system. Bubbles link to the venue pages and carry native tooltips.
Only venues that publish both numbers are plotted — nothing is estimated.
"""
from __future__ import annotations

import html
import math
from datetime import date, timedelta

from app.models import Conference
from app.queries import next_event, primary_track

# venues whose next edition has no dates yet: assume their customary month (marked ≈)
APPROX_MONTH = {"icml": 7, "ijcai": 8, "sigir": 7, "aistats": 5, "uai": 8, "satml": 4}

MON_SHORT = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun",
             "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def collect(conferences: list[Conference], today: date) -> list[dict]:
    out = []
    for conf in conferences:
        if conf.kind != "conference":
            continue
        ev = next_event(conf, today)
        approx = ev is None or ev.start_date is None or ev.start_date < today
        if approx:
            month = APPROX_MONTH.get(conf.slug, 6)
            d = date(today.year, month, 15)
            if d < today + timedelta(days=45):  # customary month past or imminent → next year
                d = date(today.year + 1, month, 15)
        else:
            d = ev.start_date
        # latest stat that actually has a rate, on the primary track
        track = primary_track(conf)
        stat = None
        for e in conf.editions:  # year desc
            for s in e.acceptance_stats:
                if s.track == track and s.rate is not None:
                    stat = (s, e.year)
                    break
            if stat:
                break
        core = next((r.value for r in reversed(conf.rankings) if r.system == "CORE"), None)
        acr = conf.acronym.replace("USENIX Security", "USENIX Sec").replace("ACM CCS", "CCS")
        out.append({
            "slug": conf.slug, "acr": acr, "date": d, "approx": approx,
            "rate": stat[0].rate if stat else None,
            "subs": stat[0].submissions if stat else None,
            "stat_year": stat[1] if stat else None,
            "rank": core,
        })
    return out


def _r(subs) -> float:
    return 5 + 33 * math.sqrt(subs / 24000) if subs else 6.0


def _fill(rank: str | None) -> tuple[str, str]:
    if rank == "A*":
        return "var(--astar-bg)", "var(--astar-bg)"
    if rank == "A":
        return "var(--a-bg)", "var(--a-fg)"
    return "var(--bg)", "var(--n500)"


def _bubble(v: dict, cx: float, cy: float) -> str:
    fill, stroke = _fill(v["rank"])
    dash = ' stroke-dasharray="4 3"' if v["approx"] else ""
    # constant opacity: color encodes rank only — TBA is marked by the dashed
    # outline and the ≈ in the label, never by a faded fill
    opacity = "0.9"
    tip = (f"{v['acr']} — {MON_SHORT[v['date'].month]} {v['date'].year}"
           + (" (dates TBA)" if v["approx"] else "")
           + (f" · rate {v['rate']:.1f}%" if v["rate"] is not None else " · no published rate")
           + (f" · {v['subs']:,} submissions ({v['stat_year']})" if v["subs"] else ""))
    return (f'<a href="/conference/{v["slug"]}"><circle cx="{cx:.1f}" cy="{cy:.1f}" '
            f'r="{_r(v["subs"]):.1f}" fill="{fill}" fill-opacity="{opacity}" '
            f'stroke="{stroke}" stroke-width="1.5"{dash}>'
            f'<title>{html.escape(tip)}</title></circle></a>')


def _labels(pts: list[dict], x_lo: float, x_hi: float, y_lo: float, y_hi: float) -> str:
    """One-line labels ('ACL · Aug ’27') placed around the bubbles: try 8 positions
    × small vertical nudges, never let labels overlap each other, and prefer spots
    clear of other bubbles. Deterministic greedy, biggest bubbles first."""
    circles = [(p["x"], p["y"], p["r"]) for p in pts]
    boxes: list[tuple[float, float, float, float]] = []
    out_by_idx: dict[int, str] = {}

    def candidate(p, dx, dy, anchor, off):
        lx, ly = p["x"] + dx, p["y"] + dy + off
        w = 6.6 * len(p["acr"]) + 5.2 * len(p["sub"]) + 12  # name + ' · ' + date
        if anchor == "start":
            bx0, bx1 = lx, lx + w
        elif anchor == "end":
            bx0, bx1 = lx - w, lx
        else:
            bx0, bx1 = lx - w / 2, lx + w / 2
        return lx, ly, (bx0, ly - 9, bx1, ly + 4)

    def in_bounds(b):
        return b[0] >= x_lo and b[2] <= x_hi and b[1] >= y_lo and b[3] <= y_hi

    def hits_labels(b):
        return any(
            not (b[2] < q[0] - 7 or b[0] > q[2] + 7 or b[3] < q[1] - 5 or b[1] > q[3] + 5)
            for q in boxes
        )

    def bubble_cost(b, skip):
        cost = 0.0
        for i, (cx, cy, r) in enumerate(circles):
            if i == skip:
                continue
            nx = min(max(cx, b[0]), b[2])
            ny = min(max(cy, b[1]), b[3])
            d = math.hypot(cx - nx, cy - ny)
            if d < r:
                cost += r - d
        return cost

    for i in sorted(range(len(pts)), key=lambda k: -pts[k]["r"]):
        p = pts[i]
        r = p["r"]
        cands = [
            (r + 6, 3.5, "start"), (-r - 6, 3.5, "end"),
            (0, -r - 7, "middle"), (0, r + 13, "middle"),
            (r * 0.75, -r * 0.75 - 7, "start"), (-r * 0.75, -r * 0.75 - 7, "end"),
            (r * 0.75, r * 0.75 + 13, "start"), (-r * 0.75, r * 0.75 + 13, "end"),
        ]
        best = None
        for ci, (dx, dy, anchor) in enumerate(cands):
            for off in (0, 10, -10, 20, -20, 30):
                lx, ly, b = candidate(p, dx, dy, anchor, off)
                if not in_bounds(b) or hits_labels(b):
                    continue
                cost = bubble_cost(b, i) + ci * 2.0 + abs(off) * 0.2
                if best is None or cost < best[0]:
                    best = (cost, lx, ly, anchor, b)
        if best is None:  # last resort: right of the bubble, accept the clash
            lx, ly, b = candidate(p, r + 6, 3.5, "start", 0)
            best = (0.0, lx, ly, "start", b)
        _, lx, ly, anchor, b = best
        boxes.append(b)
        a = f' text-anchor="{anchor}"' if anchor != "start" else ""
        out_by_idx[i] = (
            f'<a href="/conference/{p["slug"]}"><text x="{lx:.1f}" y="{ly:.1f}" '
            f'class="ml"{a}>{html.escape(p["acr"])}'
            f'<tspan class="msd"> · {html.escape(p["sub"])}</tspan></text></a>'
        )
    return "".join(out_by_idx[i] for i in range(len(pts)))


def _legend(x: int, y: int) -> str:
    out = [f'<text x="{x}" y="{y}" class="ml">CORE rank</text>']
    for i, (lbl, rank) in enumerate([("A*", "A*"), ("A", "A"), ("unranked", None)]):
        fill, stroke = _fill(rank)
        yy = y + 16 + i * 17
        out.append(f'<circle cx="{x + 6}" cy="{yy - 4}" r="6" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>')
        out.append(f'<text x="{x + 18}" y="{yy}" class="ms" fill="var(--text)">{lbl}</text>')
    out.append(f'<text x="{x}" y="{y + 96}" class="ml">Submissions</text>')
    cyb = y + 184  # nested circles share this bottom line
    for s, lbl in [(20000, "20k"), (5000, "5k"), (1000, "1k")]:
        r = _r(s)
        out.append(f'<circle cx="{x + 36}" cy="{cyb - r:.1f}" r="{r:.1f}" fill="none" stroke="var(--n500)" stroke-width="1.2"/>')
        out.append(f'<line x1="{x + 36}" y1="{cyb - 2 * r:.1f}" x2="{x + 82}" y2="{cyb - 2 * r:.1f}" stroke="var(--n400)" stroke-dasharray="2 3"/>')
        out.append(f'<text x="{x + 86}" y="{cyb - 2 * r + 3.5:.1f}" class="ms">{lbl}</text>')
    out.append(f'<text x="{x}" y="{cyb + 26}" class="ms">dashed = dates TBA (≈)</text>')
    return "".join(out)


def selectivity_svg(venues: list[dict]) -> str:
    W, H = 1340, 620
    x0, x1, ytop, ybot = 90, 1150, 46, 540
    lo, hi = 8, 42
    smin, smax = 500, 30000

    def xs(s: float) -> float:
        s = min(max(s, smin), smax)
        return x0 + (math.log10(s) - math.log10(smin)) / (math.log10(smax) - math.log10(smin)) * (x1 - x0)

    def yr(r: float) -> float:
        return ybot - (r - lo) / (hi - lo) * (ybot - ytop)

    svg = []
    for r in range(10, 45, 5):
        svg.append(f'<line x1="{x0}" y1="{yr(r):.1f}" x2="{x1}" y2="{yr(r):.1f}" stroke="var(--n300)"/>')
        svg.append(f'<text x="{x0 - 8}" y="{yr(r) + 4:.1f}" text-anchor="end" class="ms">{r}%</text>')
    for s in (500, 1000, 2000, 5000, 10000, 20000):
        svg.append(f'<line x1="{xs(s):.1f}" y1="{ytop}" x2="{xs(s):.1f}" y2="{ybot}" stroke="var(--n300)"/>')
        lbl = f"{s // 1000}k" if s >= 1000 else str(s)
        svg.append(f'<text x="{xs(s):.1f}" y="{ybot + 18}" text-anchor="middle" class="ms">{lbl}</text>')
    svg.append(f'<line x1="{x0}" y1="{ybot}" x2="{x1}" y2="{ybot}" stroke="var(--n600)" stroke-width="1.5"/>')
    svg.append(f'<text x="{(x0 + x1) / 2:.0f}" y="{ybot + 36}" text-anchor="middle" class="ms">submissions (log scale · latest edition with published stats)</text>')
    svg.append(f'<text x="{x0 - 52}" y="{(ytop + ybot) / 2:.0f}" class="ms" transform="rotate(-90 {x0 - 52} {(ytop + ybot) / 2:.0f})">acceptance rate</text>')
    pts = []
    for v in venues:
        if v["rate"] is None or not v["subs"]:
            continue
        cx, cy = xs(v["subs"]), yr(min(max(v["rate"], lo), hi))
        svg.append(_bubble(v, cx, cy))
        when = MON_SHORT[v["date"].month] + " ’" + str(v["date"].year % 100) + (" ≈" if v["approx"] else "")
        pts.append({"x": cx, "y": cy, "r": _r(v["subs"]), "acr": v["acr"], "sub": when, "slug": v["slug"]})
    svg.append(_labels(pts, x0 + 2, x1 - 2, ytop + 4, ybot - 6))
    svg.append(_legend(1180, 70))
    return (f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="Selectivity map: submissions versus '
            f'acceptance rate">{"".join(svg)}</svg>')
