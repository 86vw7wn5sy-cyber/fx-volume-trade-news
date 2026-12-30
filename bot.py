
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
# FX VOLUME TRADE NEWS V2
# ==========================================

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

STATE_FILE = "seen_news.json"
LOOKBACK_HOURS = 30

HEADERS = {"User-Agent": "FXVolumeTradeNews/2.0"}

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

RELEVANCE_TERMS = [
    "gold", "bullion", "xau", "forex", "currency", "currencies",
    "exchange rate", "dollar", "usd", "euro", "eur", "yen", "jpy",
    "pound", "sterling", "nasdaq", "s&p", "dow jones", "index",
    "indices", "stocks", "equities", "shares", "wall street",
    "stock market", "bond", "bonds", "yield", "treasury",
    "federal reserve", "fed", "ecb", "boj", "boe", "central bank",
    "interest rate", "rate hike", "rate cut", "inflation", "cpi",
    "ppi", "nfp", "payroll", "employment", "unemployment",
    "gdp", "pmi", "retail sales", "oil", "crude",
    "الذهب", "ذهب", "الفوركس", "العملات", "الدولار", "اليورو",
    "الين", "الجنيه", "ناسداك", "داو جونز", "مؤشرات",
    "الأسهم", "اسهم", "وول ستريت", "الفيدرالي",
    "الاحتياطي الفيدرالي", "البنك المركزي", "الفائدة",
    "أسعار الفائدة", "التضخم", "الوظائف", "البطالة",
    "الناتج المحلي", "عوائد", "السندات", "النفط"
]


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


def parse_date(value):
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def title_tokens(title):
    words = re.findall(r"[a-z0-9\u0600-\u06ff]+", title.lower())
    ignored = {
        "the", "a", "an", "and", "or", "of", "to", "in",
        "for", "on", "with", "من", "في", "على", "إلى", "عن"
    }
    return {w for w in words if len(w) > 1 and w not in ignored}


def is_relevant(article):
    text = (
        article["title"] + " " + article["description"]
    ).lower()
    return any(term in text for term in RELEVANCE_TERMS)


