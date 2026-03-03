import asyncio
import os
import re
from typing import Dict, Any, Optional, List
from playwright.async_api import async_playwright, BrowserContext, Page
from config import config, GEMINI_URL, CHATGPT_URL

from utils import log

async def _create_ai_context(pw: Any) -> BrowserContext:
    user_data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "browser_profiles", "ai_sessions")
    return await pw.chromium.launch_persistent_context(
        user_data_dir, 
        headless=config.HEADLESS_MODE, 
        user_agent=config.USER_AGENT,
        args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        ignore_default_args=["--enable-automation"],
        viewport={"width": 1366, "height": 768}
    )

async def _wait_for_ai_response(page: Page, timeout: int = 150) -> str:
    log.info("Waiting for AI response...")
    await asyncio.sleep(5)
    last_text = ""
    stable_count = 0
    max_checks = timeout // 3
    
    # Selectors for different AI tools
    selectors = [
        ".prose", ".markdown", "[data-testid='chat-message-content']", 
        "message-content", "model-response", ".conversation-container"
    ]
    
    for i in range(max_checks):
        await asyncio.sleep(3)
        try:
            # Check for "Continue generating" buttons
            continue_btns = [
                "button:has-text('Continue generating')",
                "button:has-text('Keep generating')",
                "button[aria-label*='Continue']",
                ".btn-neutral:has-text('Continue')"
            ]
            for btn_sel in continue_btns:
                btn = await page.query_selector(btn_sel)
                if btn and await btn.is_visible():
                    log.info("Found 'Continue' button, clicking...")
                    await btn.click()
                    await asyncio.sleep(2)

            current_text = ""
            for sel in selectors:
                elements = await page.query_selector_all(sel)
                if elements:
                    # Get the last message from AI
                    current_text = await elements[-1].inner_text()
                    if current_text: break
            
            if current_text and len(current_text) > 10:
                if len(current_text) == len(last_text):
                    stable_count += 1
                    # If stable for ~9 seconds, assume finished
                    if stable_count >= 3: 
                        log.info(f"AI response stable. Final length: {len(current_text)}")
                        return current_text
                else:
                    stable_count = 0
                    last_text = current_text
                    if i % 5 == 0: log.debug(f"AI still typing... ({len(current_text)} chars)")
        except Exception as e:
            log.debug(f"Wait check error: {e}")
            continue
            
    return last_text

async def _send_prompt(page: Page, prompt: str) -> Optional[str]:
    # More comprehensive selector list for textareas
    selectors = [
        "#prompt-textarea", 
        "textarea[placeholder*='Message']",
        "div[contenteditable='true'][role='textbox']",
        "textarea", 
        "[role='textbox']"
    ]
    textarea = None
    for sel in selectors:
        try:
            textarea = await page.wait_for_selector(sel, timeout=10000)
            if textarea: 
                log.info(f"Found input via: {sel}")
                break
        except: continue
        
    if not textarea: 
        log.error("Could not find AI input textarea.")
        return None
        
    try:
        await textarea.click()
        # Using fill or insert_text for large prompts
        await page.keyboard.insert_text(prompt)
        await asyncio.sleep(1.5)
        
        # Try to find and click the send button
        send_selectors = [
            "button[data-testid='send-button']",
            "button[aria-label*='Send']",
            "button:has(svg[viewBox*='0 0 24 24'])",
            "button.absolute.right-2",
            "[data-testid='fruitjuice-send-button']"
        ]
        
        sent = False
        for btn_sel in send_selectors:
            btn = await page.query_selector(btn_sel)
            if btn and await btn.is_visible():
                await btn.click()
                sent = True
                log.info(f"Clicked send button: {btn_sel}")
                break
        
        if not sent:
            log.info("Send button not found or not clickable, pressing Enter...")
            await page.keyboard.press("Enter")
            
        return await _wait_for_ai_response(page)
    except Exception as e:
        log.error(f"Error sending prompt: {e}")
        return None

