import asyncio
import os
import random
from typing import Dict, List, Optional, Any
import httpx
from bs4 import BeautifulSoup
from googlenewsdecoder import new_decoderv1
from playwright.async_api import async_playwright, BrowserContext, Page
from playwright_stealth import stealth_async
import trafilatura
from config import config, SCRAPER_PROFILES_DIR
from utils import log, retry, clean_text, humanize_behavior
from state import State

# в”Ђв”Ђв”Ђ Google News Topic IDs (section-based) в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ
GOOGLE_NEWS_TOPIC_IDS = {
    "NATION":      "CAAqIggKIhxDQkFTRHdvSkwyMHZNRFZxYUdjU0FtVnVLQUFQAQ",
    "WORLD":       "CAAqJggKIiBDQkFTRWdvSUwyMHZNRFZ4ZERBU0FtVnVHZ0pWVXlnQVAB",
    "POLITICS":    "CAAqIQgKIhtDQkFTRGdvSUwyMHZNRFZ4ZERBU0FtVnVLQUFQAQ",
    "TECHNOLOGY":  "CAAqJggKIiBDQkFTRWdvSUwyMHZNRGRqTVhZU0FtVnVHZ0pWVXlnQVAB",
    "BUSINESS":    "CAAqJggKIiBDQkFTRWdvSUwyMHZNRGx6TVdZU0FtVnVHZ0pWVXlnQVAB",
    "SPORTS":      "CAAqJggKIiBDQkFTRWdvSUwyMHZNRFp1ZEdvU0FtVnVHZ0pWVXlnQVAB",
    "SCIENCE":     "CAAqJggKIiBDQkFTRWdvSUwyMHZNRFp0Y1RjU0FtVnVHZ0pWVXlnQVAB",
    "HEALTH":      "CAAqIQgKIhtDQkFTRGdvSUwyMHZNR3QwTlRFU0FtVnVLQUFQAQ",
    "ENTERTAINMENT": "CAAqJggKIiBDQkFTRWdvSUwyMHZNREpxYW5RU0FtVnVHZ0pWVXlnQVAB",
}

async def _create_browser(pw: Any) -> BrowserContext:
    """Enterprise-grade persistent context for scraper with anti-detect features."""
    resolutions = [{"width": 1920, "height": 1080}, {"width": 1366, "height": 768}, {"width": 1440, "height": 900}, {"width": 1536, "height": 864}]
    res = random.choice(resolutions)

    context = await pw.chromium.launch_persistent_context(
        SCRAPER_PROFILES_DIR,
        headless=config.HEADLESS_MODE,
        args=[
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
            "--disable-infobars",
            "--window-position=0,0",
            "--ignore-certificate-errors",
            "--ignore-certificate-errors-spki-list"
        ],
        user_agent=config.USER_AGENT,
        viewport=res,
        ignore_default_args=["--enable-automation"],
        color_scheme="dark" if random.random() > 0.5 else "light"
    )

    # Hide webdriver navigator property
    await context.add_init_script("""
        Object.defineProperty(navigator, 'webdriver', {
            get: () => undefined
        })
    """)

    return context

