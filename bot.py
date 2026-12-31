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

GEMINI_KEYS = [k.strip() for k in os.environ.get("GEMINI_API_KEYS", "").split(",") if k.strip()]
GROQ_KEYS = [k.strip() for k in os.environ.get("GROQ_API_KEYS", "").split(",") if k.strip()]

GEMINI_MODELS = ["gemini-3-flash-preview", "gemini-2.5-flash-lite", "gemini-2.0-flash"]
GROQ_MODELS = ["llama-3.1-8b-instant", "qwen/qwen3-32b", "meta-llama/llama-4-scout-17b-16e-instruct"]

HISTORY_FILE = "seen_data.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

STOPWORDS = {
    "the", "a", "an", "and", "or", "but", "in", "on", "at", "to", "for",
    "of", "with", "by", "is", "are", "was", "were", "be", "been", "as",
    "it", "its", "this", "that", "from", "new", "how", "why", "what",
    "will", "can", "now", "just", "over", "into", "after", "about", "more"
}

gemini_idx = 0
groq_idx = 0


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
                # पुराना रिसेट गर्न v2 प्रयोग गरिएको छ
                if data.get("version") == "v2":
                    return set(data.get("links", [])), list(data.get("titles", []))
        except Exception:
            pass
    return set(), []


def save_history(links, titles):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(
            {
                "version": "v2",
                "links": list(links)[-2500:],
                "titles": titles[-300:],
            },
            f,
            indent=2,
        )


def extract_article_text(entry, link):
    article_text = ""
    try:
        resp = requests.get(link, headers=HEADERS, timeout=12)
        if resp.status_code == 200:
            soup = BeautifulSoup(resp.text, "html.parser")
            paragraphs = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
            article_text = " ".join([p for p in paragraphs if len(p) > 40])[:4500]
    except Exception:
        pass

    if not article_text:
        raw_sum = entry.get("summary", "") or entry.get("description", "")
        article_text = BeautifulSoup(raw_sum, "html.parser").get_text(" ", strip=True)[:2500]

    return article_text


def call_gemini_pool(prompt):
    global gemini_idx
    if not GEMINI_KEYS:
        return None

    total = len(GEMINI_KEYS)
    for model_name in GEMINI_MODELS:
        for attempt in range(total):
            current_key = GEMINI_KEYS[(gemini_idx + attempt) % total]
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={current_key}"
            payload = {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.8, "maxOutputTokens": 1200},
            }
            try:
                resp = requests.post(url, json=payload, timeout=25)
                if resp.status_code == 200:
                    gemini_idx = (gemini_idx + attempt + 1) % total
                    data = resp.json()
                    return data["candidates"][0]["content"]["parts"][0]["text"].strip()
                if resp.status_code == 404:
                    break
            except Exception as e:
                print(f"Gemini error: {e}")
    return None


def call_groq_pool(prompt):
    global groq_idx
    if not GROQ_KEYS:
        return None

    total = len(GROQ_KEYS)
    for model_name in GROQ_MODELS:
        for attempt in range(total):
            current_key = GROQ_KEYS[(groq_idx + attempt) % total]
            url = "https://api.groq.com/openai/v1/chat/completions"
            headers = {
                "Authorization": f"Bearer {current_key}",
                "Content-Type": "application/json",
            }
            payload = {
                "model": model_name,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.8,
                "max_tokens": 1200,
            }
            try:
                resp = requests.post(url, headers=headers, json=payload, timeout=25)
                if resp.status_code == 200:
                    groq_idx = (groq_idx + attempt + 1) % total
                    data = resp.json()
                    text = data["choices"][0]["message"]["content"].strip()
                    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
                    return text
                if resp.status_code == 404:
                    break
            except Exception as e:
                print(f"Groq error: {e}")
    return None


def call_multi_ai(prompt):
    result = call_gemini_pool(prompt)
    if not result:
        result = call_groq_pool(prompt)
    return result


