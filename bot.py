import os
import re
import json
import html
import time
import feedparser
import requests
from bs4 import BeautifulSoup

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

HISTORY_FILE = "seen_data.json"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
}

# प्रत्येक मेसेज पठाएपछि Telegram लाई Instant View र Preview लोड गर्न दिने ग्याप (सेकेन्डमा)
SEND_DELAY_SECONDS = 30
MAX_ARTICLES_PER_RUN = 20

STOPWORDS = {
    "the", "a", "an", "and", "or", "but", "in", "on", "at", "to", "for",
    "of", "with", "by", "is", "are", "was", "were", "be", "been", "as",
    "it", "its", "this", "that", "from", "new", "how", "why", "what",
    "will", "can", "now", "just", "over", "into", "after", "about", "more",
    "best", "top", "year", "years", "first", "says", "said", "gets", "here"
}


def get_category_badge(raw_category):
    """feeds.txt को सेक्सन हेडिङ अनुसार आकर्षक Category Badge बनाउने"""
    label = re.sub(r"^\d+\.\s*", "", raw_category).strip()
    upper = label.upper()
    if "AI" in upper or "MACHINE" in upper or "LLM" in upper:
        return f"🤖 <b>{html.escape(label)}</b>"
    if "GAME" in upper or "GAMING" in upper or "ESPORT" in upper:
        return f"🎮 <b>{html.escape(label)}</b>"
    if "GADGET" in upper or "HARDWARE" in upper or "SMARTPHONE" in upper:
        return f"📱 <b>{html.escape(label)}</b>"
    if "CYBERSECURITY" in upper or "PRIVACY" in upper:
        return f"🛡️ <b>{html.escape(label)}</b>"
    if "SCIENCE" in upper or "ROBOTICS" in upper or "SPACE" in upper:
        return f"🚀 <b>{html.escape(label)}</b>"
    if "GOOGLE NEWS" in upper or "DISCOVERY" in upper:
        return f"🌐 <b>{html.escape(label)}</b>"
    if "TECH" in upper or "STARTUP" in upper:
        return f"💻 <b>{html.escape(label)}</b>"
    return f"📌 <b>{html.escape(label)}</b>"


