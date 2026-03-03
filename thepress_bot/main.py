import asyncio
import os
import sys
import time
import schedule

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import config, refresh_config, TEMP_IMAGE_PATH
from state import State
from scraper import get_article_candidates, scrape_specific_article
from ai_rewriter import rewrite_article, fact_check, smart_filter_article
from image_handler import get_image
from publisher import publish_article
from utils import log

async def publish_oldest_from_queue(state: State):
    """Finds the oldest pending article in the queue and publishes it."""
    queue = state.get_queue()
    pending = [a for a in queue if a.get("status") != "published"]
    
    if not pending:
        log.info("Queue is empty. No articles to drip-publish.")
        return False
    
    # Oldest is the first one in the list (added first)
    article = pending[0]
    log.info(f"Drip-Publishing oldest article from queue: {article['title']}")
    
    try:
        pub_url = await publish_article(
            title=article["title"],
            body=article["body"],
            category_id=article["category_id"],
            image_path=article["image_path"],
            source_url=article.get("source_url"),
            tags=article.get("tags", []),
            seo_desc=article.get("seo_desc", "")
        )
        
        if pub_url:
            log.info(f"Successfully Drip-Published: {pub_url}")
            state.record_publish(topic_name=article["topic_name"], ai_tool=article.get("ai_tool", "unknown"))
            state.mark_as_published(article["id"], pub_url)
            return True
        else:
            log.error(f"Drip-Publish failed for: {article['title']}")
    except Exception as e:
        log.error(f"Error in drip-publish: {e}")
    
    return False

async def run_cycle():
    refresh_config()
    state = State()
    
    # 1. SCRAPING PHASE
    selected_topics = state.get_next_topic_batch(batch_size=2)
    if selected_topics:
        log.info(f"SCRAPE PHASE - Processing {len(selected_topics)} topics.")
        for topic in selected_topics:
            try:
                log.info(f"Processing Topic: {topic['name']} (ID: {topic['wp_category_id']})")
                candidates = await get_article_candidates(topic["google_topic"], state, rss_url=topic.get("rss_url"))
                
                if not candidates:
                    log.warning(f"No candidates found for topic: {topic['name']}")
                    continue
                
                success_in_topic = False
                # Increase candidates to try if some fail
                for entry in candidates[:8]: 
                    if success_in_topic: break
                    
                    log.info(f"Trying candidate: {entry['url']}")
                    article = await scrape_specific_article(entry["url"], state)
                    
                    if not article:
                        log.warning(f"Could not scrape article from: {entry['url']}")
                        continue
                        
                    if state.is_duplicate_topic(article["title"], article.get("body")):
                        log.info(f"Skipping duplicate content/title: {article['title']}")
                        continue

                    # Phase 3: Fast Pre-filter & Metadata Generation
                    filter_data = await smart_filter_article(article["title"], article.get("body", ""))
                    if not filter_data.get("is_news", True):
                        log.info(f"Skipping junk article (AI Filtered): {article['title']}")
                        continue

                    # AI Phase
                    log.info(f"Sending to Browser AI for heavy rewriting: {article['title']}")
                    rewritten = await rewrite_article(article["title"], article["body"])
                    
                    if not rewritten or not rewritten.get("new_body") or len(rewritten.get("new_body", "")) < 400:
                        log.error(f"AI Rewriting failed or returned too little content for: {article['title']}")
                        continue

                    # Fact Check Phase
                    if config.PROMPT_FACT_CHECK:
                        checked_body = await fact_check(article["body"], rewritten["new_body"])
                        if checked_body and len(checked_body) > 400:
                            rewritten["new_body"] = checked_body

                    # Image Phase
                    image_path = await get_image(article.get("featured_image"), rewritten["new_title"])
                    if not image_path:
                        log.warning(f"No image found for: {rewritten['new_title']}. Using default if available.")

                    article_data = {
                        "title": rewritten["new_title"],
                        "body": rewritten["new_body"],
                        "category_id": topic["wp_category_id"],
                        "topic_name": topic["name"],
                        "image_path": image_path,
                        "source_url": article["source_url"],
                        # Use tags and seo_desc from the smart filter API if available, else from rewritten dict
                        "tags": filter_data.get("tags") or rewritten.get("tags", []),
                        "seo_desc": filter_data.get("seo_desc") or rewritten.get("seo_desc", ""),
                        "ai_tool": config.AI_TOOL,
                        "status": "pending"
                    }
                    
                    state.add_to_queue(article_data)
                    state.record_published_url(article["source_url"], rewritten["new_title"], article.get("body"))
                    log.info(f"Successfully added to queue: {rewritten['new_title']}")
                    success_in_topic = True
                    
            except Exception as e:
                log.error(f"Critical error in scrape phase for {topic['name']}: {e}", exc_info=True)

    # 2. PUBLISH PHASE (Drip Content)
    if config.AUTO_PUBLISH:
        log.info("PUBLISH PHASE - Checking queue for scheduled post.")
        published = await publish_oldest_from_queue(state)
        if published:
            log.info("Successfully published one article from queue.")
    else:
        log.info("Auto-Publish is OFF. Articles will remain in queue for manual review.")

    log.info("CYCLE COMPLETE.")

def _run_cycle_sync():
    try:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.run_until_complete(run_cycle())
        loop.close()
    except Exception as e: log.error(f"Sync error: {e}")

def main():
    log.info("ThepressBot Pro Operating...")
    _run_cycle_sync()
    interval = config.RUN_INTERVAL_MINUTES if config.RUN_INTERVAL_MINUTES > 0 else config.RUN_INTERVAL_HOURS * 60
    schedule.every(interval).minutes.do(_run_cycle_sync)
    while True:
        schedule.run_pending()
        time.sleep(30)

if __name__ == "__main__":
    main()