async def handle_popups(page: Page) -> None:
    try:
        # 1. Nuclear CSS: Hide overlays and common AD containers
        await page.add_style_tag(content="""
            [class*="cookie"], [id*="cookie"], [class*="consent"], [id*="consent"],
            [class*="modal"], [id*="modal"], [class*="overlay"], [id*="overlay"],
            [class*="popup"], [id*="popup"], [class*="banner"], [id*="banner"],
            [class*="ads-"], [id*="ads-"], [class*="ad-container"], .ad-slot, .ad-unit,
            [style*="position: fixed"], [style*="position:fixed"],
            iframe[src*="googleads"], iframe[id*="google_ads"],
            .tp-modal, .tp-backdrop, .cmp-container, #onetrust-consent-sdk, .qc-cmp2-container { 
                display: none !important; 
                visibility: hidden !important; 
                opacity: 0 !important; 
                pointer-events: none !important;
                z-index: -1 !important;
            }
            body, html { 
                overflow: auto !important; 
                position: static !important; 
                height: auto !important;
            }
        """)

        # 2. Advanced JavaScript to click 'Accept' and remove AD elements
        await page.evaluate('''() => {
            const exact_keywords = ["accept", "agree", "allow", "ok", "got it", "accept all", "accept cookies", "i accept", "allow all", "consent", "i agree", "accept all cookies"];
            const includes_keywords = ["accept", "agree", "allow", "consent", "got it"];
            const clickButtons = (root) => {
                const elements = root.querySelectorAll('button, a, span, div');
                for (const el of elements) {
                    const text = (el.innerText || el.textContent || "").trim().toLowerCase();
                    const isMatch = exact_keywords.includes(text) || (text.length < 30 && includes_keywords.some(kw => text.includes(kw)));
                    if (isMatch) {
                        try {
                            if (el.offsetWidth > 0 && el.offsetHeight > 0) {
                                el.click();
                            }
                        } catch(e) {}
                    }
                    if (el.shadowRoot) clickButtons(el.shadowRoot);
                }
            };
            clickButtons(document);

            // Remove persistent Ad banners
            document.querySelectorAll('[id*="ad"], [class*="ad"]').forEach(el => {
                if (el.innerText.length < 50 && el.querySelectorAll('img, iframe').length > 0) {
                    el.remove();
                }
            });
            
            document.body.style.overflow = 'auto';
            document.documentElement.style.overflow = 'auto';
        }''')
        await asyncio.sleep(1)
    except: pass

async def _extract_article(page: Page) -> Optional[Dict[str, Any]]:
    try:
        title = await page.title()
        print(f"[DEBUG] Page Title: {title}")
        
        # Try to find featured image from meta tags first
        featured_image = None
        for meta_sel in ["meta[property='og:image']", "meta[name='twitter:image']", "link[rel='image_src']"]:
            try:
                el = await page.query_selector(meta_sel)
                if el:
                    content = await el.get_attribute("content") or await el.get_attribute("href")
                    if content and content.startswith("http"):
                        featured_image = content
                        print(f"[DEBUG] Found featured image in meta: {featured_image}")
                        break
            except: continue

        # Phase 2: Modern Extraction using Trafilatura (Industry Standard)
        html_content = await page.content()
        extracted = trafilatura.extract(
            html_content,
            include_comments=False,
            include_tables=False,
            no_fallback=False
        )
        
        if extracted and len(extracted) > 600:
            clean_body = extracted
            print(f"[DEBUG] Content extracted via Trafilatura ({len(clean_body)} chars).")
        else:
            print(f"[DEBUG] Trafilatura failed or returned short text. Falling back to targeted DOM extraction.")
            # Extreme fallback: try to find the largest div with text
            body_html = await page.evaluate('''() => {
                let largestDiv = null;
                let maxLen = 0;
                document.querySelectorAll('article, .article-body, main, .story-body, .entry-content, .post-content, #article-body, div').forEach(el => {
                    // Ignore obvious ad, nav, and footer sections
                    if(el.className.match(/ad|nav|menu|footer|sidebar|comment|related|popup/i)) return;
                    if(el.id.match(/ad|nav|menu|footer|sidebar|comment|related|popup/i)) return;

                    const len = el.innerText.length;
                    if (len > maxLen) {
                        maxLen = len;
                        largestDiv = el;
                    }
                });
                return largestDiv ? largestDiv.innerText : document.body.innerText;
            }''')
            clean_body = clean_text(body_html)
            print(f"[DEBUG] Using fallback body extraction ({len(clean_body)} chars).")

        imgs: List[str] = []
        if not featured_image:
            # Try to grab the largest image in the content area if no meta image is found
            imgs_srcs = await page.evaluate('''() => {
                let srcs = [];
                document.querySelectorAll('article img, main img, .entry-content img').forEach(img => {
                    let src = img.src || img.dataset.src;
                    if (src && src.startsWith('http') && img.width > 300) {
                        srcs.push(src);
                    }
                });
                return srcs;
            }''')
            if imgs_srcs:
                featured_image = imgs_srcs[0]

        
        # --- Content-based Paywall/Subscription Detection ---
        paywall_keywords = [
            "subscribe to continue reading", "please log in to read", "create an account to read",
            "this article is for subscribers", "to read the full article", "subscribe for unlimited access",
            "log in or register to continue", "read the rest of this story with a free account",
            "this is a premium article", "become a member to read", "sign in to read the full article",
            "subscription required", "to continue reading, please subscribe", "already a subscriber? log in",
            "sign up to continue reading", "unlock this article", "read this article for free by signing up"
        ]
        
        body_lower = clean_body.lower()
        for kw in paywall_keywords:
            if kw in body_lower:
                print(f"[DEBUG] Article rejected due to Paywall/Subscription text: '{kw}'")
                return None
                
        if len(clean_body) < config.MIN_ARTICLE_LEN: 
            print(f"[DEBUG] Article too short ({len(clean_body)} < {config.MIN_ARTICLE_LEN})")
            return None

        return {
            "title": title.strip(),
            "body": clean_body,
            "featured_image": featured_image if featured_image else (imgs[0] if imgs else None),
            "source_url": page.url
        }
    except Exception as e:
        print(f"[DEBUG] Extraction error: {e}")
        return None

