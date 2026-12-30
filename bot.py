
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
# FX VOLUME TRADE NEWS FREE V3
# ==========================================

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

STATE_FILE = "seen_news.json"
LOOKBACK_HOURS = 30
MAX_ARTICLES = 15

HEADERS = {
    "User-Agent": "FXVolumeTradeNews/3.0"
}

# ==========================================
# NEWS SOURCES - INTERNAL FETCH ONLY
# Sources and links are never displayed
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

RELEVANCE_TERMS = [
    "gold", "bullion", "xau", "forex", "currency",
    "exchange rate", "dollar", "usd", "euro",
    "nasdaq", "s&p", "dow jones", "stocks",
    "indices", "equities", "wall street",
    "federal reserve", "fed", "ecb", "boj",
    "central bank", "interest rate", "inflation",
    "cpi", "ppi", "nfp", "payroll",
    "employment", "unemployment", "gdp",
    "pmi", "retail sales", "oil", "crude",
    "الذهب", "ذهب", "الفوركس", "العملات",
    "الدولار", "اليورو", "الين", "الجنيه",
    "ناسداك", "داو جونز", "مؤشرات",
    "الأسهم", "اسهم", "وول ستريت",
    "الفيدرالي", "الاحتياطي الفيدرالي",
    "البنك المركزي", "الفائدة", "التضخم",
    "الوظائف", "البطالة", "الناتج المحلي",
    "السندات", "النفط"
]


# ==========================================
# TEXT CLEANING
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

    return re.sub(
        r"\s+", " ",
        " ".join(parser.parts)
    ).strip()


def parse_date(value):

    try:
        dt = parsedate_to_datetime(value)

        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        return dt.astimezone(timezone.utc)

    except Exception:
        return None


# ==========================================
# RELEVANCE FILTER
# ==========================================

def is_relevant(article):

    text = (
        article["title"] + " " +
        article["description"]
    ).lower()

    return any(
        term in text
        for term in RELEVANCE_TERMS
    )


# ==========================================
# DUPLICATE FILTER
# ==========================================

def title_tokens(title):

    words = re.findall(
        r"[a-z0-9\u0600-\u06ff]+",
        title.lower()
    )

    ignored = {
        "the", "a", "an", "and", "or",
        "of", "to", "in", "for", "on",
        "with", "من", "في", "على", "إلى", "عن"
    }

    return {
        word for word in words
        if len(word) > 1 and word not in ignored
    }


def is_duplicate(article, accepted):

    tokens = title_tokens(article["title"])

    if not tokens:
        return False

    for old in accepted:

        old_tokens = title_tokens(old["title"])
        union = tokens | old_tokens

        if not union:
            continue

        similarity = (
            len(tokens & old_tokens) /
            len(union)
        )

        if similarity >= 0.72:
            return True

    return False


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

    with urllib.request.urlopen(
        request,
        timeout=25
    ) as response:

        data = response.read()

    root = ET.fromstring(data)

    results = []

    cutoff = (
        datetime.now(timezone.utc)
        - timedelta(hours=LOOKBACK_HOURS)
    )

    for item in root.findall(".//item"):

        title = clean_text(
            item.findtext("title", "")
        )

        link = item.findtext(
            "link", ""
        ).strip()

        description = clean_text(
            item.findtext("description", "")
        )

        published_dt = parse_date(
            item.findtext("pubDate", "")
        )

        if not title or not link:
            continue

        if published_dt and published_dt < cutoff:
            continue

        unique_id = hashlib.sha256(
            (
                title.lower() + "|" + link
            ).encode("utf-8")
        ).hexdigest()

        results.append({

            "id": unique_id,

            "title": title,

            "description": description[:700],

            "published_dt": (
                published_dt
                or datetime.now(timezone.utc)
            )
        })

    return results


def fetch_all_news():

    all_news = {}

    for query, lang, country, edition in FEEDS:

        try:

            articles = fetch_feed(
                query,
                lang,
                country,
                edition
            )

            for article in articles:

                all_news[article["id"]] = article

            print(f"Feed fetched: {query}")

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

    print(
        f"Relevant unique news: {len(filtered)}"
    )

    return filtered


# ==========================================
# FREE OFFLINE MARKET ANALYSIS
# NO OPENAI API REQUIRED
# ==========================================