def parse_feeds_with_categories(filename="feeds.txt"):
    """feeds.txt बाट सेक्सन हेडिङ र वेबसाइट URL जोडी बनाएर तान्ने (==== बोर्डर लाइन छोडेर)"""
    items = []
    seen_urls = set()
    current_category = "TECH & INDUSTRY"

    with open(filename, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            if line.startswith("#"):
                clean_cat = line.lstrip("#").strip()
                # "====" जस्ता सजावटी बोर्डर लाइन र फाइलको सुरुको हेडर इग्नोर गर्ने
                if not clean_cat or set(clean_cat) <= {"=", "-"}:
                    continue
                if re.match(r"^\d+\.\s+", clean_cat):
                    current_category = clean_cat
            elif line.startswith("http"):
                if line not in seen_urls:
                    seen_urls.add(line)
                    items.append((current_category, line))
    return items


def get_keywords(text):
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {w for w in words if len(w) > 2 and w not in STOPWORDS}


def is_duplicate_or_relatable(new_title, recent_titles):
    """एउटै वा मिल्दोजुल्दो टपिक अर्को वेबसाइटमा पहिल्यै आइसकेको छ कि जाँच गर्ने"""
    new_kw = get_keywords(new_title)
    if len(new_kw) < 2:
        return False

    for old_title in recent_titles[-400:]:
        old_kw = get_keywords(old_title)
        if not old_kw:
            continue
        common = new_kw & old_kw
        smaller = min(len(new_kw), len(old_kw))
        if (smaller > 0 and (len(common) / smaller) >= 0.45) or len(common) >= 3:
            return True
    return False


def load_history():
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if data.get("version") == "v6":
                    return set(data.get("links", [])), list(data.get("titles", []))
        except Exception:
            pass
    return set(), []


def save_history(links, titles):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(
            {
                "version": "v6",
                "links": list(links)[-4000:],
                "titles": titles[-800:],
            },
            f,
            indent=2,
            ensure_ascii=False,
        )


def clean_summary(entry):
    """RSS भित्रको सानो विवरण सफा गरेर १-२ वाक्य निकाल्ने"""
    raw = entry.get("summary", "") or entry.get("description", "")
    if not raw:
        return ""
    text = BeautifulSoup(raw, "html.parser").get_text(" ", strip=True)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > 210:
        cut = text[:210].rsplit(" ", 1)[0]
        text = cut.rstrip(".,;:") + "..."
    return text


def send_news_card(category, source, title, summary, link):
    msg_api = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    cat_badge = get_category_badge(category)
    safe_title = html.escape(title)
    safe_source = html.escape(source)
    safe_link = html.escape(link, quote=True)

    lines = [
        cat_badge,
        "",
        f"📰 <b>{safe_title}</b>",
    ]
    if summary and summary.lower() != title.lower():
        lines.append(f"<i>{html.escape(summary)}</i>")

    lines.append("")
    lines.append(f"🌐 <b>{safe_source}</b>")
    lines.append(f"🔗 {safe_link}")

    payload = {
        "chat_id": CHAT_ID,
        "text": "\n".join(lines),
        "parse_mode": "HTML",
        "link_preview_options": {
            "is_disabled": False,
            "url": link,
            "prefer_large_media": True,
            "show_above_text": False,
        },
    }

    try:
        resp = requests.post(msg_api, json=payload, timeout=20)
        if resp.status_code == 200:
            return True
        if resp.status_code == 429:
            retry_after = resp.json().get("parameters", {}).get("retry_after", 10)
            time.sleep(retry_after + 2)
            resp2 = requests.post(msg_api, json=payload, timeout=20)
            return resp2.status_code == 200
        print(f"Telegram API error: {resp.status_code} - {resp.text}")
    except Exception as e:
        print(f"Send error: {e}")
    return False


def main():
    seen_links, recent_titles = load_history()
    is_fresh_start = len(seen_links) == 0

    feed_items = parse_feeds_with_categories("feeds.txt")
    print(f"Loaded {len(feed_items)} unique feeds from feeds.txt")

    updated = False
    skipped_duplicates = 0
    ready_to_send = []

    # चरण १: पहिले सबै वेबसाइट स्क्यान र फिल्टर गरेर पठाउन योग्य न्युज जम्मा गर्ने
    print("Scanning all feeds and filtering duplicates...")
    for category, feed_url in feed_items:
        try:
            resp = requests.get(feed_url, headers=HEADERS, timeout=12)
            if resp.status_code != 200:
                print(f"[HTTP {resp.status_code}] Skipped: {feed_url}")
                continue
            parsed = feedparser.parse(resp.content)
        except Exception as e:
            print(f"Feed error ({feed_url}): {e}")
            continue

        source_name = parsed.feed.get("title", "News Update").strip()
        entries = parsed.entries[:3]

        for idx, entry in enumerate(reversed(entries)):
            link = entry.get("link", "").strip()
            title = entry.get("title", "").strip()
            if not link or not title:
                continue

            if link in seen_links:
                continue

            if is_fresh_start and idx < len(entries) - 1:
                seen_links.add(link)
                recent_titles.append(title)
                updated = True
                continue

            if is_duplicate_or_relatable(title, recent_titles):
                seen_links.add(link)
                skipped_duplicates += 1
                updated = True
                continue

            summary = clean_summary(entry)
            ready_to_send.append({
                "category": category,
                "source": source_name,
                "title": title,
                "summary": summary,
                "link": link,
            })
            # यही रनको अर्को वेबसाइटसँग नजुधोस् भनेर तुरुन्तै ट्र्याक गर्ने
            seen_links.add(link)
            recent_titles.append(title)

    # एक रनमा धेरै न्युज जम्मा भएमा MAX_ARTICLES_PER_RUN सम्म मात्र पठाउने, बाँकी अर्को रनमा आउन दिने
    if len(ready_to_send) > MAX_ARTICLES_PER_RUN:
        overflow = ready_to_send[MAX_ARTICLES_PER_RUN:]
        for item in overflow:
            seen_links.discard(item["link"])
        ready_to_send = ready_to_send[:MAX_ARTICLES_PER_RUN]

    total_ready = len(ready_to_send)
    print(f"Scan finished! Sending {total_ready} unique articles. Filtered {skipped_duplicates} duplicates.")

    # चरण २: जम्मा भएका न्युज ३०-३० सेकेन्डको ग्यापमा पठाउने
    sent_count = 0
    for i, item in enumerate(ready_to_send):
        print(f"[{i + 1}/{total_ready}] Sending: {item['title']}")
        if send_news_card(
            item["category"],
            item["source"],
            item["title"],
            item["summary"],
            item["link"],
        ):
            sent_count += 1
            updated = True
        else:
            seen_links.discard(item["link"])

        if i < total_ready - 1:
            print(f"Waiting {SEND_DELAY_SECONDS}s so Telegram loads Instant View & preview cleanly...")
            time.sleep(SEND_DELAY_SECONDS)

    print(f"All done! Successfully sent {sent_count}/{total_ready} articles.")
    if updated:
        save_history(seen_links, recent_titles)


if __name__ == "__main__":
    main()