async def get_article_candidates(google_topic: str, state: State, rss_url: Optional[str] = None) -> List[Dict[str, str]]:
    if not rss_url:
        from scraper import GOOGLE_NEWS_TOPIC_IDS
        topic_id = GOOGLE_NEWS_TOPIC_IDS.get(google_topic.upper())
        if topic_id:
            rss_url = f"https://news.google.com/rss/topics/{topic_id}?hl={config.SCRAPER_LANG}&gl={config.SCRAPER_REGION}&ceid={config.SCRAPER_CEID}"
        else:
            rss_url = f"https://news.google.com/rss/search?q={google_topic}&hl={config.SCRAPER_LANG}&gl={config.SCRAPER_REGION}&ceid={config.SCRAPER_CEID}"

    print(f"[DEBUG] RSS URL: {rss_url}")
    try:
        async with httpx.AsyncClient(timeout=25.0, follow_redirects=True) as client:      
            resp = await client.get(rss_url, headers={"User-Agent": config.USER_AGENT})   
            print(f"[DEBUG] Status Code: {resp.status_code}")
            soup = BeautifulSoup(resp.text, "xml")
            items = soup.find_all("item", limit=15)
            print(f"[DEBUG] Found {len(items)} items in RSS.")
            results = []
            for item in items:
                try:
                    url = None
                    raw_link = item.link.text.strip() if item.link else ""
                    
                    # If it's a Google News URL, we must decode it. Otherwise, use it directly.
                    if "news.google.com" in raw_link or "news.url.google.com" in raw_link:
                        decoded = new_decoderv1(raw_link)
                        if isinstance(decoded, dict) and decoded.get('status'):
                            url = decoded['decoded_url']
                        elif isinstance(decoded, str):
                            url = decoded
                    else:
                        url = raw_link # Standard RSS URL (like rss.app)

                    if url:
                        # --- PROFESSIONAL FILTERING SYSTEM ---
                        
                        # 1. Skip non-article URLs
                        unwanted_paths = ["/live/", "/live-updates", "latest-news-updates", "/privacy-policy", "/terms-and-conditions", "/video-"]
                        if any(x in url.lower() for x in unwanted_paths):
                            print(f"[DEBUG] Skipping unwanted URL type: {url}")
                            continue
                            
                        # 2. Skip strictly Paywalled or Subscription-only Domains
                        paywall_domains = [
                            "nytimes.com", "washingtonpost.com", "wsj.com", "bloomberg.com", 
                            "thetimes.co.uk", "ft.com", "economist.com", "businessinsider.com",
                            "theathletic.com", "wired.com", "reuters.com", "telegraph.co.uk",
                            "newyorker.com", "bostonglobe.com", "latimes.com", "theatlantic.com", "theguardian.com",
                            "forbes.com", "theglobeandmail.com", "chicagotribune.com", "sfchronicle.com",
                            "seattletimes.com", "dallasnews.com", "miamiherald.com", "inquirer.com", "nypost.com",
                            "houstonchronicle.com", "ajc.com", "medium.com", "harvardbusinessreview.org",
                            "thehill.com/premium", "independent.co.uk"
                        ]
                        domain_blocked = False
                        for domain in paywall_domains:
                            if domain in url.lower():
                                print(f"[DEBUG] Skipping Paywalled Domain: {url}")
                                domain_blocked = True
                                break
                                
                        if domain_blocked:
                            continue

                        if not state.has_been_published(url):
                            results.append({"url": url, "title": item.title.text})        
                except Exception as e:
                    print(f"[DEBUG] Decode error: {e}")
            return results
    except Exception as e:
        print(f"[DEBUG] Request error: {e}")
        return []

