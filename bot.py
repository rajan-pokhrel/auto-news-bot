import os
import re
import json
import html
import time
import urllib.parse
import feedparser
import requests
from bs4 import BeautifulSoup

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

GEMINI_KEYS = [k.strip() for k in os.environ.get("GEMINI_API_KEYS", "").split(",") if k.strip()]
GROQ_KEYS = [k.strip() for k in os.environ.get("GROQ_API_KEYS", "").split(",") if k.strip()]

# सक्रिय Gemini र Groq मोडेलहरूको लिस्ट (एउटा नचले अर्को अटोमेटिक चल्छ)
GEMINI_MODELS = ["gemini-3-flash-preview", "gemini-2.5-flash-lite", "gemini-2.0-flash"]
GROQ_MODELS = ["llama-3.1-8b-instant", "qwen/qwen3-32b", "meta-llama/llama-4-scout-17b-16e-instruct"]

HISTORY_FILE = "seen_data.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

# अहिले तुरुन्तै २ वटा टेस्ट पोस्ट पठाउन True छ (टेस्ट सफल भएपछि False गरौँला)
FORCE_TEST_NOW = True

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
                return set(data.get("links", [])), list(data.get("titles", []))
        except Exception:
            return set(), []
    return set(), []


def save_history(links, titles):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(
            {"links": list(links)[-2500:], "titles": titles[-300:]},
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
            article_text = " ".join([p for p in paragraphs if len(p) > 40])[:4000]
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
                "generationConfig": {"temperature": 0.7, "maxOutputTokens": 450},
            }
            try:
                resp = requests.post(url, json=payload, timeout=20)
                if resp.status_code == 200:
                    gemini_idx = (gemini_idx + attempt + 1) % total
                    data = resp.json()
                    return data["candidates"][0]["content"]["parts"][0]["text"].strip()
                if resp.status_code == 404:
                    break  # यो मोडेल उपलब्ध छैन, अर्को मोडेलमा जाने
                print(f"Gemini ({model_name}) key #{(gemini_idx + attempt) % total + 1} status: {resp.status_code}")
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
                "temperature": 0.7,
                "max_tokens": 450,
            }
            try:
                resp = requests.post(url, headers=headers, json=payload, timeout=20)
                if resp.status_code == 200:
                    groq_idx = (groq_idx + attempt + 1) % total
                    data = resp.json()
                    text = data["choices"][0]["message"]["content"].strip()
                    # यदि qwen मोडेलले <think> ट्याग दियो भने हटाउने
                    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
                    return text
                if resp.status_code == 404:
                    break
                print(f"Groq ({model_name}) key #{(groq_idx + attempt) % total + 1} status: {resp.status_code}")
            except Exception as e:
                print(f"Groq error: {e}")
    return None


def call_multi_ai(prompt):
    result = call_gemini_pool(prompt)
    if not result:
        result = call_groq_pool(prompt)
    return result


def generate_fb_post(title, text):
    prompt = (
        "You are an expert Facebook Page Growth & Monetization Strategist. "
        "Rewrite the following news story into a 100% original, deeply humanized, high-retention Facebook post "
        "that strictly complies with Facebook Content Monetization Policies.\n\n"
        "STRICT RULES:\n"
        "1. NO URLs, NO website names, NO 'according to TechCrunch/IGN/etc.', and NO source citations.\n"
        "2. NO engagement bait (never say 'like and share', 'comment below', 'tag a friend').\n"
        "3. Start with a strong, curiosity-driven 1-2 line Hook that makes people tap 'See more'.\n"
        "4. Explain the core story in simple, conversational, natural human language (short paragraphs).\n"
        "5. Include 3 crisp bullet points (using '•') highlighting why this matters to everyday users/gamers/creators.\n"
        "6. End with 1 thoughtful, natural discussion question and 3 relevant hashtags.\n"
        "7. Keep the total length between 650 and 880 characters so it fits cleanly in a photo caption.\n"
        "8. Output ONLY the ready-to-paste Facebook post text (no intro, no markdown asterisks **).\n\n"
        f"Topic Headline: {title}\n"
        f"Reference Facts: {text}"
    )
    post = call_multi_ai(prompt)
    if not post:
        return None

    post = re.sub(r"http\S+|www\.\S+", "", post)
    post = post.replace("**", "").strip()
    return post[:980]


