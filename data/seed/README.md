# Seed data

One YAML file per venue (`<slug>.yaml`), possibly multi-document. Loaded by
`python -m app.seed` (full reload — the seed files are the source of truth
until the update agent takes over in Phase 3).

Provenance: researched 2026-08-22 from official conference sites, the ARR
dates page, the ICORE portal (sometimes via mirrors — see per-venue notes),
and community stat aggregators (csconferences, OpenAccept, csconfstats,
puzhuoliu/Computer-Security-Conference-Acceptance-Rate, papercopilot,
lixin4ever, tranhungnghiep). Every future deadline carries `source_url` and
`last_verified`. Unknown = null, never guessed. Read each venue's `notes`
before trusting edge cases.

Schema (per document):

```yaml
slug: acl                  # unique, url-safe
acronym: ACL
name: Annual Meeting of ...
kind: conference           # conference | platform (ARR) | journal (TACL)
field_tags: [NLP]          # NLP | ML | AI | IR | DM | SEC
organizer: ...
series_url: https://...
uses_arr: true
rankings:                  # snapshots, one per (system, edition)
  - {system: CORE, value: "A*", system_edition: "ICORE2026", source_url: ...}
editions:
  - label: ACL 2027
    year: 2027
    city: ...              # null if unknown
    country: ...
    start_date: 2027-08-17 # ISO dates or null
    end_date: 2027-08-22
    website_url: ...
    status: announced      # announced | upcoming | completed
    proceedings_venue: ACL Anthology
    proceedings_url: ...
    proceedings_published_on: null
    acceptance:
      - {track: main, submissions: 4864, accepted: 1074, rate: null, source_url: ...}
    cycles:
      - name: "Commitment (via ARR)"
        cycle_type: arr_commitment   # direct | arr_commitment | journal_rolling
        abstract_deadline: null
        submission_deadline: null
        notification: null
        camera_ready: null
        commitment_deadline: 2027-01-22
        tz_label: AoE
        cfp_url: ...
        status: announced            # announced | open | closed | decided
        source_url: ...
        last_verified: "2026-08-22"
cycles: []                 # top-level: platform/journal cycles (ARR, TACL)
sources: [https://...]
notes: "caveats and uncertainties"
```
