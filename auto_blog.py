import io
import os
import re
import json
import time
import urllib.parse
import requests
import feedparser
from PIL import Image
from requests.auth import HTTPBasicAuth
from google import genai
from google.genai import typesimport io
import os
import re
import json
import time
import textwrap
import urllib.parse
from datetime import datetime, timedelta, timezone
import requests
import feedparser
from PIL import Image, ImageDraw, ImageFont
from requests.auth import HTTPBasicAuth
from google import genai
from google.genai import types

# Load secrets from GitHub Actions
WP_URL = os.environ["WP_URL"].rstrip("/")
WP_USER = os.environ["WP_USER"]
WP_APP_PASSWORD = os.environ["WP_APP_PASSWORD"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]

auth = HTTPBasicAuth(WP_USER, WP_APP_PASSWORD)
client = genai.Client(api_key=GEMINI_API_KEY)

TREND_CATEGORIES = [
    "Sports",
    "Entertainment",
    "Technology",
    "Business & Finance",
    "Law and Government",
]


def _parse_traffic_volume(traffic_str):
    """'5,000+', '10K+', '1M+' jaisi strings ko integer volume mein convert karta hai."""
    if not traffic_str:
        return 0
    cleaned = str(traffic_str).upper().replace(",", "").replace("+", "").strip()
    try:
        if cleaned.endswith("M"):
            return int(float(cleaned[:-1]) * 1_000_000)
        if cleaned.endswith("K"):
            return int(float(cleaned[:-1]) * 1_000)
        return int(float(cleaned))
    except ValueError:
        return 0


def _get_last_post_category():
    """WordPress se pichli post ki category lata hai taaki category rotate ho sake."""
    try:
        url = f"{WP_URL}/wp-json/wp/v2/posts?per_page=1&status=publish,draft&_fields=title,categories"
        res = requests.get(url, auth=auth, timeout=20)
        if res.status_code == 200 and res.json():
            post = res.json()[0]
            cat_ids = post.get("categories") or []
            if cat_ids:
                cat_res = requests.get(f"{WP_URL}/wp-json/wp/v2/categories/{cat_ids[0]}", auth=auth, timeout=15)
                if cat_res.status_code == 200:
                    cat_name = cat_res.json().get("name", "").lower()
                    cat_slug = cat_res.json().get("slug", "").lower()
                    mapping = {
                        "sports": "Sports",
                        "entertainment": "Entertainment",
                        "tech": "Technology",
                        "technology": "Technology",
                        "business": "Business & Finance",
                        "business & finance": "Business & Finance",
                        "law-government": "Law and Government",
                        "law and government": "Law and Government",
                    }
                    return mapping.get(cat_slug) or mapping.get(cat_name)
    except Exception as e:
        print(f"Warning: Could not fetch last post category: {e}")
    return None


def _classify_topics_with_gemini(topics):
    """Gemini se trending topics ko 5 fixed categories mein classify karwata hai."""
    if not topics:
        return {}
    prompt = f"""
Classify each trending topic below into EXACTLY ONE of these 5 categories:
- Sports
- Entertainment
- Technology
- Business & Finance
- Law and Government

Topics:
{json.dumps(topics, ensure_ascii=False)}

Return ONLY a valid JSON object mapping each topic string to its category string.
"""
    for model_name in ("gemini-3.5-flash-lite", "gemini-2.0-flash"):
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.1,
                ),
            )
            parsed = json.loads(response.text)
            if isinstance(parsed, dict):
                return parsed
        except Exception as e:
            print(f"Warning: Topic classification failed on {model_name}: {e}")
    return {t: "Technology" for t in topics}


def get_existing_titles():
    """WordPress se pichle 100 Draft + Published posts ke titles lata hai."""
    url = f"{WP_URL}/wp-json/wp/v2/posts?per_page=100&status=publish,draft&_fields=title"
    for attempt in range(1, 4):
        try:
            res = requests.get(url, auth=auth, timeout=30)
            if res.status_code == 200:
                return [p["title"]["rendered"].lower() for p in res.json()]
            return []
        except requests.exceptions.RequestException as e:
            print(f"Warning: WordPress connection error in get_existing_titles (attempt {attempt}/3): {e}")
            if attempt < 3:
                time.sleep(5)
    print("Warning: Failed to fetch existing titles after 3 attempts. Returning empty list.")
    return []