def _parse_ai_output(output: str, original_title: str) -> Dict[str, Any]:
    res = {"new_title": original_title, "new_body": "", "seo_desc": "", "tags": []}
    if not output: return res
    
    log.info(f"Parsing AI output (length: {len(output)})")
    
    # Pre-clean: Remove common AI conversational filler
    clean_output = re.sub(r'^(Sure|Certainly|Okay|Here is the rewritten article|Here is the headline).*?[:\n]', '', output, flags=re.IGNORECASE | re.DOTALL).strip()
    
    # Flexible patterns for extraction
    patterns = {
        "new_title": [
            r"TITLE:\s*(.*?)(?=\n(?:BODY|SEO_DESC|TAGS|STRUCTURE):|$)",
            r"HEADLINE:\s*(.*?)(?=\n(?:BODY|SEO_DESC|TAGS|STRUCTURE):|$)",
            r"^# (.*?)$",
            r"(.*?)(?=\n\nBODY:|$)"
        ],
        "new_body": [
            r"BODY:\s*(.*?)(?=\n(?:SEO_DESC|TAGS|STRUCTURE|SUMMARY):|$)",
            r"CONTENT:\s*(.*?)(?=\n(?:SEO_DESC|TAGS|STRUCTURE|SUMMARY):|$)",
            r"(?<=\n\n)(.*?)(?=\n\n(?:SEO_DESC|TAGS|SUMMARY):|$)"
        ],
        "seo_desc": [
            r"SEO_DESC:\s*(.*?)(?=\n(?:TAGS|STRUCTURE|SUMMARY):|$)",
            r"DESCRIPTION:\s*(.*?)(?=\n(?:TAGS|STRUCTURE|SUMMARY):|$)",
            r"SUMMARY:\s*(.*?)(?=\n(?:TAGS|STRUCTURE):|$)"
        ]
    }
    
    for key, p_list in patterns.items():
        for p in p_list:
            match = re.search(p, clean_output, re.S | re.I | re.M)
            if match and match.group(1).strip():
                res[key] = match.group(1).strip()
                break
    
    # Post-processing and fallbacks
    if not res["new_body"] or len(res["new_body"]) < 300:
        if len(clean_output) > 500:
            log.info("BODY not found via regex, extracting substantial text block.")
            # If TITLE: was found, try to take everything after it
            if "BODY:" in clean_output:
                res["new_body"] = clean_output.split("BODY:")[1].split("SEO_DESC:")[0].strip()
            else:
                res["new_body"] = clean_output
        
    # Final clean up: Remove any remaining tags
    for tag in ["BODY:", "TITLE:", "SEO_DESC:", "HEADLINE:", "CONTENT:", "DESCRIPTION:", "SUMMARY:"]:
        res["new_body"] = re.sub(f"^{tag}", "", res["new_body"], flags=re.I | re.M).strip()
        res["new_title"] = re.sub(f"^{tag}", "", res["new_title"], flags=re.I | re.M).strip()
        res["seo_desc"] = re.sub(f"^{tag}", "", res["seo_desc"], flags=re.I | re.M).strip()
            
    # Clean up markdown artifacts
    res["new_title"] = re.sub(r'^#+\s*', '', res["new_title"]).strip('* ')
    res["new_body"] = res["new_body"].replace("```html", "").replace("```", "").strip()
    
    # If title is just "TITLE", fallback to original
    if res["new_title"].upper() == "TITLE":
        res["new_title"] = original_title

    return res

