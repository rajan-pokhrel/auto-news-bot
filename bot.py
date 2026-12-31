import os
import re
import json
import html
import time
import feedparser
import requests

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
HISTORY_FILE = "seen_data.json"

STOPWORDS = {
    "the", "a", "an", "and", "or", "but", "in", "on", "at", "to", "for",
    "of", "with", "by", "is", "are", "was", "were", "be", "been", "as",
    "it", "its", "this", "that", "from", "new", "how", "why", "what",
    "will", "can", "now", "just", "over", "into", "after", "about", "more"
}


def get_keywords(title):
    words = re.findall(r"[a-z0-9]+", title.lower())
    return {w for w in words if len(w) > 2 and w not in STOPWORDS}


def is_similar_topic(new_title, recent_titles, threshold=0.45):
    new_kw = get_keywords(new_title)
    if len(new_kw) < 2:
        return False
    for old_title in recent_titles:
        old_kw = get_keywords(old_title)
        if not old_kw:
            continue
        overlap = len(new_kw & old_kw)
        smaller = min(len(new_kw), len(old_kw))
        if smaller > 0 and (overlap / smaller) >= threshold:
            return True
    return False


def load_history():
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return set(data.get("links", [])), list(data.get("titles", []))
        except Exception:
            return set(), []
    return set(), []


def save_history(links, titles):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(
            {
                "links": list(links)[-2500:],
                "titles": titles[-300:],  # पछिल्लो ३०० शीर्षकसँग Topic दाँज्ने
            },
            f,
            indent=2,
        )


def send_telegram(title, link, source):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    safe_source = html.escape(source)
    safe_title = html.escape(title)
    safe_link = html.escape(link, quote=True)

    text = f"📰 <b>{safe_source}</b>\n\n{safe_title}\n\n🔗 <a href='{safe_link}'>Read Full Post</a>"
    payload = {
        "chat_id": CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }
    try:
        resp = requests.post(url, json=payload, timeout=15)
        if resp.status_code == 429:
            retry_after = resp.json().get("parameters", {}).get("retry_after", 5)
            time.sleep(retry_after)
            requests.post(url, json=payload, timeout=15)
    except Exception as e:
        print(f"Telegram send error: {e}")


def main():
    seen_links, recent_titles = load_history()
    is_first_run = len(seen_links) == 0

    with open("feeds.txt", "r", encoding="utf-8") as f:
        feeds = [
            line.strip()
            for line in f
            if line.strip() and not line.strip().startswith("#")
        ]

    updated = False
    headers = {"User-Agent": "Mozilla/5.0 (compatible; PersonalNewsBot/1.0)"}

    for feed_url in feeds:
        try:
            resp = requests.get(feed_url, headers=headers, timeout=15)
            parsed = feedparser.parse(resp.content)
        except Exception as e:
            print(f"Failed to fetch {feed_url}: {e}")
            continue

        source_name = parsed.feed.get("title", "Tech & AI Update")
        # प्रत्येक साइटको पछिल्लो २ वटा पोस्ट मात्र हेर्ने
        entries = parsed.entries[:2]

        for idx, entry in enumerate(reversed(entries)):
            link = entry.get("link", "").strip()
            title = entry.get("title", "New Post").strip()
            if not link or link in seen_links:
                continue

            # पहली पटक चल्दा स्प्याम नहोस् भनेर सबभन्दा पछिल्लो १ वटा मात्र पठाउने
            if is_first_run and idx < len(entries) - 1:
                seen_links.add(link)
                recent_titles.append(title)
                updated = True
                continue

            # उही टपिक/समाचार अर्को साइटमा दोहोरिएको छ भने नपठाउने
            if is_similar_topic(title, recent_titles):
                print(f"Skipped duplicate topic: {title}")
                seen_links.add(link)
                updated = True
                continue

            send_telegram(title, link, source_name)
            seen_links.add(link)
            recent_titles.append(title)
            updated = True
            time.sleep(0.5)

    if updated:
        save_history(seen_links, recent_titles)


if __name__ == "__main__":
    main()