def get_existing_posts(limit=15):
    """WordPress se pichle published posts ke title aur link lata hai."""
    url = f"{WP_URL}/wp-json/wp/v2/posts?_fields=title,link&status=publish&per_page={limit}"
    for attempt in range(1, 4):
        try:
            res = requests.get(url, auth=auth, timeout=30)
            if res.status_code == 200:
                posts = []
                for p in res.json():
                    title = p.get("title", {}).get("rendered", "").strip()
                    link = p.get("link", "").strip()
                    if title and link:
                        posts.append({"title": title, "link": link})
                return posts
            return []
        except requests.exceptions.RequestException as e:
            print(f"Warning: WordPress connection error in get_existing_posts (attempt {attempt}/3): {e}")
            if attempt < 3:
                time.sleep(5)
    print("Warning: Failed to fetch existing posts after 3 attempts. Returning empty list.")
    return []


def get_trending_topic(min_volume=5000, max_hours=4):
    """Google Trends India RSS se 5K+ volume aur last 4 hours ke naye topics uthakar Gemini se classify aur rotate karta hai."""
    rss_url = "https://trends.google.com/trending/rss?geo=IN"
    feed = feedparser.parse(rss_url)
    if not feed.entries:
        raise Exception("Koi trending topic nahi mila!")

    existing_titles = get_existing_titles()
    now_utc = datetime.now(timezone.utc)
    cutoff = now_utc - timedelta(hours=max_hours)

    candidates = []
    for entry in feed.entries:
        topic = entry.title.strip()
        if any(topic.lower() in title for title in existing_titles):
            continue

        traffic_val = _parse_traffic_volume(entry.get("ht_approx_traffic", ""))
        if traffic_val < min_volume:
            continue

        pub_parsed = entry.get("published_parsed") or entry.get("updated_parsed")
        if not pub_parsed:
            continue
        pub_dt = datetime(*pub_parsed[:6], tzinfo=timezone.utc)
        if pub_dt < cutoff:
            continue

        candidates.append(topic)

    if not candidates:
        raise Exception(f"Koi naya trending topic (volume >= {min_volume}, last {max_hours}h) nahi mila!")

    classified = _classify_topics_with_gemini(candidates)
    last_category = _get_last_post_category()

    for topic in candidates:
        cat = classified.get(topic, "Technology")
        if cat not in TREND_CATEGORIES:
            cat = "Technology"
        if last_category and cat != last_category:
            return topic, cat

    first_topic = candidates[0]
    first_cat = classified.get(first_topic, "Technology")
    if first_cat not in TREND_CATEGORIES:
        first_cat = "Technology"
    return first_topic, first_cat


