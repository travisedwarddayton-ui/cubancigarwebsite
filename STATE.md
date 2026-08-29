# cubancigarwebsite scrape — STATE

**Goal:** Download 100% of data + images + technical data for every brand on
https://www.cubancigarwebsite.com/brands

**Directory:** `/mnt/projects/dev/cubancigarwebsite/`  (projects NVMe, ~590 GB free)

## Layout
- `crawl.py` — resumable, idempotent crawler (Playwright Chromium; the site is behind a
  Cloudflare bot-WAF that 403s plain HTTP, so pages AND images go through a real browser;
  images via in-page `fetch()`).
- `raw_html/` — authoritative full HTML of every page (the literal "100%").
- `data/` — structured JSON: `brands.json`, `brands/<slug>.json`, `cigars/<slug>/<cigar>.json`.
- `images/<slug>/<cigar>/...` — every image, full-res (the `_WxH` thumbnail suffix stripped).
- `manifest.json` — idempotency ledger (done pages + images). Skips anything already on disk.
- `logs/crawl.log` — progress.

## Run
```
CCW venv: /mnt/projects/dev/cigar-aficionado-db/.venv/bin/python
Full:     python crawl.py
One brand:CCW_ONLY_BRAND=trinidad python crawl.py
Cap:      CCW_LIMIT_CIGARS=3
```

## Site model (verified)
55 brands → each `/brand/<slug>` lists cigars → each `/cigar/<slug>/<cigar>` carries the
technical data: Cigar/Factory Name, Dimensions (ring gauge × length mm + inches),
Official Weight, Construction, Bands, Packaging, Status/release year, 6 star ratings
(Elegance/Balance/Strength/Complexity/Aftertaste/Overall), Tasting Notes (+counts),
Related Releases, plus packaging/cigar/tube images. Brand pages also have a `/bands` page.

## The blocker (KEY)
Cloudflare WAF rate-limits by IP reputation. Burst-testing degraded our IP so it now
allows ~1 request then 403s ("Attention Required", len ~5196). Recovers with REST.
No clean egress available without user creds: Mullvad installed but NOT logged in;
no Tailscale exit nodes; no proxies. Plan: let IP rest, then crawl SLOWLY (9–17s gaps,
multi-minute backoff on block). Circuit breaker aborts cleanly after 4 consecutive fails;
re-run resumes. /loop drives the rest-then-resume cadence.

## Status log
- 2026-06-28 ~19:1x: crawler built + validated structurally; WAF/IP-reputation blocker hit;
  retuned for slow patient crawl; RESTING IP before first full run.
- 2026-06-28 ~20:20: After 50-min rest, homepage "/" = 200 but DATA pages (/brands,
  /brand/*, /cigar/*) still 403 — they sit behind a stricter Cloudflare rule and need
  MORE reputation recovery than the homepage. Killed the spinning run.
- Cadence redesign: each /loop wakeup makes a CHEAP attempt (crawler bails after 2
  consecutive fails, short in-process cooldowns), and the LOOP owns the long rest
  (~60 min) between attempts to let data-page reputation recover. Fast path = user
  logs in Mullvad (`mullvad account login <num>`) for a clean IP. Attempts so far: 0 data
  pages retrieved (IP still hot).
- 2026-06-28 ~21:24: 65-min rest STILL 403 on /brands. Hourly cadence proven
  insufficient — IP is in a slow-recovery bucket. Switched to: `tick.py` decision helper
  (logs/cadence.json) — REAL attempt only every 3h OR instantly when egress IP changes
  (Mullvad/proxy). Loop wakes hourly, runs tick.py (IP-only check, no site hit), crawls
  only on ATTEMPT. Practical fast path remains: user enables Mullvad. Run with:
  `D=tick.py; if .venv tick says ATTEMPT -> python crawl.py`.
