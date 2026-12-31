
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
# FX VOLUME TRADE NEWS AI V5
# PREMIUM FINANCIAL NEWS DESIGN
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
    "User-Agent": "FXVolumeTradeNews/5.0"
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

    (
        "Federal Reserve OR CPI OR inflation OR NFP OR interest rates",
        "en-US", "US", "US:en"
    ),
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


def short_text(value, limit):

    value = re.sub(
        r"\s+",
        " ",
        str(value or "")
    ).strip()

    if len(value) > limit:
        value = (
            value[:limit].rsplit(" ", 1)[0]
            .rstrip(" ،؛:")
            + "…"
        )

    return value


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
# OPENAI PROFESSIONAL ANALYSIS V5
# ==================================================

SYSTEM_PROMPT = """
أنت المحلل المالي ومحرر النشرة الرسمية FX VOLUME TRADE.

تخصصك:
Forex
Gold XAUUSD
US Indices
Macroeconomics
Central Banks

اكتب تحليلاً عربياً احترافياً ومختصراً.

قواعد التحليل:

1. لا تكرر عنوان الخبر في الملخص.
2. الملخص جملة واحدة واضحة.
3. اشرح أهمية الخبر للمتداول.
4. ميّز بين الخبر المؤكد والتوقع والرأي.
5. حدد التأثير: قوي أو متوسط أو ضعيف.
6. حدد الاتجاه لكل سوق:
   صعودي، هبوطي، محايد، غير محسوم.
7. لا تخترع بيانات أو أسباباً.
8. لا تعتبر توقعات المحللين حقائق.
9. لا تصنف الخبر قوياً لمجرد أن عنوانه مثير.
10. لا تخلط أسهم شركات تعدين الذهب مع XAUUSD.
11. لا تضف مناطق دعم أو مقاومة أو أسعار دخول وخروج.
12. لا تقدم توصيات شراء أو بيع.
13. تجنب التكرار والعبارات العامة.
14. لا تذكر أسماء المصادر أو الروابط.
15. لا تذكر سوقاً لا توجد صلة معقولة بينه وبين الخبر.
16. أعطِ قوة الخبر رقماً من 0 إلى 100 وفق الأثر المحتمل المدعوم بالمعلومات، وليس احتمال نجاح صفقة.
17. اجعل قوة الخبر متناسبة مع impact_level: قوي 70-100، متوسط 40-69، ضعيف 0-39.
18. لا تكرر الخبر نفسه بصيغتين مختلفتين.

الإيجاز:

- الملخص: 25 كلمة كحد أقصى.
- سبب التأثير: 15 كلمة.
- المتابعة: 12 كلمة.
- سبب تأثير كل سوق: 12 كلمة.

قوة التأثير:

قوي:
حدث اقتصادي أو نقدي كبير قد يغير توقعات الأسواق.

متوسط:
خبر مؤثر على سوق محدد لكن أثره مشروط.

ضعيف:
خبر ثانوي أو محدود الأثر.

إذا كانت المعلومات غير كافية:
اذكر ذلك بوضوح، واجعل الاتجاه غير محسوم والثقة منخفضة.

أعد JSON فقط:

{
  "analyses": [
    {
      "id": "ARTICLE_ID",
      "summary": "ملخص الخبر",
      "market_outlook": [
        {
          "market": "الذهب",
          "direction": "هبوطي",
          "reason": "سبب مختصر"
        }
      ],
      "impact_level": "متوسط",
      "impact_score": 65,
      "impact_reason": "سبب التأثير",
      "overall_direction": "هبوطي",
      "confidence": "متوسطة",
      "watch": "ما يجب متابعته"
    }
  ]
}
"""