def generate_article_and_seo(topic, related_posts=None):
    """Gemini se Hindi news article + SEO + Image Prompt JSON mein banwata hai."""
    if related_posts:
        posts_list = "\n".join(f'- Title: "{p["title"]}" | URL: {p["link"]}' for p in related_posts)
        internal_linking_instructions = f"""
6. Internal Linking (Important for SEO):
   - Below is a list of recently published posts on our blog:
{posts_list}
   - Naturally weave 1 to 2 relevant internal links into the article body where contextually appropriate using clean HTML anchor tags (e.g., <a href="URL" style="color:#e11d48; font-weight:600; text-decoration:underline;">anchor text</a>).
   - ONLY use URLs from the list above; do NOT invent or guess any URLs.
   - Where helpful, also add a colourful "यह भी पढ़ें (Read More)" box near the end of the article (e.g., <div style="background:#fdf2f8; border:1px solid #fbcfe8; border-left:4px solid #e11d48; padding:16px; border-radius:8px; margin:24px 0;">...</div>) with 2-3 relevant links.
   - If none of the listed posts are relevant to the current topic, skip internal links rather than forcing unrelated links."""
    else:
        internal_linking_instructions = ""

    prompt = f"""
You are an expert Hindi digital news journalist and SEO specialist. Write a detailed, engaging, and well-researched Hindi blog article on the trending topic: "{topic}".

Follow these strict requirements:
1. Language & Length:
   - Target word count: 1000-1300 words in Hindi (comprehensive, informative, engaging storytelling with clear paragraphs, bullet points, and reader-friendly flow).
   - Use natural, conversational Hindi (Devanagari script) mixed with common English/Hinglish terms where Indians naturally use them (e.g., Smartphone, AI, Match, Launch, Budget).
2. SEO & Readability:
   - Catchy, click-worthy Hindi Title (55-65 characters).
   - Include a crisp meta_title, meta_description (under 155 characters), a short English URL slug, and a focus_keyword.
3. Visual Layout & Rich HTML Formatting (Use clean inline CSS):
   - Start with a brief, engaging introduction followed by a colourful "मुख्य बिंदु (Key Highlights)" summary card: <div style="background:#f0f9ff; border-left:4px solid #0284c7; padding:16px; border-radius:8px; margin:20px 0;">...</div> with bullet points.
   - Use well-structured, styled <h2> headings (e.g., <h2 style="color:#0f172a; border-bottom:2px solid #e11d48; padding-bottom:6px; margin-top:28px;">...</h2>) for major sections.
   - Include at least one comparison/fact/specification HTML table styled cleanly:
     <table style="border-collapse:collapse; width:100%; margin:20px 0;"> with a #0f172a header row (white text, padding:10px) and light zebra rows (#f8fafc and #ffffff, border:1px solid #e2e8f0, padding:10px).
   - Include an eye-catching highlight/pro-tip or quote callout box (e.g., <div style="background:#fefce8; border-left:4px solid #eab308; padding:14px 16px; border-radius:8px; margin:20px 0;">...</div>).
   - End with a short FAQ section (3-4 relevant questions & answers in Hindi) using <h3> questions followed by concise <p> answers.
4. Image Prompt:
   - Provide a detailed English image_prompt for generating a modern, vibrant, high-resolution, photorealistic editorial featured image (no text/watermarks inside the image).
5. Output Format:
   - Strictly return ONLY a valid JSON object matching the schema below, without markdown fences.
{internal_linking_instructions}
"""

    schema = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Catchy Hindi blog title (55-65 chars)"},
            "slug": {"type": "string", "description": "Short English SEO-friendly URL slug with hyphens"},
            "meta_title": {"type": "string", "description": "SEO meta title in Hindi"},
            "meta_description": {"type": "string", "description": "SEO meta description in Hindi (under 155 chars)"},
            "focus_keyword": {"type": "string", "description": "Main focus keyword"},
            "content_html": {
                "type": "string",
                "description": "Full 1000-1300 word Hindi article in rich HTML using inline CSS, <h2>, <h3>, <p>, <ul>, <li>, <table> tags (no <h1> tag), following all design and internal linking requirements above.",
            },
            "image_prompt": {
                "type": "string",
                "description": "Detailed English prompt for a photorealistic featured image matching this topic, no text inside the image"
            },
        },
        "required": ["title", "slug", "meta_title", "meta_description", "focus_keyword", "content_html", "image_prompt"],
    }

    last_error = None
    for model_name in ("gemini-3.5-flash-lite", "gemini-2.0-flash"):
        for attempt in range(1, 4):
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=schema,
                        temperature=0.7,
                    ),
                )
                return json.loads(response.text)
            except Exception as e:
                last_error = e
                err_msg = str(e).upper()
                if any(k in err_msg for k in ("503", "UNAVAILABLE", "500", "502", "504", "TIMEOUT", "CONNECTION", "RESOURCE_EXHAUSTED")) and attempt < 3:
                    print(f"Warning: Gemini API transient error on {model_name} (attempt {attempt}/3): {e}. Retrying in 10s...")
                    time.sleep(10)
                else:
                    print(f"Warning: Model {model_name} failed: {e}. Trying next model...")
                    break
    raise last_error


def _clean_and_resize_image(img_bytes, width=1200, height=675, crop_watermark=False):
    """Image ko clean (optional watermark crop) karke 1200x675 JPEG bytes mein convert karta hai."""
    img = Image.open(io.BytesIO(img_bytes))
    if img.mode != "RGB":
        img = img.convert("RGB")

    if crop_watermark:
        w, h = img.size
        img = img.crop((0, 0, int(w * 0.92), int(h * 0.90)))

    w, h = img.size
    target_ratio = width / height
    current_ratio = w / h
    if current_ratio > target_ratio:
        new_w = int(h * target_ratio)
        left = (w - new_w) // 2
        img = img.crop((left, 0, left + new_w, h))
    elif current_ratio < target_ratio:
        new_h = int(w / target_ratio)
        top = (h - new_h) // 2
        img = img.crop((0, top, w, top + new_h))

    resample = getattr(Image, "Resampling", Image).LANCZOS
    img = img.resize((width, height), resample)

    output = io.BytesIO()
    img.save(output, format="JPEG", quality=90)
    return output.getvalue()