def is_duplicate(article, accepted):
    tokens = title_tokens(article["title"])
    if not tokens:
        return False

    for old in accepted:
        old_tokens = title_tokens(old["title"])
        union = tokens | old_tokens

        if union:
            similarity = len(tokens & old_tokens) / len(union)
            if similarity >= 0.72:
                return True

    return False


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

    request = urllib.request.Request(url, headers=HEADERS)

    with urllib.request.urlopen(request, timeout=25) as response:
        data = response.read()

    root = ET.fromstring(data)
    results = []

    cutoff = datetime.now(timezone.utc) - timedelta(
        hours=LOOKBACK_HOURS
    )

    for item in root.findall(".//item"):
        title = clean_text(item.findtext("title", ""))
        link = item.findtext("link", "").strip()

        description = clean_text(
            item.findtext("description", "")
        )

        published_dt = parse_date(item.findtext("pubDate", ""))

        if not title or not link:
            continue

        if published_dt and published_dt < cutoff:
            continue

        source_node = item.find("source")

        source = (
            clean_text(source_node.text)
            if source_node is not None and source_node.text
            else "Unknown"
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
            articles = fetch_feed(query, lang, country, edition)

            for article in articles:
                all_news[article["id"]] = article

            print(f"Fetched: {query}")

        except Exception as error:
            print(f"Feed error: {error}")

    candidates = sorted(
        all_news.values(),
        key=lambda x: x["published_dt"],
        reverse=True
    )

    relevant = [
        article for article in candidates
        if is_relevant(article)
    ]

    filtered = []

    for article in relevant:
        if not is_duplicate(article, filtered):
            filtered.append(article)

    print(f"Relevant unique news: {len(filtered)}")

    return filtered


# ==========================================
# AI ANALYSIS
# ==========================================

def ai_summaries(items):
    if not OPENAI_API_KEY:
        print("AI disabled: OPENAI_API_KEY missing")
        return {}

    news_data = []

    for index, item in enumerate(items, 1):
        news_data.append({
            "id": str(index),
            "title": item["title"],
            "description": item["description"]
        })

    system_prompt = """
أنت محلل أخبار مالية محترف متخصص في الفوركس والذهب والمؤشرات.

حلل الأخبار اعتماداً فقط على العنوان والوصف.
لا تخترع أسعاراً أو بيانات أو توقعات.

أعد JSON فقط بالشكل التالي:
{
  "analyses": {
    "1": {
      "summary": "ملخص عربي",
      "markets": "الأسواق المتأثرة",
      "impact": "التأثير المحتمل",
      "bias": "إيجابي أو سلبي أو محايد أو غير واضح",
      "risk": "ما يجب مراقبته"
    }
  }
}

استخدم لغة عربية احترافية ومختصرة.
إذا لم تكف المعلومات فاكتب أن المعلومات غير كافية.
لا تقدم توصية شراء أو بيع.
"""

    payload = {
        "model": OPENAI_MODEL,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
        "messages": [
            {
                "role": "system",
                "content": system_prompt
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

        analyses = json.loads(content).get("analyses", {})

        print(
            f"AI analyses generated: "
            f"{len(analyses)}/{len(items)}"
        )

        return analyses

    except Exception as error:
        print(f"AI error: {error}")
        return {}


# ==========================================
# NEWS MEMORY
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
        "seen": list(seen)[-8000:]
    }

    with open(STATE_FILE, "w", encoding="utf-8") as file:
        json.dump(
            data,
            file,
            ensure_ascii=False,
            indent=2
        )


# ==========================================
# TELEGRAM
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
        headers={"Content-Type": "application/json"},
        method="POST"
    )

    with urllib.request.urlopen(
        request, timeout=30
    ) as response:
        result = json.loads(response.read())

    if not result.get("ok"):
        raise RuntimeError(f"Telegram error: {result}")

    return True


# ==========================================
# BUILD CHANNEL NEWS
# ==========================================

def build_digest(items, analyses):
    header = (
        "🚀 <b>FX VOLUME TRADE</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "📰 <b>النشرة الإخبارية المالية الذكية</b>\n"
        "🌍 Forex | Gold | Indices\n"
        f"🕒 {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')} UTC\n"
        f"📊 الأخبار الجديدة: {len(items)}\n"
        "━━━━━━━━━━━━━━━━━━\n"
    )

    blocks = []

    for index, item in enumerate(items, 1):
        analysis = analyses.get(str(index), {})

        if not isinstance(analysis, dict):
            analysis = {}

        summary = str(
            analysis.get("summary", "")
        ).strip()

        markets = str(
            analysis.get("markets", "")
        ).strip()

        impact = str(
            analysis.get("impact", "")
        ).strip()

        bias = str(
            analysis.get("bias", "")
        ).strip()

        risk = str(
            analysis.get("risk", "")
        ).strip()

        if not summary:
            summary = (
                item["description"]
                or "لا يتوفر وصف كافٍ لهذا الخبر."
            )

        if not markets:
            markets = "غير محدد"

        if not impact:
            impact = "لا تتوفر معلومات كافية لتحديد الأثر."

        if not bias:
            bias = "غير واضح"

        if not risk:
            risk = "يرجى متابعة البيانات والتطورات المرتبطة."

        block = (
            f"📌 <b>{index}. "
            f"{html.escape(item['title'][:250])}</b>\n"
            f"📝 <b>الملخص:</b> "
            f"{html.escape(summary[:500])}\n"
            f"🎯 <b>الأسواق:</b> "
            f"{html.escape(markets[:150])}\n"
            f"📈 <b>التأثير المحتمل:</b> "
            f"{html.escape(impact[:300])}\n"
            f"⚖️ <b>الاتجاه:</b> "
            f"{html.escape(bias[:80])}\n"
            f"🔎 <b>المراقبة:</b> "
            f"{html.escape(risk[:180])}"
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
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN")

    if not CHAT_ID:
        raise RuntimeError("Missing TELEGRAM_CHAT_ID")

    print("Starting FX VOLUME TRADE NEWS V2...")

    seen = load_seen()

    all_news = fetch_all_news()

    new_news = [
        article for article in all_news
        if article["id"] not in seen
    ]

    if not new_news:
        print("No new financial news.")
        return

    print(f"New financial news: {len(new_news)}")

    analyses = ai_summaries(new_news)

    messages = build_digest(
        new_news,
        analyses
    )

    for message in messages:
        send_telegram(message)

    for article in new_news:
        seen.add(article["id"])

    save_seen(seen)

    print("FX VOLUME TRADE NEWS V2 delivered successfully!")


if __name__ == "__main__":
    main()
