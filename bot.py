
import os
import re
import json
import hashlib
import html
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser

# ==========================================
# FX VOLUME TRADE NEWS
# Version 1.0
# ==========================================

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

STATE_FILE = "seen_news.json"

MAX_ITEMS = 12
LOOKBACK_HOURS = 30

HEADERS = {
    "User-Agent": "FXVolumeTradeNews/1.0"
}

# ==========================================
# NEWS SOURCES
# ==========================================

FEEDS = [
    ("الذهب OR XAUUSD OR أسعار الذهب", "ar", "LB", "LB:ar"),
    ("الفوركس OR العملات OR الدولار OR EURUSD", "ar", "LB", "LB:ar"),
    ("ناسداك OR داو جونز OR مؤشرات الأسهم", "ar", "LB", "LB:ar"),
    ("Gold OR XAUUSD OR bullion", "en-US", "US", "US:en"),
    ("Forex OR currency market OR US dollar", "en-US", "US", "US:en"),
    ("Nasdaq OR S&P 500 OR Dow Jones", "en-US", "US", "US:en"),
    ("Federal Reserve OR CPI OR inflation OR NFP OR interest rates",
     "en-US", "US", "US:en"),
]

# ==========================================
# HTML CLEANER
# ==========================================

class TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def clean_text(value):
    parser = TextExtractor()
    parser.feed(html.unescape(value or ""))
    return re.sub(r"\s+", " ", " ".join(parser.parts)).strip()


# ==========================================
# DATE HANDLING
# ==========================================

def parse_date(value):
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


# ==========================================
# FETCH NEWS
# ==========================================

def fetch_feed(query, language, country, edition):

    params = {
        "q": f"({query}) when:1d",
        "hl": language,
        "gl": country,
        "ceid": edition
    }

    url = (
        "https://news.google.com/rss/search?"
        + urllib.parse.urlencode(params)
    )

    request = urllib.request.Request(
        url,
        headers=HEADERS
    )

    with urllib.request.urlopen(request, timeout=25) as response:
        data = response.read()

    root = ET.fromstring(data)

    results = []

    cutoff = datetime.now(timezone.utc) - timedelta(
        hours=LOOKBACK_HOURS
    )

    for item in root.findall(".//item"):

        title = clean_text(
            item.findtext("title", "")
        )

        link = item.findtext("link", "").strip()

        description = clean_text(
            item.findtext("description", "")
        )

        pub_date = item.findtext("pubDate", "")

        published_dt = parse_date(pub_date)

        if not title or not link:
            continue

        if published_dt and published_dt < cutoff:
            continue

        source_node = item.find("source")

        source = (
            clean_text(source_node.text)
            if source_node is not None and source_node.text
            else "مصدر إخباري"
        )

        unique_id = hashlib.sha256(
            (title.lower() + "|" + link).encode("utf-8")
        ).hexdigest()

        results.append({
            "id": unique_id,
            "title": title,
            "link": link,
            "description": description[:700],
            "source": source,
            "published_dt": published_dt or datetime.now(timezone.utc)
        })

    return results


def fetch_all_news():

    all_news = {}

    for query, lang, country, edition in FEEDS:

        try:
            articles = fetch_feed(
                query, lang, country, edition
            )

            for article in articles:
                all_news[article["id"]] = article

            print(f"Fetched: {query}")

        except Exception as error:
            print(f"Feed error: {error}")

    return sorted(
        all_news.values(),
        key=lambda x: x["published_dt"],
        reverse=True
    )


# ==========================================
# OPTIONAL AI ARABIC SUMMARIES
# ==========================================

