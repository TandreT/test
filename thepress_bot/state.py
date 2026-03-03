import json
import os
import difflib
import sqlite3
from datetime import datetime
from typing import List, Dict, Any, Optional
from utils import log

def get_db_path():
    from config import config
    # Replace .json with .db in the state file path
    path = getattr(config, 'STATE_FILE', 'state.json')
    if path.endswith('.json'):
        path = path.replace('.json', '.db')
    return path

class State:
    def __init__(self) -> None:
        self.db_path = get_db_path()
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()

            # Key-Value store for simple state (last_topic_index, last_run, counts)
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS kv_store (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
            ''')

            # Queue for pending/published articles
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS articles (
                    id TEXT PRIMARY KEY,
                    title TEXT,
                    body TEXT,
                    category_id INTEGER,
                    topic_name TEXT,
                    image_path TEXT,
                    source_url TEXT,
                    tags TEXT,
                    seo_desc TEXT,
                    ai_tool TEXT,
                    status TEXT,
                    published_url TEXT,
                    added_at TEXT
                )
            ''')

            # History for duplicate checking
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS published_history (
                    url TEXT PRIMARY KEY,
                    title TEXT,
                    title_clean TEXT,
                    body_hash TEXT,
                    date TEXT
                )
            ''')

            # Analytics
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS analytics (
                    date TEXT,
                    topic_name TEXT,
                    ai_tool TEXT,
                    count INTEGER,
                    PRIMARY KEY (date, topic_name, ai_tool)
                )
            ''')
            conn.commit()

    def _get_kv(self, key: str, default: Any = None) -> Any:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT value FROM kv_store WHERE key = ?", (key,))
            row = cursor.fetchone()
            if row:
                try:
                    return json.loads(row[0])
                except:
                    return row[0]
            return default

    def _set_kv(self, key: str, value: Any) -> None:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            val_str = json.dumps(value) if not isinstance(value, str) else value
            cursor.execute("INSERT OR REPLACE INTO kv_store (key, value) VALUES (?, ?)", (key, val_str))
            conn.commit()

    def get_next_topic(self) -> Optional[Dict[str, Any]]:
        from config import config
        topics = config.TOPICS
        if not topics: return None
        last_idx = self._get_kv("last_topic_index", -1)
        idx = (last_idx + 1) % len(topics)
        self._set_kv("last_topic_index", idx)
        return topics[idx]

    def is_duplicate_topic(self, new_title: str, new_body: Optional[str] = None, threshold: Optional[float] = None) -> bool:
        if threshold is None:
            try:
                from config import config
                threshold = config.SIMILARITY_THRESHOLD
            except: threshold = 0.7
        if not new_title: return False
        
        # Clean title for more accurate comparison
        new_title_clean = "".join(e for e in new_title.lower() if e.isalnum())
        
        # We only take the first 1000 chars of the body for comparison to save time
        new_body_clean = ""
        if new_body:
            new_body_clean = "".join(e for e in new_body.lower() if e.isalnum())[:1000]

        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT title_clean, body_hash FROM published_history ORDER BY date DESC LIMIT 500")
            rows = cursor.fetchall()
            
            for existing_title_clean, existing_body in rows:
                if not existing_title_clean: continue
                
                # 1. Exact match title
                if new_title_clean == existing_title_clean:
                    return True

                # 2. Fuzzy match title
                sim = difflib.SequenceMatcher(None, new_title_clean, existing_title_clean).ratio()
                if sim > threshold: return True

                # 3. Fuzzy match body (if provided and exists in history)
                if new_body_clean and existing_body:
                    # Fast fail check: If the lengths of the body texts are vastly different, skip the expensive SequenceMatcher
                    len1, len2 = len(new_body_clean), len(existing_body)
                    max_possible_ratio = (2.0 * min(len1, len2)) / (len1 + len2) if (len1 + len2) > 0 else 0

                    if max_possible_ratio < threshold:
                        continue

                    body_sim = difflib.SequenceMatcher(None, new_body_clean, existing_body).ratio()
                    if body_sim > threshold:
                        return True

            return False

    def add_to_queue(self, article_data: Dict[str, Any]) -> None:
        article_id = datetime.now().strftime("%Y%m%d%H%M%S%f")
        added_at = datetime.now().isoformat()
        tags_str = json.dumps(article_data.get("tags", []))

        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO articles
                (id, title, body, category_id, topic_name, image_path, source_url, tags, seo_desc, ai_tool, status, added_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                article_id, article_data.get("title"), article_data.get("body"),
                article_data.get("category_id"), article_data.get("topic_name"),
                article_data.get("image_path"), article_data.get("source_url"),
                tags_str, article_data.get("seo_desc"), article_data.get("ai_tool"),
                article_data.get("status", "pending"), added_at
            ))
            conn.commit()

    def get_queue(self) -> List[Dict[str, Any]]:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM articles ORDER BY added_at ASC")
            columns = [col[0] for col in cursor.description]
            results = []
            for row in cursor.fetchall():
                item = dict(zip(columns, row))
                if item.get("tags"):
                    try: item["tags"] = json.loads(item["tags"])
                    except: item["tags"] = []
                results.append(item)
            return results

    def remove_from_queue(self, article_id: str) -> None:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM articles WHERE id = ?", (str(article_id),))
            conn.commit()

    def remove_multiple_from_queue(self, article_ids: List[str]) -> None:
        if not article_ids: return
        placeholders = ','.join('?' * len(article_ids))
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute(f"DELETE FROM articles WHERE id IN ({placeholders})", tuple(str(i) for i in article_ids))
            conn.commit()

    def clear_queue(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM articles WHERE status != 'published'")
            conn.commit()

    def mark_as_published(self, article_id: str, url: str) -> None:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("UPDATE articles SET status = 'published', published_url = ? WHERE id = ?", (url, str(article_id)))
            conn.commit()

    def has_been_published(self, url: str) -> bool:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT 1 FROM published_history WHERE url = ?", (url,))
            return cursor.fetchone() is not None

    def record_publish(self, topic_name: Optional[str] = None, ai_tool: str = "chatgpt") -> None:
        count = self._get_kv("published_count", 0) + 1
        self._set_kv("published_count", count)
        self._set_kv("last_run", datetime.now().isoformat())

        today = datetime.now().strftime("%Y-%m-%d")
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO analytics (date, topic_name, ai_tool, count)
                VALUES (?, ?, ?, 1)
                ON CONFLICT(date, topic_name, ai_tool)
                DO UPDATE SET count = count + 1
            ''', (today, topic_name or "Unknown", ai_tool.lower()))
            conn.commit()

    def get_next_topic_batch(self, batch_size: int = 2) -> List[Dict[str, Any]]:
        from config import config
        topics = config.TOPICS
        if not topics: return []
        
        last_idx = self._get_kv("last_topic_index", -1)
        selected = []
        
        for _ in range(batch_size):
            last_idx = (last_idx + 1) % len(topics)
            selected.append(topics[last_idx])
            
        self._set_kv("last_topic_index", last_idx)
        return selected

    def record_published_url(self, url: str, title: str, body: Optional[str] = None) -> None:
        body_hash = ""
        if body:
            body_hash = "".join(e for e in body.lower() if e.isalnum())[:1000]

        title_clean = "".join(e for e in title.lower() if e.isalnum())
        date_str = datetime.now().isoformat()

        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT OR REPLACE INTO published_history (url, title, title_clean, body_hash, date)
                VALUES (?, ?, ?, ?, ?)
            ''', (url, title, title_clean, body_hash, date_str))

            # Keep only the last 500 rows to save space, but since it's sqlite we can keep more if we want.
            # Keeping 2000 for better duplicate checks
            cursor.execute('''
                DELETE FROM published_history
                WHERE url NOT IN (
                    SELECT url FROM published_history ORDER BY date DESC LIMIT 2000
                )
            ''')
            conn.commit()
