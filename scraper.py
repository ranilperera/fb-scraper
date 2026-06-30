"""
Facebook public page post scraper using Playwright.
Extracts post text and image URLs without requiring login.
"""

import asyncio
import re
from dataclasses import dataclass, field
from playwright.async_api import async_playwright, Page


@dataclass
class FacebookPost:
    url: str
    page_name: str = ""
    post_text: str = ""
    image_urls: list[str] = field(default_factory=list)
    timestamp: str = ""
    error: str = ""


async def _dismiss_overlays(page: Page):
    """Close cookie banners and login prompts if they appear."""
    selectors = [
        '[aria-label="Close"]',
        '[data-testid="cookie-policy-manage-dialog-accept-button"]',
        'div[role="dialog"] [aria-label="Close"]',
    ]
    for sel in selectors:
        try:
            btn = page.locator(sel).first
            if await btn.is_visible(timeout=2000):
                await btn.click()
                await page.wait_for_timeout(500)
        except Exception:
            pass


async def _extract_images(page: Page) -> list[str]:
    """Extract image URLs from the post, filtering out avatars and icons."""
    image_urls = []
    seen = set()

    # Look for images in the post content area
    imgs = await page.query_selector_all('img[src]')
    for img in imgs:
        src = await img.get_attribute('src') or ''
        # Facebook CDN images (scontent) are actual post photos
        if 'scontent' in src and src not in seen:
            # Skip tiny images (avatars, icons) ONLY when an explicit size is given
            # and is small. Facebook sizes most photos via CSS, so width/height
            # attributes are usually absent — in that case keep the image.
            width = await img.get_attribute('width')
            height = await img.get_attribute('height')
            try:
                if (width is not None and int(width) < 100) or \
                   (height is not None and int(height) < 100):
                    continue
            except ValueError:
                pass
            seen.add(src)
            image_urls.append(src)

    return image_urls


async def _expand_see_more(page: Page):
    """Click 'See more' toggles so long post bodies are fully visible before reading.

    Facebook truncates long posts behind a `div[role="button"]` reading "See more".
    Clicking it expands the text in place and the control becomes "See less", so we
    repeatedly click the first remaining "See more" until none are left (capped).
    """
    for _ in range(8):
        try:
            btn = page.get_by_role("button", name=re.compile(r"^\s*see more\s*$", re.I)).first
            if await btn.is_visible(timeout=1000):
                await btn.click(timeout=1500)
                await page.wait_for_timeout(300)
            else:
                break
        except Exception:
            break


async def _extract_post_text(page: Page) -> str:
    """Extract the main post text content."""
    # Try multiple selectors Facebook uses for post text
    selectors = [
        '[data-ad-comet-preview="message"]',
        '[data-ad-preview="message"]',
        'div[dir="auto"] > div[dir="auto"]',
        '.xdj266r',  # Facebook internal class (may change)
    ]
    for sel in selectors:
        try:
            el = page.locator(sel).first
            if await el.is_visible(timeout=2000):
                text = await el.inner_text()
                if len(text.strip()) > 20:
                    return text.strip()
        except Exception:
            pass

    # Fallback: grab all visible text blocks and find the longest
    divs = await page.query_selector_all('div[dir="auto"]')
    best = ""
    for div in divs:
        try:
            text = (await div.inner_text()).strip()
            if len(text) > len(best):
                best = text
        except Exception:
            pass
    return best


_GENERIC_NAMES = {"intro", "about", "posts", "photos", "videos", "reels", "home", "menu"}


async def _extract_page_name(page: Page) -> str:
    """Extract the hotel page name.

    og:title is the most reliable source on public Facebook pages; the <title>
    is a good fallback. The h2 is only used as a last resort and is rejected when
    it matches a generic sidebar label (e.g. "Intro").
    """
    try:
        og = await page.get_attribute("meta[property='og:title']", "content")
        if og and og.strip():
            return og.split('|')[0].strip()
    except Exception:
        pass
    try:
        title = await page.title()
        name = title.split('|')[0].strip()
        if name:
            return name
    except Exception:
        pass
    try:
        h2 = (await page.locator('h2').first.inner_text(timeout=3000)).strip()
        if h2 and h2.lower() not in _GENERIC_NAMES:
            return h2
    except Exception:
        pass
    return ""


_TIME_RE = re.compile(
    r"^(just now|yesterday|"
    r"\d+\s*(s|m|h|d|w|y|min|mins|hr|hrs|hour|hours|day|days|week|weeks|month|months|year|years)\b|"
    r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2}(,?\s+\d{4})?)",
    re.I,
)


def _looks_like_time(s: str) -> bool:
    s = (s or "").strip()
    return bool(s) and len(s) <= 30 and bool(_TIME_RE.match(s))


async def _extract_timestamp(page: Page) -> str:
    """Extract the post timestamp.

    Legacy layouts exposed `abbr[data-utime]`; current Facebook renders the
    timestamp as a permalink whose accessible name is a relative or absolute time
    (e.g. "3d", "5h", "June 15"). We try the legacy node first, then scan link
    labels for the first time-like string.
    """
    try:
        el = page.locator('abbr[data-utime]').first
        if await el.count():
            ts = await el.get_attribute('title')
            if ts:
                return ts
            utime = await el.get_attribute('data-utime')
            if utime:
                from datetime import datetime, timezone
                return datetime.fromtimestamp(int(utime), tz=timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
    except Exception:
        pass
    try:
        labels = await page.eval_on_selector_all(
            "a[role='link'], a[aria-label]",
            "els => els.map(e => (e.getAttribute('aria-label') || e.innerText || '').trim())",
        )
        for label in labels:
            if _looks_like_time(label):
                return label
    except Exception:
        pass
    return ""


async def scrape_post(url: str, headless: bool = True) -> FacebookPost:
    """
    Scrape a public Facebook post by URL.
    Returns a FacebookPost dataclass with text, images, and metadata.
    """
    result = FacebookPost(url=url)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=headless)
        context = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
            locale="en-US",
            viewport={"width": 1280, "height": 800},
        )
        page = await context.new_page()

        # Block unnecessary resources to speed up loading
        await page.route("**/*.{woff,woff2,ttf,otf}", lambda r: r.abort())

        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            await page.wait_for_timeout(2500)
            await _dismiss_overlays(page)
            await page.wait_for_timeout(1000)
            await _expand_see_more(page)

            result.page_name = await _extract_page_name(page)
            result.post_text = await _extract_post_text(page)
            result.image_urls = await _extract_images(page)
            result.timestamp = await _extract_timestamp(page)

        except Exception as e:
            result.error = str(e)
        finally:
            await browser.close()

    return result


if __name__ == "__main__":
    import sys
    url = sys.argv[1] if len(sys.argv) > 1 else "https://www.facebook.com/photo"
    post = asyncio.run(scrape_post(url))
    print(f"Page:      {post.page_name}")
    print(f"Timestamp: {post.timestamp}")
    print(f"Images:    {len(post.image_urls)}")
    print(f"Text:\n{post.post_text[:500]}")
    if post.error:
        print(f"Error: {post.error}")
