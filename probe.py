"""One-shot probe: render the brands page through a real Chromium and dump HTML + a
quick structural summary so we can design the real scraper against ground truth."""
import asyncio, re, sys
from playwright.async_api import async_playwright

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

async def fetch(url):
    async with async_playwright() as pw:
        b = await pw.chromium.launch(headless=True,
                                     args=["--no-sandbox", "--disable-dev-shm-usage"])
        ctx = await b.new_context(user_agent=UA, viewport={"width":1280,"height":900},
                                  locale="en-US")
        page = await ctx.new_page()
        resp = await page.goto(url, timeout=60000, wait_until="networkidle")
        status = resp.status if resp else -1
        html = await page.content()
        await b.close()
        return status, html

async def main():
    url = sys.argv[1] if len(sys.argv) > 1 else "https://www.cubancigarwebsite.com/brands"
    status, html = await fetch(url)
    print("STATUS:", status, "BYTES:", len(html))
    open("/mnt/projects/dev/cubancigarwebsite/raw_html/_probe.html","w").write(html)
    title = re.search(r"<title>(.*?)</title>", html, re.I|re.S)
    print("TITLE:", title.group(1).strip() if title else None)
    links = sorted(set(re.findall(r'href="([^"]+)"', html)))
    brandish = [l for l in links if re.search(r"brand|cigar|line", l, re.I)]
    print("TOTAL LINKS:", len(links), "BRAND-ISH:", len(brandish))
    for l in brandish[:60]:
        print("  ", l)

asyncio.run(main())