# ==================================================
# OFFLINE FALLBACK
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

    description = item["description"]

    if (
        not description
        or description.lower() in item["title"].lower()
    ):
        summary = (
            "لا تتوفر معلومات كافية لإنتاج ملخص موثوق."
        )
    else:
        summary = (
            "تحليل احتياطي: "
            + description[:180]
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

        "impact_level": "ضعيف",

        "impact_score": 20,

        "impact_reason": (
            "تعذر الاتصال بالذكاء الاصطناعي."
        ),

        "overall_direction": "غير محسوم",

        "confidence": "منخفضة",

        "watch": "انتظار معلومات إضافية.",

        "ai_used": False
    }


# ==================================================
# OPENAI API REQUEST
# ==================================================

def openai_request(articles):

    payload_articles = []

    for article in articles:

        payload_articles.append({

            "id": article["id"],

            "title": article["title"][:300],

            "description": article["description"][:700]
        })

    user_content = (
        "حلل الأخبار التالية وفق التعليمات. "
        "لا تخترع معلومات. أعد JSON فقط.\n\n"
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

            return json.loads(content)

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
                        "OpenAI API quota exhausted."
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

    for market in markets[:3]:

        if not isinstance(market, dict):
            continue

        name = short_text(
            market.get("market", "الأسواق المالية"),
            35
        )

        direction = str(
            market.get("direction", "غير محسوم")
        )

        if direction not in VALID_DIRECTIONS:
            direction = "غير محسوم"

        reason = short_text(
            market.get("reason", ""),
            90
        )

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
        level = "غير محدد"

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

    summary = short_text(
        data.get("summary", ""),
        190
    )

    if not summary:
        return offline_analysis(article)

    return {

        "summary": summary,

        "market_outlook": clean_markets,

        "impact_level": level,

        "impact_score": max(0, min(100, int(data.get("impact_score", 50)))),

        "impact_reason": short_text(
            data.get("impact_reason", ""),
            120
        ),

        "overall_direction": overall,

        "confidence": confidence,

        "watch": short_text(
            data.get("watch", ""),
            95
        ),

        "ai_used": True
    }


# ==================================================
# AI ENGINE
# ==================================================

def analyze_news(items):

    if not OPENAI_API_KEY:

        print("OPENAI_API_KEY missing.")

        return [
            offline_analysis(item)
            for item in items
        ]

    try:

        print(
            f"Starting AI analysis: {len(items)} articles"
        )

        result = openai_request(items)

        returned = result.get("analyses", [])

        if not isinstance(returned, list):
            raise ValueError("Invalid AI response")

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

        print("Using offline fallback.")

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
# PREMIUM DESIGN HELPERS
# ==================================================

def impact_label(level):

    return {

        "قوي": "🔴 قوي",

        "متوسط": "🟠 متوسط",

        "ضعيف": "🟢 ضعيف"

    }.get(level, "⚪ غير محدد")


def direction_icon(direction):

    return {

        "صعودي": "📈",

        "هبوطي": "📉",

        "محايد": "➖",

        "متباين": "↕️",

        "غير محسوم": "⚪"

    }.get(direction, "⚪")


# ==================================================
# PREMIUM TELEGRAM DIGEST V5
# ==================================================

def build_digest(items, analyses):

    ai_count = sum(
        1 for a in analyses
        if a.get("ai_used")
    )

    now = datetime.now(timezone.utc)

    header = (

        "🚀 <b>FX VOLUME TRADE</b>\n"

        "<i>FINANCIAL MARKET INTELLIGENCE</i>\n"

        "━━━━━━━━━━━━━━━━━━\n"

        f"🗓 {now.strftime('%d %b %Y')}  •  "
        f"🕒 {now.strftime('%H:%M')} UTC\n"

        "🌍 FOREX  |  GOLD  |  INDICES\n"

        f"📰 <b>{len(items)} أخبار جديدة</b>  •  "

        f"🤖 AI {ai_count}/{len(items)}\n"

        "━━━━━━━━━━━━━━━━━━"
    )

    blocks = []

    for index, item in enumerate(items):

        analysis = analyses[index]

        title = html.escape(
            short_text(item["title"], 140)
        )

        summary = html.escape(
            short_text(
                analysis.get("summary"),
                190
            )
        )

        level = impact_label(
            analysis.get("impact_level")
        )

        overall = analysis.get(
            "overall_direction",
            "غير محسوم"
        )

        direction = (
            direction_icon(overall)
            + " "
            + html.escape(overall)
        )

        # MARKET OUTLOOK

        market_parts = []

        for market in analysis.get(
            "market_outlook", []
        )[:3]:

            name = html.escape(
                short_text(
                    market.get("market"),
                    35
                )
            )

            trend = html.escape(
                short_text(
                    market.get("direction"),
                    20
                )
            )

            reason = html.escape(
                short_text(
                    market.get("reason"),
                    70
                )
            )

            part = f"<b>{name}</b>: {trend}"

            if reason:
                part += f" — {reason}"

            market_parts.append(part)

        markets = "  |  ".join(market_parts)

        if not markets:
            markets = "غير محدد"

        # IMPACT REASON

        impact_reason = html.escape(
            short_text(
                analysis.get("impact_reason"),
                115
            )
        )

        if not impact_reason:
            impact_reason = "لا تتوفر معلومات كافية."

        # WHAT TO WATCH

        watch = html.escape(
            short_text(
                analysis.get("watch"),
                90
            )
        )

        if not watch:
            watch = "انتظار معلومات إضافية."

        confidence = html.escape(
            short_text(
                analysis.get("confidence"),
                15
            )
        )

        # AI STATUS

        ai_status = (
            "🤖 AI"
            if analysis.get("ai_used")
            else "⚠️ تحليل احتياطي"
        )

        # ARTICLE DESIGN — compact professional card.
        score = max(0, min(100, int(analysis.get("impact_score", 50))))
        if score >= 90:
            strength = "قوي جداً"
        elif score >= 70:
            strength = "قوي"
        elif score >= 40:
            strength = "متوسط"
        else:
            strength = "ضعيف"

        score_color = "🔴" if score >= 70 else ("🟠" if score >= 40 else "🟢")

        block = (
            f"<b>{index + 1}. {title}</b>\n"
            f"<i>{html.escape(' | '.join(m.get('market', '') for m in analysis.get('market_outlook', [])[:2]) or 'الأسواق المالية')}</i>\n"
            f"{direction}\n"
            f"💪 <b>قوة الخبر:</b> {score}/100 — {score_color} {strength}\n"
            f"📊 <b>قوة التأثير:</b> {level}\n"
            f"🎚 <b>ثقة التحليل:</b> {confidence}\n"
            f"📝 <b>الخلاصة:</b> {summary}\n"
            f"💡 <b>قراءة السوق:</b> {impact_reason}\n"
            f"👁 <b>المتابعة:</b> {watch}\n"
            f"<i>{ai_status}</i>\n"
            "┄┄┄┄┄┄┄┄┄┄"
        )

        blocks.append(block)

    footer = (

        "━━━━━━━━━━━━━━━━━━\n"

        "<b>FX VOLUME TRADE</b>\n"

        "<i>SMART NEWS • CLEAR ANALYSIS</i>"
    )

    # SPLIT MESSAGES SAFELY

    messages = []

    current = header

    for block in blocks:

        if (
            len(current)
            + len(block)
            + len(footer)
            + 2
            > MAX_TELEGRAM_LENGTH
        ):

            current += "\n\n" + footer

            messages.append(current)

            current = header

        current += "\n\n" + block

    if current != header:

        current += "\n\n" + footer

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
        "Starting FX VOLUME TRADE NEWS AI V5..."
    )

    # LOAD HISTORY

    seen = load_seen()

    # FETCH NEWS

    all_news = fetch_all_news()

    # FILTER NEW NEWS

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

    # BUILD PREMIUM DIGEST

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
        "FX VOLUME TRADE NEWS AI V5 delivered successfully!"
    )


# ==================================================
# START
# ==================================================

if __name__ == "__main__":

    main()