def offline_summaries(items):

    analyses = {}

    gold_terms = [
        "gold", "xau", "bullion",
        "الذهب", "ذهب"
    ]

    forex_terms = [
        "forex", "currency", "dollar",
        "usd", "euro", "eur", "yen",
        "jpy", "pound", "sterling",
        "الفوركس", "العملات", "الدولار",
        "اليورو", "الين"
    ]

    index_terms = [
        "nasdaq", "s&p", "dow jones",
        "stocks", "equities", "indices",
        "index", "الأسهم", "ناسداك",
        "داو جونز", "المؤشرات"
    ]

    macro_terms = [
        "federal reserve", "fed", "ecb",
        "central bank", "interest rate",
        "inflation", "cpi", "nfp",
        "payroll", "employment",
        "unemployment", "gdp", "pmi",
        "الفيدرالي", "الفائدة",
        "التضخم", "البطالة", "الوظائف"
    ]

    for index, item in enumerate(items, 1):

        text = (
            item["title"] + " " +
            item["description"]
        ).lower()

        markets = []

        if any(x in text for x in gold_terms):
            markets.append("الذهب")

        if any(x in text for x in forex_terms):
            markets.append("الفوركس")

        if any(x in text for x in index_terms):
            markets.append("المؤشرات")

        if any(x in text for x in macro_terms):

            markets.extend([
                "الفوركس",
                "الذهب",
                "المؤشرات"
            ])

        markets = list(dict.fromkeys(markets))

        if not markets:
            markets = ["الأسواق المالية"]

        description = item["description"]

        if not description:
            description = "لا يتوفر وصف إضافي للخبر."

        analyses[str(index)] = {

            "summary": description[:450],

            "markets": " | ".join(markets),

            "impact": (
                "قد يؤثر على حركة السوق والتقلبات. "
                "الاتجاه يحتاج إلى تأكيد."
            ),

            "bias": "غير محسوم",

            "risk": (
                "راقب رد فعل السعر والبيانات الاقتصادية "
                "ومستويات الدعم والمقاومة."
            )
        }

    print(
        f"Offline analysis: {len(analyses)} articles"
    )

    return analyses


# ==========================================
# NEWS MEMORY
# ==========================================

def load_seen():

    try:

        with open(
            STATE_FILE,
            "r",
            encoding="utf-8"
        ) as file:

            data = json.load(file)

        return set(data.get("seen", []))

    except Exception:

        return set()


def save_seen(seen):

    data = {

        "updated_at": datetime.now(
            timezone.utc
        ).isoformat(),

        "seen": list(seen)[-8000:]
    }

    with open(
        STATE_FILE,
        "w",
        encoding="utf-8"
    ) as file:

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
        "https://api.telegram.org/bot"
        + BOT_TOKEN
        + "/sendMessage"
    )

    payload = {

        "chat_id": CHAT_ID,

        "text": message,

        "parse_mode": "HTML",

        "disable_web_page_preview": True
    }

    request = urllib.request.Request(

        url,

        data=json.dumps(
            payload,
            ensure_ascii=False
        ).encode("utf-8"),

        headers={
            "Content-Type": "application/json"
        },

        method="POST"
    )

    with urllib.request.urlopen(
        request,
        timeout=30
    ) as response:

        result = json.loads(
            response.read()
        )

    if not result.get("ok"):

        raise RuntimeError(
            f"Telegram error: {result}"
        )

    return True


# ==========================================
# BUILD FX VOLUME TRADE NEWS
# NO SOURCES
# NO LINKS
# CHANNEL BRANDING ONLY
# ==========================================

def build_digest(items, analyses):

    header = (

        "🚀 <b>FX VOLUME TRADE</b>\n"

        "━━━━━━━━━━━━━━━━━━\n"

        "📰 <b>النشرة الإخبارية المالية</b>\n"

        "🌍 Forex | Gold | Indices\n"

        f"🕒 {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')} UTC\n"

        f"📊 الأخبار الجديدة: {len(items)}\n"

        "━━━━━━━━━━━━━━━━━━\n"
    )

    blocks = []

    for index, item in enumerate(items, 1):

        analysis = analyses.get(
            str(index), {}
        )

        summary = analysis.get(
            "summary",
            "لا تتوفر معلومات كافية."
        )

        markets = analysis.get(
            "markets",
            "غير محدد"
        )

        impact = analysis.get(
            "impact",
            "غير محدد"
        )

        bias = analysis.get(
            "bias",
            "غير محسوم"
        )

        risk = analysis.get(
            "risk",
            "تابع تطورات السوق."
        )

        block = (

            f"📌 <b>{index}. "
            f"{html.escape(item['title'][:250])}</b>\n\n"

            f"📝 <b>الملخص:</b>\n"
            f"{html.escape(summary[:500])}\n\n"

            f"🎯 <b>الأسواق:</b>\n"
            f"{html.escape(markets[:150])}\n\n"

            f"📈 <b>التأثير المحتمل:</b>\n"
            f"{html.escape(impact[:300])}\n\n"

            f"⚖️ <b>الاتجاه:</b>\n"
            f"{html.escape(bias[:100])}\n\n"

            f"🔎 <b>ما يجب مراقبته:</b>\n"
            f"{html.escape(risk[:200])}\n"

            "━━━━━━━━━━━━━━━━━━"
        )

        blocks.append(block)

    messages = []

    current = header

    for block in blocks:

        if len(current) + len(block) + 2 > 3500:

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

    print(
        "Starting FX VOLUME TRADE NEWS FREE V3..."
    )

    seen = load_seen()

    all_news = fetch_all_news()

    new_news = [

        article for article in all_news

        if article["id"] not in seen

    ]

    new_news = new_news[:MAX_ARTICLES]

    if not new_news:

        print("No new financial news.")

        return

    print(
        f"New articles: {len(new_news)}"
    )

    # FREE OFFLINE ANALYSIS

    analyses = offline_summaries(
        new_news
    )

    messages = build_digest(
        new_news,
        analyses
    )

    # SEND TO TELEGRAM

    for message in messages:

        send_telegram(message)

    # SAVE NEWS HISTORY

    for article in new_news:

        seen.add(article["id"])

    save_seen(seen)

    print(
        "FX VOLUME TRADE NEWS FREE V3 delivered successfully!"
    )


if __name__ == "__main__":

    main()