def fetch_pollinations_image(title, article_text):
    visual_prompt_req = (
        "Read the tech/gaming news headline and context below, then write an 18-word physical scene description "
        "for an editorial cover photograph.\n"
        "CRITICAL RULES TO PREVENT MISINTERPRETATION:\n"
        "- NEVER use ambiguous words like 'chips', 'apple', 'python', 'bug', 'mouse', 'cloud', or 'cookies'.\n"
        "- Instead, describe the EXACT physical hardware or scene (e.g., use 'glowing silicon microprocessor circuit board' "
        "instead of 'chips'; 'sleek smartphone on minimalist desk' instead of 'apple'; 'dark computer screen with programming code' "
        "instead of 'python'; 'futuristic server room' instead of 'cloud').\n"
        "- Describe only physical objects, lighting, and environment. No text, no logos, no words.\n\n"
        f"Headline: {title}\n"
        f"Context: {article_text[:500]}"
    )
    scene = call_multi_ai(visual_prompt_req)

    if not scene:
        scene = "futuristic glowing silicon microprocessor circuit board and modern computer hardware in dark studio"

    clean_scene = re.sub(r"[^a-zA-Z0-9\s,]", "", scene).strip()[:160]
    full_prompt = (
        f"{clean_scene}, high-tech editorial photography, dramatic studio lighting, "
        "ultra realistic, 8k resolution, clean composition, no text, no watermark"
    )
    encoded = urllib.parse.quote(full_prompt)
    negative = urllib.parse.quote("food, potato chips, snacks, fruit, apple fruit, animals, insects, cartoon, text, watermark, logo")
    seed = int(time.time()) % 100000

    img_url = (
        f"https://image.pollinations.ai/prompt/{encoded}"
        f"?width=1080&height=1080&model=flux&nologo=true&seed={seed}&negative={negative}"
    )

    try:
        resp = requests.get(img_url, headers=HEADERS, timeout=35)
        if resp.status_code == 200 and "image" in resp.headers.get("Content-Type", ""):
            return resp.content
    except Exception as e:
        print(f"Pollinations image download error: {e}")
    return None


def send_ready_fb_post(fb_text, image_bytes):
    safe_caption = html.escape(fb_text)

    if image_bytes:
        photo_api = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
        files = {"photo": ("fb_post.jpg", image_bytes, "image/jpeg")}
        data = {
            "chat_id": CHAT_ID,
            "caption": safe_caption[:1020],
            "parse_mode": "HTML",
        }
        try:
            resp = requests.post(photo_api, data=data, files=files, timeout=30)
            if resp.status_code == 200:
                print("SUCCESS: Sent photo + caption to Telegram!")
                return True
            print(f"Telegram sendPhoto failed: {resp.status_code} - {resp.text}")
        except Exception as e:
            print(f"Telegram photo upload error: {e}")

    msg_api = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    resp = requests.post(
        msg_api,
        json={"chat_id": CHAT_ID, "text": safe_caption[:4000], "parse_mode": "HTML"},
        timeout=15,
    )
    print(f"Telegram sendMessage status: {resp.status_code}")
    return resp.status_code == 200


def main():
    print(f"Loaded {len(GEMINI_KEYS)} Gemini keys and {len(GROQ_KEYS)} Groq keys.")
    seen_links, recent_titles = load_history()

    with open("feeds.txt", "r", encoding="utf-8") as f:
        feeds = [line.strip() for line in f if line.strip() and not line.strip().startswith("#")]

    updated = False
    posts_sent_this_run = 0
    MAX_POSTS_PER_RUN = 2 if FORCE_TEST_NOW else 4

    for feed_url in feeds:
        if posts_sent_this_run >= MAX_POSTS_PER_RUN:
            break

        try:
            resp = requests.get(feed_url, headers=HEADERS, timeout=15)
            parsed = feedparser.parse(resp.content)
        except Exception:
            continue

        entries = parsed.entries[:2]
        for entry in reversed(entries):
            if posts_sent_this_run >= MAX_POSTS_PER_RUN:
                break

            link = entry.get("link", "").strip()
            title = entry.get("title", "").strip()
            if not link or not title:
                continue

            if not FORCE_TEST_NOW and link in seen_links:
                continue

            if not FORCE_TEST_NOW and is_similar_topic(title, recent_titles):
                seen_links.add(link)
                updated = True
                continue

            print(f"Processing article: {title}")
            article_text = extract_article_text(entry, link)
            if len(article_text) < 80:
                print("Skipped: article text too short.")
                continue

            fb_post = generate_fb_post(title, article_text)
            if fb_post:
                image_bytes = fetch_pollinations_image(title, article_text)
                if send_ready_fb_post(fb_post, image_bytes):
                    posts_sent_this_run += 1
                    seen_links.add(link)
                    recent_titles.append(title)
                    updated = True
                    time.sleep(3)
            else:
                print("ERROR: Both Gemini and Groq failed to generate text for this article.")

    print(f"Finished run. Total posts sent: {posts_sent_this_run}")
    if updated:
        save_history(seen_links, recent_titles)


if __name__ == "__main__":
    main()