def clean_human_text(text):
    """कुनै पनि URL, ड्यास (—/–/-), एरो (→/->), र markdown चिन्ह हटाएर प्राकृतिक बनाउने"""
    text = re.sub(r"http\S+|www\.\S+", "", text)
    text = text.replace("**", "").replace("##", "").replace("__", "")
    # Em-dash, en-dash, arrows र hyphen bullets सफा गर्ने
    text = text.replace("—", ", ").replace("–", ", ")
    text = text.replace("→", "").replace("->", "").replace("=>", "")
    text = re.sub(r"(?m)^\s*[-*•]\s+", "", text)
    text = re.sub(r"\s+-\s+", ", ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def generate_fb_post(title, text):
    prompt = (
        "Write an engaging, 100% human-sounding Facebook status update based on the news facts below. "
        "It must look like a real tech/gaming creator personally wrote it after reading the news, completely undetectable as AI.\n\n"
        "STRICT WRITING & MONETIZATION RULES:\n"
        "1. NEVER use em-dashes, hyphens as separators, bullet points, arrows, or markdown symbols.\n"
        "2. NEVER include any website names, links, or phrases like 'according to reports' or 'in a recent article'.\n"
        "3. NEVER use engagement bait like 'like and share', 'comment below', or 'tag someone'.\n"
        "4. Start with a strong, natural 2-line opening hook that sparks genuine curiosity.\n"
        "5. Write 3 short, punchy paragraphs explaining what happened, why it actually matters to everyday users, and what changes next.\n"
        "6. End with one natural, thoughtful question to spark real conversation, followed by 3 clean hashtags on the last line.\n"
        "7. Complete every single sentence properly. Total length should be around 150 to 210 words.\n"
        "8. Output ONLY the final Facebook status text.\n\n"
        f"Topic: {title}\n"
        f"Details: {text}"
    )
    raw_post = call_multi_ai(prompt)
    if not raw_post:
        return None
    return clean_human_text(raw_post)


def send_telegram_pair(title, link, source, fb_status):
    msg_api = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    # १. पहिले मूल लिंक (तपाईंलाई फोटो/समाचार हेर्न सजिलो होस् भनेर)
    safe_source = html.escape(source)
    safe_title = html.escape(title)
    safe_link = html.escape(link, quote=True)
    link_msg = f"📰 <b>{safe_source}</b>\n{safe_title}\n🔗 {safe_link}"

    r1 = requests.post(
        msg_api,
        json={"chat_id": CHAT_ID, "text": link_msg, "parse_mode": "HTML"},
        timeout=15,
    )
    if r1.status_code != 200:
        return False

    time.sleep(0.8)

    # २. त्यसको ठीक तल सिधै कपी-पेस्ट गर्न मिल्ने पूरा Facebook Status
    safe_status = html.escape(fb_status)
    r2 = requests.post(
        msg_api,
        json={"chat_id": CHAT_ID, "text": safe_status[:4000], "parse_mode": "HTML"},
        timeout=15,
    )
    return r2.status_code == 200


def main():
    seen_links, recent_titles = load_history()
    is_fresh_start = len(seen_links) == 0

    with open("feeds.txt", "r", encoding="utf-8") as f:
        feeds = [line.strip() for line in f if line.strip() and not line.strip().startswith("#")]

    updated = False
    posts_sent = 0
    MAX_POSTS_PER_HOUR = 2  # हरेक १ घण्टामा २ वटा उत्कृष्ट पोस्ट

    for feed_url in feeds:
        if posts_sent >= MAX_POSTS_PER_HOUR:
            break

        try:
            resp = requests.get(feed_url, headers=HEADERS, timeout=15)
            parsed = feedparser.parse(resp.content)
        except Exception:
            continue

        source_name = parsed.feed.get("title", "Tech Update")
        entries = parsed.entries[:2]

        for idx, entry in enumerate(reversed(entries)):
            if posts_sent >= MAX_POSTS_PER_HOUR:
                break

            link = entry.get("link", "").strip()
            title = entry.get("title", "").strip()
            if not link or not title or link in seen_links:
                continue

            if is_fresh_start and idx < len(entries) - 1:
                seen_links.add(link)
                recent_titles.append(title)
                updated = True
                continue

            if is_similar_topic(title, recent_titles):
                seen_links.add(link)
                updated = True
                continue

            article_text = extract_article_text(entry, link)
            if len(article_text) < 80:
                seen_links.add(link)
                updated = True
                continue

            fb_status = generate_fb_post(title, article_text)
            if fb_status and send_telegram_pair(title, link, source_name, fb_status):
                posts_sent += 1
                seen_links.add(link)
                recent_titles.append(title)
                updated = True
                time.sleep(2)

    print(f"Run complete. Sent {posts_sent} posts.")
    if updated:
        save_history(seen_links, recent_titles)


if __name__ == "__main__":
    main()