def ai_summaries(items):

    if not OPENAI_API_KEY:
        return {}

    news_data = []

    for index, item in enumerate(items, 1):
        news_data.append({
            "id": index,
            "title": item["title"],
            "source": item["source"],
            "description": item["description"]
        })

    payload = {
        "model": OPENAI_MODEL,
        "temperature": 0.2,
        "response_format": {
            "type": "json_object"
        },
        "messages": [
            {
                "role": "system",
                "content": (
                    "أنت محرر أخبار مالية متخصص بالفوركس والذهب "
                    "والمؤشرات العالمية. لخّص الأخبار باللغة العربية "
                    "بشكل دقيق ومختصر. لا تخترع معلومات أو أسعاراً "
                    "أو توقعات. اعتمد فقط على النص المقدم. "
                    "أعد JSON يحتوي على summaries، بحيث يكون "
                    "كل مفتاح رقم الخبر وكل قيمة ملخصاً عربياً."
                )
            },
            {
                "role": "user",
                "content": json.dumps(
                    news_data,
                    ensure_ascii=False
                )
            }
        ]
    }

    try:
        request = urllib.request.Request(
            "https://api.openai.com/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {OPENAI_API_KEY}",
                "Content-Type": "application/json"
            },
            method="POST"
        )

        with urllib.request.urlopen(
            request, timeout=60
        ) as response:
            result = json.loads(response.read())

        content = result["choices"][0]["message"]["content"]

        return json.loads(content).get("summaries", {})

    except Exception as error:
        print(f"AI error: {error}")
        return {}


# ==========================================
# NEWS MEMORY / ANTI DUPLICATION
# ==========================================

def load_seen():

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)

        return set(data.get("seen", []))

    except Exception:
        return set()


def save_seen(seen):

    data = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "seen": list(seen)[-800:]
    }

    with open(STATE_FILE, "w", encoding="utf-8") as file:
        json.dump(
            data,
            file,
            ensure_ascii=False,
            indent=2
        )


# ==========================================
# TELEGRAM ENGINE
# ==========================================

def send_telegram(message):

    url = (
        f"https://api.telegram.org/bot"
        f"{BOT_TOKEN}/sendMessage"
    )

    payload = {
        "chat_id": CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True
    }

    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json"
        },
        method="POST"
    )

    with urllib.request.urlopen(
        request, timeout=30
    ) as response:

        result = json.loads(response.read())

    if not result.get("ok"):
        raise RuntimeError(
            f"Telegram error: {result}"
        )

    return True


# ==========================================
# BUILD ARABIC DIGEST
# ==========================================

def build_digest(items, summaries):

    header = (
        "🚀 <b>FX VOLUME TRADE</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "📰 <b>النشرة الإخبارية المالية</b>\n"
        "🌍 Forex | Gold | Indices\n"
        f"🕒 {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')} UTC\n"
        "━━━━━━━━━━━━━━━━━━\n"
    )

    blocks = []

    for index, item in enumerate(items, 1):

        summary = summaries.get(str(index), "")

        if not isinstance(summary, str):
            summary = ""

        summary = summary.strip()

        if not summary:
            summary = item["description"]

        title = html.escape(item["title"][:300])
        source = html.escape(item["source"][:100])
        summary = html.escape(summary[:700])
        link = html.escape(item["link"], quote=True)

        published = item["published_dt"].strftime(
            "%Y-%m-%d %H:%M UTC"
        )

        block = (
            f"📌 <b>{index}. {title}</b>\n"
            f"{summary}\n"
            f"🗞 المصدر: {source}\n"
            f"🕒 {published}\n"
            f'<a href="{link}">🔗 قراءة الخبر كاملاً</a>'
        )

        blocks.append(block)

    messages = []
    current = header

    for block in blocks:

        if len(current) + len(block) + 2 > 3800:
            messages.append(current)
            current = header

        current += "\n\n" + block

    if current != header:
        messages.append(current)

    return messages


# ==========================================
# MAIN ENGINE
# ==========================================

def main():

    if not BOT_TOKEN:
        raise RuntimeError(
            "Missing TELEGRAM_BOT_TOKEN"
        )

    if not CHAT_ID:
        raise RuntimeError(
            "Missing TELEGRAM_CHAT_ID"
        )

    print("Starting FX VOLUME TRADE NEWS...")

    seen = load_seen()

    all_news = fetch_all_news()

    new_news = [
        article for article in all_news
        if article["id"] not in seen
    ]

    new_news = new_news[:MAX_ITEMS]

    if not new_news:
        print("No new news.")
        return

    print(f"New articles: {len(new_news)}")

    summaries = ai_summaries(new_news)

    messages = build_digest(
        new_news,
        summaries
    )

    # Send all digest messages first.
    for message in messages:
        send_telegram(message)

    # Save only after successful delivery.
    for article in new_news:
        seen.add(article["id"])

    save_seen(seen)

    print("Digest successfully delivered!")


if __name__ == "__main__":
    main()
