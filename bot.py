
import os
import re
import json
import time
import html
import hashlib
import urllib.request
import urllib.parse
import urllib.error
import xml.etree.ElementTree as ET

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser

# ==================================================
# FX VOLUME TRADE NEWS AI V4
# ==================================================

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

OPENAI_URL = "https://api.openai.com/v1/chat/completions"

STATE_FILE = "seen_news.json"

LOOKBACK_HOURS = 30
MAX_ARTICLES = 15
MAX_TELEGRAM_LENGTH = 3500

HEADERS = {
    "User-Agent": "FXVolumeTradeNews/4.0"
}

# ==================================================
# NEWS SOURCES
# ==================================================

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

# ==================================================
# TEXT CLEANING
# ==================================================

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
        r"\s+",
        " ",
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


def clean_headline(title, source):

    title = clean_text(title)
    source = clean_text(source)

    if source:

        suffix = " - " + source

        if title.lower().endswith(suffix.lower()):
            title = title[:-len(suffix)].strip()

    return title


# ==================================================
# RELEVANCE FILTER
# ==================================================

def is_relevant(article):

    text = (
        article["title"] + " " +
        article["description"]
    ).lower()

    return any(
        term in text
        for term in RELEVANCE_TERMS
    )


# ==================================================
# DUPLICATE FILTER
# ==================================================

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


