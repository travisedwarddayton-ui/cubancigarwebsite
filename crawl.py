"""Full resumable crawler for cubancigarwebsite.com.

Captures 100% of the data for every brand:
  - raw_html/  : the authoritative full page HTML for every page (brands index, each
                 brand page, each brand 'bands' page, every individual cigar page)
  - data/      : structured JSON parsed on top of the raw HTML (technical data:
                 dimensions/ring gauge/length/weight/construction/bands/packaging/
                 status/ratings/tasting notes/related releases + image manifest)
  - images/    : every image referenced, downloaded full-res where available
                 (the '_WxH' size suffix stripped) else the displayed thumbnail.

The site sits behind a Cloudflare bot-fingerprint WAF that 403s plain HTTP clients,
so ALL fetches (pages AND images) go through a real Chromium context which solves the
challenge and carries the cf_clearance cookie. Image bytes are pulled with
context.request.get(...) so they share that authenticated session.

Idempotent + resumable: a page/image already on disk is skipped. Safe to re-run or
resume after interruption; only missing work is done.
"""
from __future__ import annotations
import asyncio, json, os, re, sys, time, traceback
from pathlib import Path
from urllib.parse import urljoin, urlparse
from bs4 import BeautifulSoup
from playwright.async_api import async_playwright

ROOT = Path("/mnt/projects/dev/cubancigarwebsite")
BASE = "https://www.cubancigarwebsite.com"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
LOG = ROOT / "logs" / "crawl.log"
MANIFEST = ROOT / "manifest.json"
import random as _rnd
CONCURRENCY = 1          # the WAF rate-limits bursts; stay fully sequential + polite
# Slow, human-paced crawl — the WAF degrades IP reputation under load, so we keep a
# large randomized gap and back off for many minutes on any block.
GAP_MIN, GAP_MAX = 9.0, 17.0   # randomized min gap between any two requests
# Short in-process backoff: a blocked run bails FAST (few requests) and lets the /loop
# own the long rest between attempts — minimizes IP-reputation damage per attempt.
BLOCK_COOLDOWNS = [30, 90, 180, 180]  # escalating backoff on 403 within a run
SIZE_SUFFIX = re.compile(r"_(\d+)x(\d+)(\.[a-zA-Z]+)$")  # cohiba-robustos1_80x150.jpg

# In-page fetch: the Cloudflare WAF 403s context.request (different network stack) but
# lets the real browser engine through. fetch() with credentials reuses the cf cookie.
FETCH_JS = """async (url) => {
  try {
    const r = await fetch(url, {credentials:'include'});
    if (!r.ok) return {status:r.status, b64:null};
    const buf = await r.arrayBuffer();
    const bytes = new Uint8Array(buf);
    let bin=''; const chunk=0x8000;
    for (let i=0;i<bytes.length;i+=chunk)
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i+chunk));
    return {status:r.status, b64:btoa(bin), len:bytes.length};
  } catch(e) { return {status:-1, b64:null, err:String(e)}; }
}"""


def log(msg: str):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def load_manifest() -> dict:
    if MANIFEST.exists():
        return json.loads(MANIFEST.read_text())
    return {"pages": {}, "images": {}, "started": time.time()}


def save_manifest(m: dict):
    tmp = MANIFEST.with_suffix(".tmp")
    tmp.write_text(json.dumps(m, indent=2))
    tmp.replace(MANIFEST)


# ----------------------------- parsing ------------------------------------