def generate_and_upload_image(image_prompt, slug):
    """Pollinations se image generate karke (ya fallback banner banakar) WordPress Media Library mein upload karta hai."""
    img_bytes = None
    used_pollinations = False
    encoded_prompt = urllib.parse.quote(image_prompt)
    img_url = f"https://image.pollinations.ai/prompt/{encoded_prompt}?width=1280&height=760&nologo=true"
    max_retries = 3
    for attempt in range(max_retries):
        try:
            img_response = requests.get(img_url, timeout=60)
            if img_response.status_code in (429, 503) or 500 <= img_response.status_code < 600:
                raise requests.exceptions.HTTPError(f"HTTP {img_response.status_code}", response=img_response)
            img_response.raise_for_status()
            if img_response.content:
                img_bytes = img_response.content
                used_pollinations = True
                break
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError, requests.exceptions.HTTPError) as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            is_transient = isinstance(e, (requests.exceptions.Timeout, requests.exceptions.ConnectionError)) or (
                status is not None and (status in (429, 503) or 500 <= status < 600)
            )
            if is_transient and attempt < max_retries - 1:
                wait_sec = 2 * (2 ** attempt)
                print(f"Pollinations transient error ({e}), retrying in {wait_sec}s...")
                time.sleep(wait_sec)
                continue
            print(f"Pollinations failed: {e}")
            break
        except Exception as e:
            print(f"Pollinations unexpected error: {e}")
            break

    final_img_bytes = None
    if img_bytes:
        try:
            final_img_bytes = _clean_and_resize_image(img_bytes, width=1200, height=675, crop_watermark=used_pollinations)
        except Exception as e:
            print(f"Image processing failed, using fallback banner: {e}")
            final_img_bytes = None

    if not final_img_bytes:
        width, height = 1200, 675
        fallback_img = Image.new("RGB", (width, height))
        draw = ImageDraw.Draw(fallback_img)
        for y in range(height):
            r = int(15 + (25 - 15) * (y / height))
            g = int(23 + (45 - 23) * (y / height))
            b = int(42 + (85 - 42) * (y / height))
            draw.line([(0, y), (width, y)], fill=(r, g, b))
        draw.rectangle([(60, 60), (width - 60, height - 60)], outline=(71, 85, 105), width=2)
        title_text = (slug or "auto-blog").replace("-", " ").strip().title()
        lines = textwrap.wrap(title_text, width=28)[:3]
        try:
            font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 52)
        except Exception:
            font = ImageFont.load_default()
        y_text = height // 2 - (len(lines) * 68) // 2
        for line in lines:
            bbox = draw.textbbox((0, 0), line, font=font)
            tw = bbox[2] - bbox[0]
            draw.text(((width - tw) // 2, y_text), line, fill=(241, 245, 249), font=font)
            y_text += 68
        buf = io.BytesIO()
        fallback_img.save(buf, format="JPEG", quality=90)
        final_img_bytes = buf.getvalue()

    media_endpoint = f"{WP_URL}/wp-json/wp/v2/media"
    headers = {"Content-Disposition": f'attachment; filename="{slug}.jpg"', "Content-Type": "image/jpeg"}
    upload_res = requests.post(media_endpoint, headers=headers, data=final_img_bytes, auth=auth, timeout=60)
    upload_res.raise_for_status()
    return upload_res.json()["id"]


def detect_category(title, content):
    """Title aur content ke keywords ke hisaab se WordPress category slug return karta hai."""
    text = f"{title or ''} {content or ''}".lower()
    sports_kw = ["cricket", "football", "ipl", "match", "player", "sports", "hockey", "tennis"]
    ent_kw = ["movie", "film", "actor", "actress", "bollywood", "ott", "web series", "trailer", "song", "entertainment"]
    tech_kw = ["iphone", "android", "smartphone", "app", "ai", "tech", "launch", "laptop", "5g", "google", "apple", "samsung"]
    business_kw = ["business", "finance", "stock", "market", "share", "sensex", "nifty", "bank", "rbi", "economy", "ipo", "tax", "gst", "rupee", "startup", "investment"]
    law_gov_kw = ["government", "law", "supreme court", "high court", "parliament", "bill", "act", "policy", "cabinet", "minister", "election", "pm modi", "yojana", "scheme", "police", "legal"]

    if any(re.search(rf"\b{re.escape(kw)}\b", text) for kw in sports_kw):
        return "sports"
    if any(re.search(rf"\b{re.escape(kw)}\b", text) for kw in ent_kw):
        return "entertainment"
    if any(re.search(rf"\b{re.escape(kw)}\b", text) for kw in tech_kw):
        return "tech"
    if any(re.search(rf"\b{re.escape(kw)}\b", text) for kw in business_kw):
        return "business"
    if any(re.search(rf"\b{re.escape(kw)}\b", text) for kw in law_gov_kw):
        return "law-government"
    return "news"


def get_category_id(slug, wp_url, auth):
    """WordPress REST API se category slug ki ID fetch karta hai."""
    try:
        url = f"{wp_url.rstrip('/')}/wp-json/wp/v2/categories?slug={slug}"
        res = requests.get(url, auth=auth, timeout=15)
        res.raise_for_status()
        categories = res.json()
        if categories:
            return categories[0]["id"]
    except Exception as e:
        print(f"Category fetch error for '{slug}': {e}")
    return None


def create_wordpress_post(data, featured_media_id):
    post_endpoint = f"{WP_URL}/wp-json/wp/v2/posts"
    payload = {
        "title": data["title"],
        "slug": data["slug"],
        "content": data["content_html"],
        "status": "publish",
        "featured_media": featured_media_id,
        "meta": {
            "rank_math_title": data["meta_title"],
            "rank_math_description": data["meta_description"],
            "rank_math_focus_keyword": data["focus_keyword"],
        },
    }
    cat_slug = detect_category(data.get("title", ""), data.get("content_html", ""))
    cat_id = get_category_id(cat_slug, WP_URL, auth)
    if cat_id is not None:
        payload["categories"] = [cat_id]

    res = requests.post(post_endpoint, json=payload, auth=auth, timeout=30)
    print("WP Status:", res.status_code)
    res.raise_for_status()
    print("Post Published Successfully! URL:", res.json()["link"])


def main():
    print("1. Fetching trending topic...")
    topic, category = get_trending_topic(min_volume=5000, max_hours=4)
    print(f"Trending Topic Found: {topic} | Category: {category}")

    print("2. Fetching existing posts for internal linking...")
    related_posts = get_existing_posts(limit=15)
    print(f"Found {len(related_posts)} existing posts for internal linking.")

    print("3. Generating Hindi article & SEO with Gemini...")
    article_data = generate_article_and_seo(topic, related_posts=related_posts)
    print("Article Generated:", article_data["title"])

    print("4. Generating & uploading featured image...")
    media_id = generate_and_upload_image(article_data["image_prompt"], article_data["slug"])
    print("Media Uploaded ID:", media_id)

    print("5. Publishing post to WordPress...")
    create_wordpress_post(article_data, media_id)


if __name__ == "__main__":
    main()


# Load secrets from GitHub Actions
WP_URL = os.environ["WP_URL"].rstrip("/")
WP_USER = os.environ["WP_USER"]
WP_APP_PASSWORD = os.environ["WP_APP_PASSWORD"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]

auth = HTTPBasicAuth(WP_USER, WP_APP_PASSWORD)
client = genai.Client(api_key=GEMINI_API_KEY)

def get_existing_titles():
    """WordPress se pichle 100 Draft + Published posts ke titles lata hai."""
    url = f"{WP_URL}/wp-json/wp/v2/posts?per_page=100&status=publish,draft&_fields=title"
    for attempt in range(1, 4):
        try:
            res = requests.get(url, auth=auth, timeout=30)
            if res.status_code == 200:
                return [p["title"]["rendered"].lower() for p in res.json()]
            return []
        except requests.exceptions.RequestException as e:
            print(f"Warning: WordPress connection error in get_existing_titles (attempt {attempt}/3): {e}")
            if attempt < 3:
                time.sleep(5)
    print("Warning: Failed to fetch existing titles after 3 attempts. Returning empty list.")
    return []

def get_existing_posts(limit=15):
    """WordPress se pichle published posts ke title aur link lata hai."""
    url = f"{WP_URL}/wp-json/wp/v2/posts?_fields=title,link&status=publish&per_page={limit}"
    for attempt in range(1, 4):
        try:
            res = requests.get(url, auth=auth, timeout=30)
            if res.status_code == 200:
                posts = []
                for p in res.json():
                    title = p.get("title", {}).get("rendered", "").strip()
                    link = p.get("link", "").strip()
                    if title and link:
                        posts.append({"title": title, "link": link})
                return posts
            return []
        except requests.exceptions.RequestException as e:
            print(f"Warning: WordPress connection error in get_existing_posts (attempt {attempt}/3): {e}")
            if attempt < 3:
                time.sleep(5)
    print("Warning: Failed to fetch existing posts after 3 attempts. Returning empty list.")
    return []

def get_trending_topic():
    """Google Trends India RSS se pehla naya (non-duplicate) topic uthata hai."""
    rss_url = "https://trends.google.com/trending/rss?geo=IN"
    feed = feedparser.parse(rss_url)
    if not feed.entries:
        raise Exception("Koi trending topic nahi mila!")

    existing_titles = get_existing_titles()
    for entry in feed.entries:
        topic = entry.title.strip()
        if not any(topic.lower() in title for title in existing_titles):
            return topic

    raise Exception("Saare current trending topics pehle hi post ho chuke hain!")

def generate_article_and_seo(topic, related_posts=None):
    """Gemini 2.5 Flash se Hindi news article + SEO + Image Prompt JSON mein banwata hai."""
    if related_posts:
        posts_list = "\n".join(f'- Title: "{p["title"]}" | URL: {p["link"]}' for p in related_posts)
        internal_linking_instructions = f"""
6. Internal Linking (Important for SEO):
   - Below is a list of recently published posts on our blog:
{posts_list}
   - Naturally weave 1 to 2 relevant internal links into the article body where contextually appropriate using clean HTML anchor tags (e.g., <a href="URL" style="color:#e11d48; font-weight:600; text-decoration:underline;">anchor text</a>).
   - ONLY use URLs from the list above; do NOT invent or guess any URLs.
   - Where helpful, also add a colourful "यह भी पढ़ें (Read More)" box near the end of the article (e.g., <div style="background:#fdf2f8; border:1px solid #fbcfe8; border-left:4px solid #e11d48; padding:16px; border-radius:8px; margin:24px 0;">...) with 2-3 relevant links.
   - If none of the listed posts are relevant to the current topic, skip internal links rather than forcing unrelated links."""
    else:
        internal_linking_instructions = ""

    prompt = f"""
    You are an expert Hindi digital news journalist and SEO specialist. Write a detailed, engaging, and well-researched Hindi blog article on the trending topic: "{topic}".

    Follow these strict requirements:
    1. Language & Length:
       - Target word count: 1000-1300 words in Hindi (comprehensive, informative, engaging storytelling with clear paragraphs, bullet points, and reader-friendly flow).
       - Use natural, conversational Hindi (Devanagari script) mixed with common English/Hinglish terms where Indians naturally use them (e.g., Smartphone, AI, Match, Launch, Budget).
    2. SEO & Readability:
       - Catchy, click-worthy Hindi Title (55-65 characters).
       - Include a crisp meta_title, meta_description (under 155 characters), a short English URL slug, and a focus_keyword.
    3. Visual Layout & Rich HTML Formatting (Use clean inline CSS):
       - Start with a brief, engaging introduction followed by a colourful "मुख्य बिंदु (Key Highlights)" summary card: <div style="background:#f0f9ff; border-left:4px solid #0284c7; padding:16px; border-radius:8px; margin:20px 0;">...</div> with bullet points.
       - Use well-structured, styled <h2> headings (e.g., <h2 style="color:#0f172a; border-bottom:2px solid #e11d48; padding-bottom:6px; margin-top:28px;">...</h2>) for major sections.
       - Include at least one comparison/fact/specification HTML table styled cleanly:
         <table style="border-collapse:collapse; width:100%; margin:20px 0;"> with a #0f172a header row (white text, padding:10px) and light zebra rows (#f8fafc and #ffffff, border:1px solid #e2e8f0, padding:10px).
       - Include an eye-catching highlight/pro-tip or quote callout box (e.g., <div style="background:#fefce8; border-left:4px solid #eab308; padding:14px 16px; border-radius:8px; margin:20px 0;">...</div>).
       - End with a short FAQ section (3-4 relevant questions & answers in Hindi) using <h3> questions followed by concise <p> answers.
    4. Image Prompt:
       - Provide a detailed English image_prompt for generating a modern, vibrant, high-resolution, photorealistic editorial featured image (no text/watermarks inside the image).
    5. Output Format:
       - Strictly return ONLY a valid JSON object matching the schema below, without markdown fences.
{internal_linking_instructions}
    """

    schema = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Catchy Hindi blog title (55-65 chars)"},
            "slug": {"type": "string", "description": "Short English SEO-friendly URL slug with hyphens"},
            "meta_title": {"type": "string", "description": "SEO meta title in Hindi"},
            "meta_description": {"type": "string", "description": "SEO meta description in Hindi (under 155 chars)"},
            "focus_keyword": {"type": "string", "description": "Main focus keyword"},
            "content_html": {
                "type": "string",
                "description": "Full 1000-1300 word Hindi article in rich HTML using inline CSS, <h2>, <h3>, <p>, <ul>, <li>, <table> tags (no <h1> tag), following all design and internal linking requirements above.",
            },
            "image_prompt": {
                "type": "string",
                "description": "Detailed English prompt for a photorealistic featured image matching this topic, no text inside the image"
            },
        },
        "required": ["title", "slug", "meta_title", "meta_description", "focus_keyword", "content_html", "image_prompt"],
    }
    for model_name in ("gemini-3.5-flash-lite", "gemini-2.0-flash"):
    # for model_name in ("gemini-2.5-flash", "gemini-2.0-flash"):
        for attempt in range(1, 4):
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=schema,
                        temperature=0.7,
                    ),
                )
                return json.loads(response.text)
            except Exception as e:
                err_msg = str(e).upper()
                if any(k in err_msg for k in ("503", "UNAVAILABLE", "500", "502", "504", "TIMEOUT", "CONNECTION", "RESOURCE_EXHAUSTED")) and attempt < 3:
                    print(f"Warning: Gemini API transient error (attempt {attempt}/3): {e}. Retrying in 10s...")
                    time.sleep(10)
                else:
                    raise

