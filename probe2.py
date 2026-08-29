"""Probe an individual cigar page: dump visible text + all img srcs so we can see what
'technical data' fields and images the page actually carries."""
import asyncio, re, sys
from playwright.async_api import async_playwright
UA=("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
async def main():
    url=sys.argv[1]
    async with async_playwright() as pw:
        b=await pw.chromium.launch(headless=True,args=["--no-sandbox","--disable-dev-shm-usage"])
        ctx=await b.new_context(user_agent=UA,viewport={"width":1280,"height":900},locale="en-US")
        page=await ctx.new_page()
        r=await page.goto(url,timeout=60000,wait_until="networkidle")
        print("STATUS:",r.status if r else -1)
        html=await page.content()
        open("/mnt/projects/dev/cubancigarwebsite/raw_html/_probe_cigar.html","w").write(html)
        # visible text
        txt=await page.inner_text("body")
        print("=== VISIBLE TEXT (first 2500 chars) ===")
        print(txt[:2500])
        print("=== IMG SRCS ===")
        imgs=await page.eval_on_selector_all("img","els=>els.map(e=>e.src)")
        for i in sorted(set(imgs)): print("  ",i)
        # tables
        print("=== TABLE CELLS ===")
        cells=await page.eval_on_selector_all("table td, table th","els=>els.map(e=>e.innerText)")
        print(cells[:60])
        await b.close()
asyncio.run(main())