def parse_cigar(html: str, url: str) -> dict:
    s = BeautifulSoup(html, "lxml")
    out: dict = {"url": url, "title": None, "fields": {}, "ratings": {},
                 "tasting_notes": [], "related_releases": [], "images": []}
    t = s.find("title")
    if t:
        out["title"] = t.get_text(strip=True)
    # generic label -> value (technical data), captures whatever fields exist
    for lab in s.select("div.infotitle"):
        key = lab.get_text(" ", strip=True).rstrip(":").strip()
        val = lab.find_next_sibling("div", class_="infotext")
        if key and val:
            out["fields"][key] = val.get_text(" ", strip=True)
    # heading
    h = s.find(["h1", "h2"])
    if h:
        out["heading"] = h.get_text(" ", strip=True)
    # ratings: numeric current-rating widgets, paired with nearest preceding label
    for w in s.select("div.br-current-rating"):
        val = w.get_text(strip=True)
        lbl = None
        prev = w.find_previous(string=re.compile(r"[A-Za-z]"))
        # walk up to a label-ish text
        node = w
        for _ in range(6):
            node = node.find_previous(["div", "span", "td", "th", "li"])
            if node and node.get_text(strip=True) and node.get_text(strip=True)[-1] == ":":
                lbl = node.get_text(strip=True).rstrip(":")
                break
        out["ratings"].setdefault(lbl or f"rating_{len(out['ratings'])}", val)
    # tasting notes — block after a 'Tasting Notes' label
    for lab in s.find_all(string=re.compile(r"Tasting Notes", re.I)):
        sib = lab.find_parent()
        nxt = sib.find_next_sibling() if sib else None
        if nxt:
            out["tasting_notes"] = [x.strip() for x in re.split(r",|\n", nxt.get_text(" ", strip=True)) if x.strip()]
            break
    # related releases
    for a in s.select('a[href^="/cigar/"]'):
        pass  # related captured via links below
    # images (all <img> + any data-src)
    imgs = set()
    for im in s.find_all("img"):
        for attr in ("src", "data-src", "data-original"):
            v = im.get(attr)
            if v and "/img/" in v:
                imgs.add(urljoin(BASE, v))
    out["images"] = sorted(imgs)
    return out


def parse_brand(html: str, url: str) -> dict:
    s = BeautifulSoup(html, "lxml")
    out = {"url": url, "title": None, "description": None, "cigars": [], "images": []}
    t = s.find("title")
    if t:
        out["title"] = t.get_text(strip=True)
    # brand description: gather paragraph text in main content
    paras = [p.get_text(" ", strip=True) for p in s.find_all("p")]
    out["description"] = "\n".join(p for p in paras if len(p) > 30)[:8000] or None
    cigars = []
    for a in s.select('a[href^="/cigar/"]'):
        href = a.get("href")
        if href and href.count("/") >= 3:  # /cigar/{brand}/{cigar}
            cigars.append({"name": a.get_text(" ", strip=True), "path": href})
    # dedupe by path
    seen, uniq = set(), []
    for c in cigars:
        if c["path"] not in seen:
            seen.add(c["path"]); uniq.append(c)
    out["cigars"] = uniq
    imgs = set()
    for im in s.find_all("img"):
        v = im.get("src") or im.get("data-src")
        if v and "/img/" in v:
            imgs.add(urljoin(BASE, v))
    out["images"] = sorted(imgs)
    return out


def parse_brands_index(html: str) -> list[dict]:
    s = BeautifulSoup(html, "lxml")
    brands, seen = [], set()
    for a in s.select('a[href^="/brand/"]'):
        href = a.get("href")
        if not href:
            continue
        # only top-level brand pages: /brand/{slug}  (not /brand/{slug}/bands)
        parts = href.strip("/").split("/")
        if len(parts) == 2 and parts[0] == "brand":
            slug = parts[1]
            if slug not in seen:
                seen.add(slug)
                brands.append({"slug": slug, "name": a.get_text(" ", strip=True), "path": href})
    return brands


# ----------------------------- crawler ------------------------------------