async def rewrite_article(original_title: str, original_body: str) -> Optional[Dict[str, Any]]:
    if not config.PROMPT_ARTICLE: return None
    async with async_playwright() as pw:
        context = None
        try:
            context = await _create_ai_context(pw)
            page = await context.new_page()
            url = GEMINI_URL if config.AI_TOOL.lower() == "gemini" else CHATGPT_URL
            await page.goto(url, wait_until="domcontentloaded", timeout=60000)
            
            # Use the article prompt as the primary template
            final_prompt = config.PROMPT_ARTICLE
            
            # If the user has defined separate title/seo prompts and they aren't already integrated
            if config.PROMPT_TITLE and "{original_title}" in config.PROMPT_TITLE and "TITLE:" not in final_prompt:
                final_prompt += "\n\n" + config.PROMPT_TITLE
            if config.PROMPT_SEO and "{original_body}" in config.PROMPT_SEO and "SEO_DESC:" not in final_prompt:
                final_prompt += "\n\n" + config.PROMPT_SEO
                
            final_prompt = final_prompt.replace("{original_title}", original_title).replace("{original_body}", original_body[:8000])
            
            output = await _send_prompt(page, final_prompt)
            if not output: return None
            return _parse_ai_output(output, original_title)
        except Exception as e:
            log.error("Rewrite failed: " + str(e))
            return None
        finally:
            if context: await context.close()

import google.generativeai as genai

import json
from typing import Dict, Any

async def smart_filter_article(title: str, body: str) -> Dict[str, Any]:
    """Phase 3: Fast pre-filtering and metadata generation using Free Gemini API."""
    default_resp = {"is_news": True, "seo_desc": "", "tags": []}
    try:
        from dotenv import load_dotenv
        import os
        load_dotenv()
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            # If no API key is provided, we skip the fast filter and assume it's good
            return default_resp

        genai.configure(api_key=api_key)
        model = genai.GenerativeModel('gemini-1.5-flash')

        prompt = f"""
        Analyze the following text. Is it a complete, real news article, or is it just a promotional snippet, an ad, or a menu navigation list?

        If it is NOT a real news article, respond with this exact JSON:
        {{"is_news": false}}

        If it IS a real news article, generate a viral SEO meta description (max 155 chars) and 3-5 relevant WordPress tags. Respond with this exact JSON format:
        {{"is_news": true, "seo_desc": "Your SEO description here...", "tags": ["Tag1", "Tag2", "Tag3"]}}

        Do not include markdown blocks like ```json. Return ONLY the JSON object.

        Title: {title}
        Text: {body[:1500]}
        """

        response = await model.generate_content_async(prompt)
        if response and response.text:
            text = response.text.strip()
            # Clean markdown if AI ignored instructions
            if text.startswith("```json"): text = text[7:]
            if text.startswith("```"): text = text[3:]
            if text.endswith("```"): text = text[:-3]
            text = text.strip()

            try:
                data = json.loads(text)
                if not data.get("is_news", True):
                    log.info(f"Smart Filter rejected article: {title}")
                return {
                    "is_news": data.get("is_news", True),
                    "seo_desc": data.get("seo_desc", ""),
                    "tags": data.get("tags", [])
                }
            except json.JSONDecodeError:
                log.warning(f"Smart Filter JSON parsing failed. AI output: {text}")
                # Fallback to true if it at least tried
                return default_resp

        return default_resp
    except Exception as e:
        log.warning(f"Smart Filter API failed (fallback to accept): {e}")
        return default_resp

async def fact_check(orig: str, rew: str) -> str:
    if not config.PROMPT_FACT_CHECK: return rew
    log.info("Starting AI Fact Check...")
    async with async_playwright() as pw:
        context = None
        try:
            context = await _create_ai_context(pw)
            page = await context.new_page()
            url = GEMINI_URL if config.AI_TOOL.lower() == "gemini" else CHATGPT_URL
            await page.goto(url, wait_until="domcontentloaded", timeout=60000)
            
            final_prompt = config.PROMPT_FACT_CHECK.replace("{original_body}", orig[:5000]).replace("{rewritten_body}", rew[:5000])
            output = await _send_prompt(page, final_prompt)
            if not output or len(output) < 300: 
                log.warning("Fact check failed or returned too little text. Using original rewrite.")
                return rew
            return output
        except Exception as e:
            log.error("Fact check failed: " + str(e))
            return rew
        finally:
            if context: await context.close()
