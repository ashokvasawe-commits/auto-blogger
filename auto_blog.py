import os
import re
import json
import time
import urllib.parse
import requests
import feedparser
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
    """Gemini se SEO-friendly, colourful long article, Rank Math meta, aur image prompt banwata hai."""
    related_section = ""
    if related_posts:
        posts_list = "\n".join(
            f"- {p['title']} | URL: {p['link']}" for p in related_posts[:8]
        )
        related_section = f"""
Internal Linking Requirements:
Below are recent published posts from our website:
{posts_list}
- Naturally interlink 2-3 of the most relevant posts inside the article body using this exact anchor style:
  <a href="URL" style="color:#e11d48;font-weight:600;text-decoration:underline;">anchor text</a>
- Where helpful, also add a colourful "यह भी पढ़ें (Read More)" box near the end of the article (e.g., <div style="background:#fdf2f8; border:1px solid #fbcfe8; border-left:4px solid #e11d48; padding:16px; border-radius:8px; margin:24px 0;">...) with 2-3 relevant links.
"""
    prompt = f"""
You are an expert Indian tech & trending news blogger writing for '{'trending.' + 'technomasterji.com'}'.
Write a detailed, well-researched, highly engaging, natural-sounding SEO blog post in Hindi (Devanagari script) on the trending topic: "{topic}".
Note: Keep the URL slug and image_prompt in English for SEO and image generation compatibility.

Article Length & Quality Requirements:
- Target word count: 1000-1300 words in Hindi (comprehensive, informative, engaging storytelling with clear paragraphs, bullet points, and reader-friendly flow).

HTML & Inline CSS Design Requirements for "content_html":
1. Top Quick Highlights / मुख्य बातें Callout Box:
   Start the article (right after a short engaging intro or at the very top) with a callout box using inline CSS:
   <div style="background:#fff1f2; border-left:4px solid #e11d48; padding:16px; border-radius:8px; margin:20px 0;">...</div>
2. Styled Headings:
   Use well-structured, styled <h2> headings (e.g., <h2 style="color:#0f172a; border-bottom:2px solid #e11d48; padding-bottom:6px; margin-top:28px;">...</h2>) for major sections.
3. Clean Summary Table:
   Include a structured summary table of key facts/details using:
   <table style="border-collapse:collapse; width:100%; margin:20px 0;"> with a #0f172a header row (white text, padding:10px) and light zebra rows (#f8fafc and #ffffff, border:1px solid #e2e8f0, padding:10px).
4. Key Takeaway / Pro Tip Highlight Boxes:
   Include 1-2 highlight boxes in the middle of the article using:
   <div style="background:#f0f9ff; border-left:4px solid #0284c7; padding:14px; border-radius:8px; margin:20px 0;">...</div>
5. FAQ Section at the End:
   Include a clear FAQ section at the end with an <h2> heading and individual questions in <h3> tags followed by concise <p> answers.
{related_section}
Return ONLY a valid JSON object with these exact keys:
{{
    "title": "Catchy SEO Title in Hindi (55-65 characters)",
    "slug": "short-seo-friendly-english-url-slug",
    "content_html": "Complete 1000-1300 word blog post in Hindi using clean colourful HTML with inline CSS, <h2>, <h3>, <p>, <ul>, <li>, <table> tags (no <h1> tag), following all design and internal linking requirements above.",
    "focus_keyword": "primary 2-3 word focus keyword in Hindi or Hinglish",
    "meta_title": "SEO meta title in Hindi including focus keyword (max 60 chars)",
    "meta_description": "Compelling meta description in Hindi including focus keyword (140-155 chars)",
    "image_prompt": "A clean, modern, high-resolution editorial illustration prompt in English for this topic, no text inside the image"
}}
"""
    for attempt in range(1, 4):
        try:
            response = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json"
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

def generate_and_upload_image(image_prompt, slug):
    """Free AI image generate karke WordPress Media Library mein upload karta hai."""
    encoded_prompt = urllib.parse.quote(image_prompt)
    img_url = f"https://image.pollinations.ai/prompt/{encoded_prompt}?width=1200&height=675&nologo=true"
    img_response = requests.get(img_url, timeout=60)
    img_response.raise_for_status()

    media_endpoint = f"{WP_URL}/wp-json/wp/v2/media"
    headers = {
        "Content-Disposition": f'attachment; filename="{slug}.jpg"',
        "Content-Type": "image/jpeg",
    }
    upload_res = requests.post(
        media_endpoint, headers=headers, data=img_response.content, auth=auth, timeout=60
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