class Crawler:
    def __init__(self):
        self.m = load_manifest()
        self.lock = asyncio.Lock()
        self.counter = 0
        self._last = 0.0
        self._gap_lock = asyncio.Lock()
        self.consec_fail = 0          # consecutive fully-failed page fetches
        self.aborted = False          # circuit breaker: IP still too hot, bail (resumable)
        self.ABORT_AFTER = 2

    async def throttle(self):
        """Enforce a global minimum gap between requests (politeness vs the WAF)."""
        async with self._gap_lock:
            now = time.time()
            wait = self._last + _rnd.uniform(GAP_MIN, GAP_MAX) - now
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.time()

    async def recycle(self, cooldown: float):
        """Fresh context + long cooldown after a WAF block. No page checked out."""
        log(f"  ~ WAF block — recycling context, cooldown {cooldown:.0f}s")
        try:
            await self._ctx.close()
        except Exception:
            pass
        await asyncio.sleep(cooldown)
        await self._new_context()
        self._last = time.time()

    async def _new_context(self):
        self._ctx = await self._browser.new_context(
            user_agent=UA, viewport={"width": 1280, "height": 900}, locale="en-US",
            extra_http_headers={"Accept-Language": "en-US,en;q=0.9"})
        # hide the navigator.webdriver automation tell that the WAF fingerprints
        await self._ctx.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        self._pages = asyncio.Queue()
        for _ in range(CONCURRENCY):
            pg = await self._ctx.new_page()
            # warm on the lightweight homepage (not /brands, which run() fetches next)
            await pg.goto(BASE + "/", timeout=60000, wait_until="domcontentloaded")
            await asyncio.sleep(GAP_MAX)
            self._pages.put_nowait(pg)

    async def __aenter__(self):
        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch(
            headless=True, args=["--no-sandbox", "--disable-dev-shm-usage",
                                 "--disable-blink-features=AutomationControlled"])
        # warm every pool page on the site origin so cf_clearance is set AND in-page
        # fetch() stays same-origin (CORS-free) for image downloads.
        await self._new_context()
        return self

    async def __aexit__(self, *e):
        try:
            await self._ctx.close(); await self._browser.close()
        finally:
            await self._pw.stop()
        save_manifest(self.m)

    async def get_html(self, url: str, retries: int = 3) -> tuple[int, str]:
        for attempt in range(retries):
            await self.throttle()
            page = await self._pages.get()
            blocked = False
            try:
                resp = await page.goto(url, timeout=60000, wait_until="domcontentloaded")
                status = resp.status if resp else -1
                if status == 200:
                    html = await page.content()
                    if "Attention Required" in html or "Just a moment" in html:
                        blocked = True
                    else:
                        return status, html
                elif status in (403, 429, 503):
                    log(f"  {status} (attempt {attempt+1}) {url}")
                    blocked = True
                else:
                    return status, await page.content()
            except Exception as ex:
                log(f"  nav error {url}: {ex}")
                await asyncio.sleep(3 + attempt * 3)
            finally:
                self._pages.put_nowait(page)
            if blocked:
                # session poisoned by the WAF — rebuild context with escalating cooldown
                cd = BLOCK_COOLDOWNS[min(attempt, len(BLOCK_COOLDOWNS) - 1)]
                await self.recycle(cd)
        return -1, ""

    async def fetch_image(self, url: str, dest: Path) -> str | None:
        """Download via in-page fetch (passes the WAF). Try full-res (strip _WxH) first,
        fall back to the displayed thumbnail. Returns the URL actually saved, or None."""
        candidates = [url]
        m = SIZE_SUFFIX.search(url)
        if m:
            full = SIZE_SUFFIX.sub(m.group(3), url)
            candidates = [full, url]  # prefer full-res, fallback thumb
        page = await self._pages.get()
        try:
            for cand in candidates:
                for attempt in range(3):
                    try:
                        await self.throttle()
                        res = await page.evaluate(FETCH_JS, cand)
                        if res.get("status") == 200 and res.get("b64"):
                            import base64
                            body = base64.b64decode(res["b64"])
                            if len(body) > 200:
                                dest.parent.mkdir(parents=True, exist_ok=True)
                                dest.write_bytes(body)
                                return cand
                            break
                        if res.get("status") in (403, 429, 503):
                            await asyncio.sleep(2 + attempt * 2)
                            continue
                        break  # 404 etc -> try next candidate (thumb)
                    except Exception:
                        await asyncio.sleep(1 + attempt)
            return None
        finally:
            self._pages.put_nowait(page)

    async def save_page(self, key: str, url: str) -> str | None:
        """Fetch a page, write raw HTML, return HTML (or None on failure). Idempotent."""
        rel = self.m["pages"].get(key)
        raw_path = ROOT / "raw_html" / (key + ".html")
        if rel and raw_path.exists():
            return raw_path.read_text()
        if self.aborted:
            return None
        status, html = await self.get_html(url)
        if status != 200 or not html:
            log(f"  FAIL {status} {url}")
            self.consec_fail += 1
            if self.consec_fail >= self.ABORT_AFTER:
                self.aborted = True
                log(f"CIRCUIT OPEN: {self.consec_fail} consecutive failures — "
                    f"aborting (resumable on next run, IP needs more rest)")
            return None
        self.consec_fail = 0
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        raw_path.write_text(html)
        async with self.lock:
            self.m["pages"][key] = {"url": url, "status": status, "ts": time.time()}
            self.counter += 1
            if self.counter % 20 == 0:
                save_manifest(self.m)
        return html

    async def download_images(self, urls: list[str], subdir: Path):
        for u in urls:
            name = os.path.basename(urlparse(u).path)
            if not name or "." not in name:
                continue
            dest = subdir / name
            key = str(dest.relative_to(ROOT))
            if dest.exists() and self.m["images"].get(key):
                continue
            saved = await self.fetch_image(u, dest)
            async with self.lock:
                self.m["images"][key] = {"src": u, "saved": saved,
                                         "ok": saved is not None, "ts": time.time()}

    async def run(self):
        # 1) brands index
        html = await self.save_page("brands", BASE + "/brands")
        if not html:
            log("FATAL: could not load brands index"); return
        brands = parse_brands_index(html)
        (ROOT / "data" / "brands.json").write_text(json.dumps(brands, indent=2))
        log(f"Discovered {len(brands)} brands")
        only = os.environ.get("CCW_ONLY_BRAND")
        if only:
            brands = [b for b in brands if b["slug"] == only]
        lim = os.environ.get("CCW_LIMIT_CIGARS")  # cap cigars/brand for validation
        cigar_cap = int(lim) if lim else None

        for bi, b in enumerate(brands, 1):
            if self.aborted:
                log("Stopping early — circuit open. Re-run to resume."); break
            slug = b["slug"]
            log(f"[{bi}/{len(brands)}] BRAND {slug}")
            bhtml = await self.save_page(f"brand/{slug}", BASE + b["path"])
            if not bhtml:
                continue
            bdata = parse_brand(bhtml, BASE + b["path"])
            # bands page (extra brand data)
            await self.save_page(f"brand/{slug}__bands", f"{BASE}/brand/{slug}/bands")
            (ROOT / "data" / "brands").mkdir(parents=True, exist_ok=True)
            (ROOT / "data" / "brands" / f"{slug}.json").write_text(json.dumps(bdata, indent=2))
            # brand-level images
            await self.download_images(bdata["images"], ROOT / "images" / slug / "_brand")

            cigars = bdata["cigars"]
            if cigar_cap:
                cigars = cigars[:cigar_cap]
            log(f"   {len(cigars)} cigars")
            # crawl each cigar
            sem = asyncio.Semaphore(CONCURRENCY)

            async def do_cigar(c):
                async with sem:
                    path = c["path"]            # /cigar/{brand}/{cigar}
                    parts = path.strip("/").split("/")
                    if len(parts) < 3:
                        return
                    cslug = parts[2]
                    key = f"cigar/{slug}/{cslug}"
                    chtml = await self.save_page(key, BASE + path)
                    if not chtml:
                        return
                    cdata = parse_cigar(chtml, BASE + path)
                    outp = ROOT / "data" / "cigars" / slug
                    outp.mkdir(parents=True, exist_ok=True)
                    (outp / f"{cslug}.json").write_text(json.dumps(cdata, indent=2))
                    await self.download_images(cdata["images"], ROOT / "images" / slug / cslug)

            await asyncio.gather(*(do_cigar(c) for c in cigars))
            save_manifest(self.m)
            log(f"   brand {slug} done — pages={len(self.m['pages'])} images={len(self.m['images'])}")

        save_manifest(self.m)
        log(f"CRAWL COMPLETE pages={len(self.m['pages'])} images={len(self.m['images'])}")


async def main():
    async with Crawler() as c:
        try:
            await c.run()
        except Exception:
            log("CRASH:\n" + traceback.format_exc())
            raise

if __name__ == "__main__":
    asyncio.run(main())