# ==================================================
# FETCH NEWS
# ==================================================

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

        raw_title = item.findtext("title", "")

        source = item.findtext("source", "")

        title = clean_headline(
            raw_title,
            source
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

            "description": description[:900],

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


# ==================================================
# OFFLINE FALLBACK ANALYSIS
# Used only when OpenAI is unavailable
# ==================================================

def offline_analysis(item):

    text = (
        item["title"] + " " +
        item["description"]
    ).lower()

    markets = []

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
        "الأسهم", "ناسداك", "داو جونز",
        "المؤشرات"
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

    if any(x in text for x in gold_terms):
        markets.append("الذهب")

    if any(x in text for x in forex_terms):
        markets.append("الفوركس")

    if any(x in text for x in index_terms):
        markets.append("المؤشرات")

    if any(x in text for x in macro_terms):
        markets.extend([
            "الذهب", "الفوركس", "المؤشرات"
        ])

    markets = list(dict.fromkeys(markets))

    if not markets:
        markets = ["الأسواق المالية"]

    strong_terms = [
        "interest rate", "rate decision",
        "federal reserve", "fed decision",
        "cpi", "nfp", "nonfarm payroll",
        "inflation", "recession",
        "war", "sanctions", "crisis",
        "قرار الفائدة", "الفيدرالي",
        "التضخم", "الوظائف الأمريكية",
        "الحرب", "العقوبات", "الأزمة"
    ]

    medium_terms = [
        "forecast", "outlook", "earnings",
        "central bank", "treasury",
        "gold position", "investors",
        "توقعات", "أرباح", "مستثمرون",
        "البنك المركزي", "السندات"
    ]

    if any(x in text for x in strong_terms):
        level = "غير محدد - يحتاج تحليلاً"

    elif any(x in text for x in medium_terms):
        level = "غير محدد - يحتاج تحليلاً"

    else:
        level = "غير محدد - يحتاج تحليلاً"

    description = item["description"]

    if (
        not description
        or description.lower() in item["title"].lower()
    ):
        summary = (
            "لا يتوفر وصف كافٍ لإنتاج ملخص موثوق. "
            "يلزم الاطلاع على تفاصيل الخبر."
        )
    else:
        summary = (
            "تحليل احتياطي: "
            + description[:350]
        )

    return {

        "summary": summary,

        "market_outlook": [
            {
                "market": market,
                "direction": "غير محسوم",
                "reason": "التحليل الذكي غير متاح حالياً."
            }
            for market in markets
        ],

        "impact_level": level,

        "impact_reason": (
            "تعذر الاتصال بالذكاء الاصطناعي. "
            "لا يمكن تأكيد قوة التأثير."
        ),

        "overall_direction": "غير محسوم",

        "confidence": "منخفضة",

        "watch": (
            "تحقق من تفاصيل الخبر ورد فعل السعر "
            "قبل اتخاذ أي قرار تداول."
        ),

        "ai_used": False
    }


# ==================================================
# OPENAI AI ANALYSIS
# ==================================================

SYSTEM_PROMPT = """
أنت محلل مالي محترف متخصص في:

Forex
Gold XAUUSD
US Indices
Macroeconomics
Central Banks
Financial Markets

مهمتك تحليل الأخبار المقدمة لك باللغة العربية.

قواعد إلزامية:

1. لا تكرر عنوان الخبر في الملخص.
2. لا تخترع معلومات أو أرقاماً أو أحداثاً غير موجودة.
3. إذا كانت المعلومات غير كافية، صرّح بذلك.
4. اشرح الأثر الاقتصادي المحتمل وليس مجرد إعادة صياغة الخبر.
5. صنّف قوة التأثير إلى:
   قوي، متوسط، ضعيف.
6. حدد الاتجاه لكل سوق متأثر:
   صعودي، هبوطي، محايد، غير محسوم.
7. لا تفترض أن الخبر الإيجابي للدولار إيجابي للذهب.
8. راعِ العلاقة بين العوائد والدولار والذهب والأسهم.
9. لا تعتبر التوقعات أو الآراء حقائق مؤكدة.
10. لا تقدم توصية شراء أو بيع.
11. اكتب ملخصاً عربياً واضحاً ومختصراً.
12. لا تذكر أسماء المصادر أو الروابط.

تعريف قوة التأثير:

قوي:
خبر اقتصادي أو نقدي مهم يمكن أن يغير توقعات الأسواق
أو يرفع التقلبات بصورة كبيرة.

متوسط:
خبر قد يؤثر على سوق أو أصل محدد، لكن أثره
يعتمد على السياق وتأكيد حركة السعر.

ضعيف:
خبر محدود الأهمية أو تأثيره غير مباشر.

يجب أن يكون التصنيف مبنياً على أهمية الحدث
والمعلومات المتاحة، وليس على التخمين.

أعد النتيجة بصيغة JSON فقط بالشكل التالي:

{
  "analyses": [
    {
      "id": "ARTICLE_ID",
      "summary": "ملخص تحليلي",
      "market_outlook": [
        {
          "market": "الذهب",
          "direction": "صعودي",
          "reason": "سبب التأثير"
        }
      ],
      "impact_level": "قوي",
      "impact_reason": "سبب تصنيف قوة التأثير",
      "overall_direction": "متباين",
      "confidence": "متوسطة",
      "watch": "ما يجب مراقبته"
    }
  ]
}
"""


def openai_request(articles):

    payload_articles = []

    for article in articles:

        payload_articles.append({

            "id": article["id"],

            "title": article["title"][:300],

            "description": article["description"][:700]
        })

    user_content = (
        "حلل الأخبار التالية.\n"
        "لا تستنتج معلومات غير موجودة.\n"
        "أعد جميع النتائج بصيغة JSON.\n\n"
        + json.dumps(
            payload_articles,
            ensure_ascii=False
        )
    )

    payload = {

        "model": OPENAI_MODEL,

        "messages": [

            {
                "role": "system",
                "content": SYSTEM_PROMPT
            },

            {
                "role": "user",
                "content": user_content
            }
        ],

        "response_format": {
            "type": "json_object"
        },

        "temperature": 0.2,

        "max_tokens": 5000
    }

    request = urllib.request.Request(

        OPENAI_URL,

        data=json.dumps(
            payload,
            ensure_ascii=False
        ).encode("utf-8"),

        headers={

            "Authorization": (
                "Bearer " + OPENAI_API_KEY
            ),

            "Content-Type": "application/json"
        },

        method="POST"
    )

    for attempt in range(3):

        try:

            with urllib.request.urlopen(
                request,
                timeout=90
            ) as response:

                result = json.loads(
                    response.read().decode("utf-8")
                )

            content = (
                result["choices"][0]
                ["message"]["content"]
            )

            if not content:
                raise ValueError("Empty AI response")

            parsed = json.loads(content)

            return parsed

        except urllib.error.HTTPError as error:

            error_body = error.read().decode(
                "utf-8",
                errors="replace"
            )

            print(
                f"OpenAI HTTP error {error.code}: "
                f"{error_body[:1000]}"
            )

            if error.code == 429:

                if (
                    "insufficient_quota" in error_body
                    or "billing_hard_limit" in error_body
                ):
                    raise RuntimeError(
                        "OpenAI API quota or billing exhausted."
                    )

                if attempt < 2:
                    time.sleep(5 * (attempt + 1))
                    continue

            elif error.code >= 500 and attempt < 2:

                time.sleep(4 * (attempt + 1))
                continue

            raise

        except (
            urllib.error.URLError,
            TimeoutError
        ) as error:

            print(f"OpenAI connection error: {error}")

            if attempt < 2:
                time.sleep(4 * (attempt + 1))
                continue

            raise

    raise RuntimeError("OpenAI request failed")


# ==================================================
# ANALYSIS VALIDATION
# ==================================================

VALID_LEVELS = {
    "قوي", "متوسط", "ضعيف"
}

VALID_DIRECTIONS = {
    "صعودي", "هبوطي", "محايد", "غير محسوم"
}


def normalize_analysis(data, article):

    markets = data.get("market_outlook", [])

    if not isinstance(markets, list):
        markets = []

    clean_markets = []

    for market in markets[:5]:

        if not isinstance(market, dict):
            continue

        name = str(
            market.get("market", "الأسواق المالية")
        )[:60]

        direction = str(
            market.get("direction", "غير محسوم")
        )

        if direction not in VALID_DIRECTIONS:
            direction = "غير محسوم"

        reason = str(
            market.get("reason", "")
        )[:180]

        clean_markets.append({

            "market": name,

            "direction": direction,

            "reason": reason
        })

    if not clean_markets:

        return offline_analysis(article)

    level = str(
        data.get("impact_level", "متوسط")
    )

    if level not in VALID_LEVELS:
        level = "متوسط"

    overall = str(
        data.get("overall_direction", "غير محسوم")
    )

    allowed_overall = (
        VALID_DIRECTIONS | {"متباين"}
    )

    if overall not in allowed_overall:
        overall = "غير محسوم"

    confidence = str(
        data.get("confidence", "منخفضة")
    )

    if confidence not in {
        "مرتفعة", "متوسطة", "منخفضة"
    }:
        confidence = "منخفضة"

    summary = str(
        data.get("summary", "")
    ).strip()[:500]

    if not summary:
        return offline_analysis(article)

    return {

        "summary": summary,

        "market_outlook": clean_markets,

        "impact_level": level,

        "impact_reason": str(
            data.get("impact_reason", "")
        )[:250],

        "overall_direction": overall,

        "confidence": confidence,

        "watch": str(
            data.get("watch", "")
        )[:250],

        "ai_used": True
    }


# ==================================================
# AI ENGINE WITH SAFE FALLBACK
# ==================================================

def analyze_news(items):

    if not OPENAI_API_KEY:

        print(
            "OPENAI_API_KEY missing. "
            "Using offline fallback."
        )

        return [
            offline_analysis(item)
            for item in items
        ]

    try:

        print(
            f"Starting OpenAI analysis: {len(items)} articles"
        )

        result = openai_request(items)

        returned = result.get("analyses", [])

        if not isinstance(returned, list):
            raise ValueError("Invalid AI analysis structure")

        by_id = {}

        for entry in returned:

            if isinstance(entry, dict):

                article_id = entry.get("id")

                if article_id:
                    by_id[str(article_id)] = entry

        analyses = []

        ai_count = 0

        for article in items:

            entry = by_id.get(article["id"])

            if entry:

                analysis = normalize_analysis(
                    entry,
                    article
                )

            else:

                analysis = offline_analysis(article)

            if analysis["ai_used"]:
                ai_count += 1

            analyses.append(analysis)

        print(
            f"AI analyzed: {ai_count}/{len(items)}"
        )

        return analyses

    except Exception as error:

        print(
            f"AI analysis unavailable: {error}"
        )

        print(
            "Using clearly marked offline fallback."
        )

        return [
            offline_analysis(item)
            for item in items
        ]


# ==================================================
# NEWS MEMORY
# ==================================================

def load_seen():

    try:

        with open(
            STATE_FILE,
            "r",
            encoding="utf-8"
        ) as file:

            data = json.load(file)

        if isinstance(data, dict):
            return set(data.get("seen", []))

        return set()

    except Exception:

        return set()


def save_seen(seen):

    data = {

        "updated_at": datetime.now(
            timezone.utc
        ).isoformat(),

        "seen": sorted(list(seen))[-8000:]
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


# ==================================================
# TELEGRAM
# ==================================================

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


# ==================================================
# IMPACT LABEL
# ==================================================

def impact_label(level):

    labels = {

        "قوي": "🔴 تأثير قوي",

        "متوسط": "🟠 تأثير متوسط",

        "ضعيف": "🟢 تأثير ضعيف"
    }

    return labels.get(
        level,
        "⚪ التأثير غير محدد"
    )


# ==================================================
# BUILD TELEGRAM DIGEST
# NO SOURCE NAMES
# NO LINKS
# CHANNEL BRANDING ONLY
# ==================================================

def build_digest(items, analyses):

    ai_count = sum(
        1 for a in analyses
        if a.get("ai_used")
    )

    header = (

        "🚀 <b>FX VOLUME TRADE</b>\n"

        "━━━━━━━━━━━━━━━━━━\n"

        "📰 <b>النشرة الإخبارية المالية</b>\n"

        "🌍 Forex | Gold | Indices\n"

        f"🕒 {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')} UTC\n"

        f"📊 الأخبار الجديدة: {len(items)}\n"

        f"🤖 تحليل AI: {ai_count}/{len(items)}\n"

        "━━━━━━━━━━━━━━━━━━"
    )

    blocks = []

    for index, item in enumerate(items):

        analysis = analyses[index]

        markets = analysis["market_outlook"]

        market_lines = []

        for market in markets:

            market_lines.append(

                "• "
                + html.escape(market["market"])
                + ": "
                + html.escape(market["direction"])
                + "\n  "
                + html.escape(market["reason"])
            )

        markets_text = "\n".join(market_lines)

        level = impact_label(
            analysis["impact_level"]
        )

        ai_status = (
            "🤖 تحليل الذكاء الاصطناعي"
            if analysis.get("ai_used")
            else "⚠️ تحليل احتياطي - AI غير متاح"
        )

        block = (

            f"📌 <b>{index + 1}. "
            f"{html.escape(item['title'][:220])}</b>\n\n"

            f"{ai_status}\n\n"

            f"📝 <b>الملخص التحليلي:</b>\n"
            f"{html.escape(analysis['summary'])}\n\n"

            f"🎯 <b>الأسواق والاتجاهات:</b>\n"
            f"{markets_text}\n\n"

            f"📊 <b>قوة التأثير:</b>\n"
            f"{level}\n\n"

            f"📈 <b>سبب التأثير:</b>\n"
            f"{html.escape(analysis['impact_reason'])}\n\n"

            f"⚖️ <b>الاتجاه العام:</b>\n"
            f"{html.escape(analysis['overall_direction'])}\n\n"

            f"🎚 <b>ثقة التحليل:</b>\n"
            f"{html.escape(analysis['confidence'])}\n\n"

            f"🔎 <b>ما يجب مراقبته:</b>\n"
            f"{html.escape(analysis['watch'])}\n"

            "━━━━━━━━━━━━━━━━━━"
        )

        blocks.append(block)

    messages = []

    current = header

    for block in blocks:

        if (
            len(current) + len(block) + 2
            > MAX_TELEGRAM_LENGTH
        ):

            messages.append(current)

            current = header

        current += "\n\n" + block

    if current != header:
        messages.append(current)

    return messages


# ==================================================
# MAIN ENGINE
# ==================================================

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
        "Starting FX VOLUME TRADE NEWS AI V4..."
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

    # AI ANALYSIS

    analyses = analyze_news(
        new_news
    )

    # BUILD DIGEST

    messages = build_digest(
        new_news,
        analyses
    )

    # SEND TELEGRAM

    for message in messages:

        send_telegram(message)

        time.sleep(1)

    # SAVE HISTORY AFTER SUCCESSFUL DELIVERY

    for article in new_news:
        seen.add(article["id"])

    save_seen(seen)

    print(
        "FX VOLUME TRADE NEWS AI V4 delivered successfully!"
    )


if __name__ == "__main__":

    main()