def _clean_and_resize_image(img_bytes, width=1200, height=675, crop_watermark=False):
    """Image ko clean (optional watermark crop) karke 1200x675 JPEG bytes mein convert karta hai."""
    img = Image.open(io.BytesIO(img_bytes))
    if img.mode != "RGB":
        img = img.convert("RGB")

    if crop_watermark:
        w, h = img.size
        img = img.crop((0, 0, int(w * 0.92), int(h * 0.90)))

    w, h = img.size
    target_ratio = width / height
    current_ratio = w / h
    if current_ratio > target_ratio:
        new_w = int(h * target_ratio)
        left = (w - new_w) // 2
        img = img.crop((left, 0, left + new_w, h))
    elif current_ratio < target_ratio:
        new_h = int(w / target_ratio)
        top = (h - new_h) // 2
        img = img.crop((0, top, w, top + new_h))

    resample = getattr(Image, "Resampling", Image).LANCZOS
    img = img.resize((width, height), resample)

    output = io.BytesIO()
    img.save(output, format="JPEG", quality=90)
    return output.getvalue()

def generate_and_upload_image(image_prompt, slug):
    """Gemini image generation try karta hai, fail hone par Pollinations fallback use karke WordPress Media Library mein upload karta hai."""
    img_bytes = None
    used_pollinations = False
    encoded_prompt = urllib.parse.quote(image_prompt)
    img_url = f"https://image.pollinations.ai/prompt/{encoded_prompt}?width=1280&height=760&nologo=true"
    import time, io, textwrap
    from PIL import ImageDraw, ImageFont
    max_retries = 3
    for attempt in range(max_retries):
        try:
            img_response = requests.get(img_url, timeout=60)
            if img_response.status_code in (429, 503) or 500 <= img_response.status_code < 600:
                raise requests.exceptions.HTTPError(f"HTTP {img_response.status_code}", response=img_response)
            img_response.raise_for_status()
            if img_response.content:
                img_bytes = img_response.content
                used_pollinations = True
                break
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError, requests.exceptions.HTTPError) as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            is_transient = isinstance(e, (requests.exceptions.Timeout, requests.exceptions.ConnectionError)) or (
                status is not None and (status in (429, 503) or 500 <= status < 600)
            )
            if is_transient and attempt < max_retries - 1:
                wait_sec = 2 * (2 ** attempt)
                print(f"Pollinations transient error ({e}), retrying in {wait_sec}s...")
                time.sleep(wait_sec)
                continue
            print(f"Pollinations failed: {e}")
            break
        except Exception as e:
            print(f"Pollinations unexpected error: {e}")
            break
    final_img_bytes = None
    if img_bytes:
        try:
            final_img_bytes = _clean_and_resize_image(img_bytes, width=1200, height=675, crop_watermark=used_pollinations)
        except Exception as e:
            print(f"Image processing failed, using fallback banner: {e}")
            final_img_bytes = None
    if not final_img_bytes:
        width, height = 1200, 675
        fallback_img = Image.new("RGB", (width, height))
        draw = ImageDraw.Draw(fallback_img)
        for y in range(height):
            r = int(15 + (25 - 15) * (y / height))
            g = int(23 + (45 - 23) * (y / height))
            b = int(42 + (85 - 42) * (y / height))
            draw.line([(0, y), (width, y)], fill=(r, g, b))
        draw.rectangle([(60, 60), (width - 60, height - 60)], outline=(71, 85, 105), width=2)
        title_text = (slug or "auto-blog").replace("-", " ").strip().title()
        lines = textwrap.wrap(title_text, width=28)[:3]
        try:
            font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 52)
        except Exception:
            font = ImageFont.load_default()
        y_text = height // 2 - (len(lines) * 68) // 2
        for line in lines:
            bbox = draw.textbbox((0, 0), line, font=font)
            tw = bbox[2] - bbox[0]
            draw.text(((width - tw) // 2, y_text), line, fill=(241, 245, 249), font=font)
            y_text += 68
        buf = io.BytesIO()
        fallback_img.save(buf, format="JPEG", quality=90)
        final_img_bytes = buf.getvalue()
    # img_response = requests.get(img_url, timeout=60)
    # img_response.raise_for_status()
    # img_bytes = img_response.content
    # final_img_bytes = _clean_and_resize_image(img_bytes, width=1200, height=675, crop_watermark=True)
    media_endpoint = f"{WP_URL}/wp-json/wp/v2/media"
    headers = {"Content-Disposition": f'attachment; filename="{slug}.jpg"', "Content-Type": "image/jpeg"}
    upload_res = requests.post(media_endpoint, headers=headers, data=final_img_bytes, auth=auth, timeout=60)
    upload_res.raise_for_status()
    return upload_res.json()["id"]

    try:
        response = client.models.generate_content(
                    model="gemini-3.5-flash-lite", #         model="gemini-2.5-flash-image",
            contents=image_prompt,
            config=types.GenerateContentConfig(
                response_modalities=["IMAGE"],
            ),
        )
        if response.candidates:
            for part in response.candidates[0].content.parts:
                if getattr(part, "inline_data", None) and part.inline_data.data:
                    img_bytes = part.inline_data.data
                    break
    except Exception as e:
        print(f"Warning: Gemini image generation failed: {e}")

    if not img_bytes:
        used_pollinations = True
        encoded_prompt = urllib.parse.quote(image_prompt)
        img_url = f"https://image.pollinations.ai/prompt/{encoded_prompt}?width=1280&height=760&nologo=true"
        img_response = requests.get(img_url, timeout=60)
        img_response.raise_for_status()
        img_bytes = img_response.content

    final_img_bytes = _clean_and_resize_image(
        img_bytes, width=1200, height=675, crop_watermark=used_pollinations
    )

    media_endpoint = f"{WP_URL}/wp-json/wp/v2/media"
    headers = {
        "Content-Disposition": f'attachment; filename="{slug}.jpg"',
        "Content-Type": "image/jpeg",
    }
    upload_res = requests.post(
        media_endpoint, headers=headers, data=final_img_bytes, auth=auth, timeout=60
    )
    upload_res.raise_for_status()
    return upload_res.json()["id"]

def detect_category(title, content):
    """Title aur content ke keywords ke hisaab se WordPress category slug return karta hai."""
    text = f"{title or ''} {content or ''}".lower()
    sports_kw = ["cricket", "football", "ipl", "match", "player", "sports", "hockey", "tennis"]
    ent_kw = ["movie", "film", "actor", "actress", "bollywood", "ott", "web series", "trailer", "song", "entertainment"]
    tech_kw = ["iphone", "android", "smartphone", "app", "ai", "tech", "launch", "laptop", "5g", "google", "apple", "samsung"]

    if any(re.search(rf"\b{re.escape(kw)}\b", text) for kw in sports_kw):
        return "sports"
    if any(re.search(rf"\b{re.escape(kw)}\b", text) for kw in ent_kw):
        return "entertainment"
    if any(re.search(rf"\b{re.escape(kw)}\b", text) for kw in tech_kw):
        return "tech"
    return "news"


def get_category_id(slug, wp_url, auth):
    """WordPress REST API se category slug ki ID fetch karta hai."""
    try:
        url = f"{wp_url.rstrip('/')}/wp-json/wp/v2/categories?slug={slug}"
        res = requests.get(url, auth=auth, timeout=15)
        res.raise_for_status()
        categories = res.json()
        if categories:
            return categories[0]["id"]
    except Exception as e:
        print(f"Category fetch error for '{slug}': {e}")
    return None


def create_wordpress_post(data, featured_media_id):
    """WordPress REST API se post + Rank Math SEO meta save karta hai."""
    post_endpoint = f"{WP_URL}/wp-json/wp/v2/posts"
    category_slug = detect_category(data["title"], data["content_html"])
    cat_id = get_category_id(category_slug, WP_URL, auth)

    payload = {
        "title": data["title"],
        "slug": data["slug"],
        "content": data["content_html"],
        "status": "draft",
        "featured_media": featured_media_id,
        "meta": {
            "rank_math_title": data["meta_title"],
            "rank_math_description": data["meta_description"],
            "rank_math_focus_keyword": data["focus_keyword"],
        },
    }
    if cat_id is not None:
        payload["categories"] = [cat_id]

    res = requests.post(post_endpoint, json=payload, auth=auth, timeout=30)
    print("WP Status:", res.status_code)
    print("WP Response:", res.text)
    res.raise_for_status()
    post_info = res.json()
    print(f"Draft post created! ID: {post_info['id']} | Title: {data['title']}")


def main():
    topic = get_trending_topic()
    print(f"Trending Topic Found: {topic}")

    related_posts = get_existing_posts()
    print(f"Related Posts Fetched: {len(related_posts)}")

    article_data = generate_article_and_seo(topic, related_posts)
    print(f"Article Generated: {article_data['title']}")

    media_id = generate_and_upload_image(article_data["image_prompt"], article_data["slug"])
    print(f"Featured Image Uploaded! Media ID: {media_id}")

    create_wordpress_post(article_data, media_id)


if __name__ == "__main__":
    main()
