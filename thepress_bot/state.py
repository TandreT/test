import json
import os
import difflib
import tempfile
from datetime import datetime
from typing import List, Dict, Any, Optional

def get_config_paths():
    from config import STATE_FILE
    return STATE_FILE

class State:
    def __init__(self) -> None:
        self.state_file = get_config_paths()
        self.data: Dict[str, Any] = self._load()

    def _load(self) -> Dict[str, Any]:
        default_data = {
            "last_topic_index": -1,
            "published_urls": [],
            "published_count": 0,
            "last_run": None,
            "pending_queue": [],
            "analytics": {
                "daily_stats": {},
                "topic_performance": {},
                "ai_usage": {"chatgpt": 0, "gemini": 0}
            }
        }
        if not os.path.exists(self.state_file): return default_data
        try:
            with open(self.state_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                for key, val in default_data.items():
                    if key not in data: data[key] = val
                return data
        except: return default_data

    def _save(self) -> None:
        try:
            dir_name = os.path.dirname(self.state_file)
            fd, tmp_path = tempfile.mkstemp(dir=dir_name, prefix="state_tmp_", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=2)
            os.replace(tmp_path, self.state_file)
        except: pass

    def get_next_topic(self) -> Optional[Dict[str, Any]]:
        from config import config
        topics = config.TOPICS
        if not topics: return None
        idx = (self.data.get("last_topic_index", -1) + 1) % len(topics)
        self.data["last_topic_index"] = idx
        self._save()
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

        for entry in self.data.get("published_urls", []):
            existing_title = ""
            existing_body = ""
            if isinstance(entry, str):
                existing_title = entry
            elif isinstance(entry, dict):
                existing_title = entry.get("title", "")
                existing_body = entry.get("body_hash", "")
            
            if not existing_title: continue
            
            existing_title_clean = "".join(e for e in existing_title.lower() if e.isalnum())
            
            # 1. Exact match title
            if new_title_clean == existing_title_clean:
                return True
                
            # 2. Fuzzy match title
            sim = difflib.SequenceMatcher(None, new_title_clean, existing_title_clean).ratio()
            if sim > threshold: return True
            
            # 3. Fuzzy match body (if provided and exists in history)
            if new_body_clean and existing_body:
                # Fast fail check: If the lengths of the body texts are vastly different, skip the expensive SequenceMatcher
                len_diff = abs(len(new_body_clean) - len(existing_body))
                max_len = max(len(new_body_clean), len(existing_body))

                # If length difference alone makes it impossible to reach the threshold, skip
                if max_len > 0 and (1 - len_diff / max_len) < threshold:
                    continue

                body_sim = difflib.SequenceMatcher(None, new_body_clean, existing_body).ratio()
                if body_sim > threshold:
                    return True

        return False

    def add_to_queue(self, article_data: Dict[str, Any]) -> None:
        article_data["id"] = datetime.now().strftime("%Y%m%d%H%M%S%f")
        article_data["added_at"] = datetime.now().isoformat()
        self.data.setdefault("pending_queue", []).append(article_data)
        self._save()

    def get_queue(self) -> List[Dict[str, Any]]:
        return self.data.get("pending_queue", [])
    def remove_from_queue(self, article_id: str) -> None:
        self.data["pending_queue"] = [a for a in self.data.get("pending_queue", []) if a.get("id") != str(article_id)]
        self._save()

    def remove_multiple_from_queue(self, article_ids: List[str]) -> None:
        ids_set = set(str(i) for i in article_ids)
        self.data["pending_queue"] = [a for a in self.data.get("pending_queue", []) if a.get("id") not in ids_set]
        self._save()

    def clear_queue(self) -> None:
        self.data["pending_queue"] = []
        self._save()

    def mark_as_published(self, article_id: str, url: str) -> None:
        for article in self.data.get("pending_queue", []):
            if article.get("id") == str(article_id):
                article["status"] = "published"
                article["published_url"] = url
                break
        self._save()

    def has_been_published(self, url: str) -> bool:
        for entry in self.data.get("published_urls", []):
            if isinstance(entry, str):
                if entry == url: return True
            elif isinstance(entry, dict):
                if entry.get("url") == url: return True
        return False

    def record_publish(self, topic_name: Optional[str] = None, ai_tool: str = "chatgpt") -> None:
        self.data["published_count"] = self.data.get("published_count", 0) + 1
        self.data["last_run"] = datetime.now().isoformat()
        an = self.data.setdefault("analytics", {})
        today = datetime.now().strftime("%Y-%m-%d")
        ds = an.setdefault("daily_stats", {})
        ds[today] = ds.get(today, 0) + 1
        if topic_name:
            tp = an.setdefault("topic_performance", {})
            tp[topic_name] = tp.get(topic_name, 0) + 1
        ai = an.setdefault("ai_usage", {})
        ai[ai_tool.lower()] = ai.get(ai_tool.lower(), 0) + 1
        self._save()

    def get_next_topic_batch(self, batch_size: int = 2) -> List[Dict[str, Any]]:
        from config import config
        topics = config.TOPICS
        if not topics: return []
        
        last_idx = self.data.get("last_topic_index", -1)
        selected = []
        
        for _ in range(batch_size):
            last_idx = (last_idx + 1) % len(topics)
            selected.append(topics[last_idx])
            
        self.data["last_topic_index"] = last_idx
        self._save()
        return selected

    def record_published_url(self, url: str, title: str, body: Optional[str] = None) -> None:
        body_hash = ""
        if body:
            body_hash = "".join(e for e in body.lower() if e.isalnum())[:1000]

        self.data.setdefault("published_urls", []).append({
            "url": url,
            "title": title,
            "body_hash": body_hash,
            "date": datetime.now().isoformat()
        })
        self.data["published_urls"] = self.data["published_urls"][-500:]
        self._save()