@retry(attempts=3, delay=5.0)
async def scrape_specific_article(url: str, state: State) -> Optional[Dict[str, Any]]:
    async with async_playwright() as pw:
        context = None
        try:
            context = await _create_browser(pw)
            page = await context.new_page()

            # --- COMPREHENSIVE AD & TRACKER BLOCKING ---
            blocked_domains = [
                "google-analytics.com", "doubleclick.net", "googlesyndication.com",
                "googleadservices.com", "googletagmanager.com", "googletagservices.com",
                "adnxs.com", "adsystem.com", "casalemedia.com", "openx.net",
                "pubmatic.com", "rubiconproject.com", "taboola.com", "outbrain.com",
                "criteo.com", "amazon-adsystem.com", "ad-delivery.net", "adnxs.com",
                "scorecardresearch.com", "quantserve.com", "facebook.net", "facebook.com/tr/",
                "ads-twitter.com", "ads.linkedin.com", "onetrust.com", "cookiebot.com",
                "quantcast.mgr.consensu.org", "trustarc.com", "cookie-script.com"
            ]
            
            async def block_unwanted(route):
                url = route.request.url.lower()
                if any(domain in url for domain in blocked_domains):
                    await route.abort()
                elif route.request.resource_type in ["image", "media", "font"] and "og:image" not in url:
                    # Only allow images if they are likely to be article images
                    await route.abort()
                else:
                    await route.continue_()
            
            await page.route("**/*", block_unwanted)
            # -------------------------

            # Apply Playwright Stealth to evade bot detection
            await stealth_async(page)

            await page.goto(url, wait_until="domcontentloaded", timeout=45000)
            await asyncio.sleep(random.uniform(1.5, 3.5))

            # Complex Human Behavior (Bezier curves and read-pause simulation)
            await humanize_behavior(page)
            await handle_popups(page)

            # Simulate real reading speed scrolling before extraction
            await page.evaluate('''async () => {
                const pause = ms => new Promise(res => setTimeout(res, ms));
                const totalHeight = document.body.scrollHeight;
                let currentPos = window.scrollY;
                let attempts = 0;
                while (currentPos < totalHeight / 2 && attempts < 15) { // Scroll halfway through
                    window.scrollBy(0, Math.floor(Math.random() * 300) + 100);
                    await pause(Math.floor(Math.random() * 800) + 400); // Read pause

                    let newPos = window.scrollY;
                    if (newPos === currentPos) break; // Break if we hit the bottom of a short page
                    currentPos = newPos;
                    attempts++;
                }
            }''')
            await asyncio.sleep(1)

            return await _extract_article(page)
        finally:
            if context: await context.close()
