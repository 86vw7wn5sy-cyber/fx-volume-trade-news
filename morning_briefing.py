
import os
import re
import json
import time
import html
import argparse
import urllib.request
import urllib.error
from datetime import datetime
from zoneinfo import ZoneInfo

import arabic_reshaper
from bidi.algorithm import get_display
from PIL import Image, ImageDraw, ImageFont

# ==================================================
# FX VOLUME TRADE - OFFICIAL MORNING BRIEFING
# ==================================================

BEIRUT = ZoneInfo("Asia/Beirut")

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

OPENAI_URL = "https://api.openai.com/v1/responses"
TELEGRAM_URL = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"

# Repository root:
# Script location: .github/workflows/morning_briefing.py

BASE_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..")
)

LOGO_PATH = os.path.join(
    BASE_DIR, "fx_volume_trade_logo.png"
)

OUTPUT_IMAGE = os.path.join(
    BASE_DIR, "fx_volume_trade_morning.jpg"
)

MONTHS_AR = [
    "", "يناير", "فبراير", "مارس", "أبريل", "مايو",
    "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر",
    "نوفمبر", "ديسمبر"
]

WEEKDAYS_AR = [
    "الاثنين", "الثلاثاء", "الأربعاء",
    "الخميس", "الجمعة", "السبت", "الأحد"
]

# ==================================================
# AI OUTPUT SCHEMA
# ==================================================

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "day_summary": {"type": "string"},
        "events": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "time_beirut": {"type": "string"},
                    "country": {"type": "string"},
                    "title": {"type": "string"},
                    "relevance": {
                        "type": "string",
                        "enum": ["مرتفع", "متوسط", "منخفض"]
                    },
                    "reason": {"type": "string"},
                    "watch": {"type": "string"}
                },
                "required": [
                    "time_beirut", "country", "title",
                    "relevance", "reason", "watch"
                ]
            }
        },
        "overnight_headlines": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "title": {"type": "string"},
                    "summary": {"type": "string"},
                    "markets": {"type": "string"}
                },
                "required": ["title", "summary", "markets"]
            }
        },
        "overall_watch": {"type": "string"},
        "no_major_releases": {"type": "boolean"},
        "caption": {"type": "string"}
    },
    "required": [
        "day_summary", "events", "overnight_headlines",
        "overall_watch", "no_major_releases", "caption"
    ]
}

SYSTEM_PROMPT = """
أنت فريق تحرير النشرة الاقتصادية الصباحية لقناة FX VOLUME TRADE.

مهمتك إعداد موجز اقتصادي يومي دقيق للفوركس والذهب XAUUSD
والمؤشرات الرئيسية.

قواعد البحث والتحقق:

1. ابحث عن تاريخ اليوم المحدد فقط.
2. أعط الأولوية للمصادر الرسمية:
   البنوك المركزية والجهات الإحصائية الحكومية.
3. تحقق من مواعيد الأحداث من التقويمات الرسمية.
4. لا تدرج إلا الأحداث المجدولة في ذلك التاريخ.
5. إذا لم يُعلن وقت الحدث رسمياً اكتب: غير معلن.
6. حوّل الأوقات إلى توقيت بيروت Asia/Beirut.
7. لا تخمّن أوقاتاً أو توقعات أو نتائج فعلية.
8. لا تضف Actual أو Forecast أو Previous.
9. ميّز الأحداث المجدولة عن الأخبار الليلية.
10. اختر أهم ثلاثة أحداث مجدولة على الأكثر.
11. اختر أهم خبرين ليليين على الأكثر.
12. إذا لم توجد أحداث كبرى مؤكدة اجعل events فارغة.
13. لا تخترع اتجاه السوق.
14. لا تضف مستويات سعرية أو توصيات شراء وبيع.
15. اكتب باللغة العربية الفصحى.
16. قيّم الأهمية: مرتفع، متوسط، منخفض.
17. لا تذكر روابط المصادر في النص المنشور.
18. لا تكرر أحداث الأيام السابقة.
19. راعِ الإغلاقات والعطلات الرسمية للأسواق.
20. لا تملأ الأجندة بأخبار ثانوية لمجرد زيادة المحتوى.

أعد JSON مطابقاً للمخطط فقط.
"""

# ==================================================
# HTTP
# ==================================================

def request_json(url, payload, headers, timeout=150):

    body = json.dumps(
        payload,
        ensure_ascii=False
    ).encode("utf-8")

    request = urllib.request.Request(
        url,
        data=body,
        headers=headers,
        method="POST"
    )

    try:
        with urllib.request.urlopen(
            request, timeout=timeout
        ) as response:

            return json.loads(
                response.read().decode("utf-8")
            )

    except urllib.error.HTTPError as error:

        details = error.read().decode(
            "utf-8", errors="replace"
        )

        raise RuntimeError(
            f"HTTP {error.code}: {details[:1800]}"
        )


def extract_output_text(response):

    parts = []

    for item in response.get("output", []):

        if item.get("type") != "message":
            continue

        for part in item.get("content", []):

            if part.get("type") == "output_text":
                parts.append(part.get("text", ""))

    result = "\n".join(parts).strip()

    if not result:
        raise RuntimeError("OpenAI returned no output.")

    return result


def extract_citations(response):

    citations = []

    for item in response.get("output", []):

        if item.get("type") != "message":
            continue

        for part in item.get("content", []):

            for annotation in part.get("annotations", []):

                if annotation.get("type") == "url_citation":

                    info = annotation.get("url_citation", {})

                    if info.get("url"):
                        citations.append({
                            "title": info.get("title", ""),
                            "url": info["url"]
                        })

    return citations


# ==================================================
# CLEANING AND VALIDATION
# ==================================================

def clean_plain(value):

    value = str(value or "")
    value = re.sub(r"https?://\S+", "", value)
    value = re.sub(r"\[[0-9]+\]", "", value)
    value = re.sub(r"\s+", " ", value)

    return value.strip()


def validate_briefing(data):

    if not isinstance(data, dict):
        raise RuntimeError("Invalid briefing.")

    if not isinstance(data.get("events"), list):
        raise RuntimeError("Invalid events list.")

    if not isinstance(data.get("overnight_headlines"), list):
        raise RuntimeError("Invalid headlines list.")

    data["events"] = data["events"][:3]
    data["overnight_headlines"] = (
        data["overnight_headlines"][:2]
    )

    for event in data["events"]:

        event_time = str(
            event.get("time_beirut", "")
        ).strip()

        if event_time != "غير معلن":

            if not re.fullmatch(
                r"(?:[01]\d|2[0-3]):[0-5]\d",
                event_time
            ):
                event["time_beirut"] = "غير معلن"

        for field in (
            "country", "title", "reason", "watch"
        ):
            event[field] = clean_plain(
                event.get(field, "")
            )[:220]

        if event.get("relevance") not in (
            "مرتفع", "متوسط", "منخفض"
        ):
            event["relevance"] = "متوسط"

    for headline in data["overnight_headlines"]:

        for field in ("title", "summary", "markets"):

            headline[field] = clean_plain(
                headline.get(field, "")
            )[:220]

    for field, limit in (
        ("day_summary", 180),
        ("overall_watch", 220),
        ("caption", 500)
    ):
        data[field] = clean_plain(
            data.get(field, "")
        )[:limit]

    if not data["events"]:
        data["no_major_releases"] = True

    if not data["day_summary"]:

        data["day_summary"] = (
            "لا توجد إصدارات اقتصادية كبرى مؤكدة اليوم."
            if data["no_major_releases"]
            else "متابعة أهم المحركات الاقتصادية اليوم."
        )

    if not data["caption"]:
        data["caption"] = "أهم مواعيد الأسواق لهذا اليوم."

    if not data["overall_watch"]:
        data["overall_watch"] = (
            "تابع البيانات الاقتصادية وردود فعل الأسواق."
        )

    return data


# ==================================================
# AI RESEARCH ENGINE
# ==================================================

def research_briefing(now):

    if not OPENAI_API_KEY:
        raise RuntimeError("Missing OPENAI_API_KEY.")

    date_text = now.strftime("%Y-%m-%d")
    weekday = WEEKDAYS_AR[now.weekday()]

    user_prompt = f"""
تاريخ النشرة: {date_text}
اليوم: {weekday}

المنطقة الزمنية:
Asia/Beirut

وقت إعداد النشرة:
{now.strftime('%H:%M')}

ابحث في الويب عن:

1. أهم الإصدارات الاقتصادية لهذا اليوم.
2. اجتماعات وتصريحات البنوك المركزية.
3. الإغلاقات الاستثنائية للأسواق.
4. أهم الأخبار الليلية المؤثرة في Forex وGold وIndices.

تحقق من المصادر الرسمية والمواعيد.

لا تستخدم أحداث الغد أو الأيام السابقة.

إذا لم توجد أحداث كبرى مؤكدة:
events=[] و no_major_releases=true.

لا تخترع أي معلومات.

أعد JSON فقط حسب المخطط.
"""

    payload = {

        "model": OPENAI_MODEL,

        "tools": [
            {
                "type": "web_search",
                "search_context_size": "high"
            }
        ],

        "input": [

            {
                "role": "system",
                "content": [
                    {
                        "type": "input_text",
                        "text": SYSTEM_PROMPT
                    }
                ]
            },

            {
                "role": "user",
                "content": [
                    {
                        "type": "input_text",
                        "text": user_prompt
                    }
                ]
            }

        ],

        "text": {
            "format": {
                "type": "json_schema",
                "name": "fx_morning_briefing",
                "strict": True,
                "schema": SCHEMA
            }
        },

        "max_output_tokens": 5000
    }

    response = request_json(

        OPENAI_URL,

        payload,

        {
            "Authorization": f"Bearer {OPENAI_API_KEY}",
            "Content-Type": "application/json"
        }

    )

    if response.get("status") not in (None, "completed"):

        raise RuntimeError(
            f"OpenAI status: {response.get('status')}"
        )

    text = extract_output_text(response)

    try:
        data = json.loads(text)

    except json.JSONDecodeError:

        raise RuntimeError(
            f"Invalid JSON: {text[:1000]}"
        )

    citations = extract_citations(response)

    print(f"Research sources found: {len(citations)}")

    for source in citations[:12]:
        print(
            f"Source: {source.get('title')} | "
            f"{source.get('url')}"
        )

    return validate_briefing(data)


# ==================================================
# ARABIC TEXT ENGINE
# ==================================================

def shape(text):

    try:
        reshaped = arabic_reshaper.reshape(
            str(text or "")
        )
        return get_display(reshaped)

    except Exception:
        return str(text or "")


# ==================================================
# FONT ENGINE
# ==================================================

def load_fonts():

    regular_paths = [
        "/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    ]

    bold_paths = [
        "/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    ]

    regular = next(
        (p for p in regular_paths if os.path.exists(p)),
        None
    )

    bold = next(
        (p for p in bold_paths if os.path.exists(p)),
        regular
    )

    if not regular:
        raise RuntimeError(
            "Arabic font not found. Install fonts-noto-core."
        )

    basic = ImageFont.Layout.BASIC

    def load_font(path, size):

        return ImageFont.truetype(
            path,
            size,
            layout_engine=basic
        )

    return {
        "small": load_font(regular, 20),
        "body": load_font(regular, 24),
        "body_bold": load_font(bold, 26),
        "title": load_font(bold, 32),
        "section": load_font(bold, 30),
        "brand": load_font(bold, 43),
        "impact": load_font(bold, 19),
        "time": load_font(bold, 27),
        "footer": load_font(regular, 18)
    }


# ==================================================
# POSTER TEXT FUNCTIONS
# ==================================================

def measured_width(draw, text, font):

    box = draw.textbbox(
        (0, 0),
        shape(text),
        font=font
    )

    return box[2] - box[0]


def wrap_text(draw, text, font, max_width, max_lines=2):

    words = str(text or "").split()

    lines = []
    current = ""

    for word in words:

        candidate = f"{current} {word}".strip()

        if (
            not current
            or measured_width(draw, candidate, font) <= max_width
        ):
            current = candidate

        else:
            lines.append(current)
            current = word

    if current:
        lines.append(current)

    if len(lines) > max_lines:

        lines = lines[:max_lines]
        last = lines[-1]

        while (
            last
            and measured_width(draw, last + "…", font) > max_width
        ):
            last = (
                last.rsplit(" ", 1)[0]
                if " " in last
                else last[:-1]
            )

        lines[-1] = last.rstrip() + "…"

    return lines


def draw_rtl(
    draw,
    xy,
    text,
    font,
    fill,
    max_width=None,
    max_lines=2,
    spacing=5
):

    x, y = xy

    if max_width is None:

        draw.text(
            (x, y),
            shape(text),
            font=font,
            fill=fill,
            anchor="ra"
        )

        return y + font.size + spacing

    for line in wrap_text(
        draw,
        text,
        font,
        max_width,
        max_lines
    ):

        draw.text(
            (x, y),
            shape(line),
            font=font,
            fill=fill,
            anchor="ra"
        )

        y += font.size + spacing

    return y


def draw_pill(draw, x, y, text, fill, font, text_fill):

    rendered = shape(text)

    box = draw.textbbox(
        (0, 0),
        rendered,
        font=font
    )

    width = box[2] - box[0] + 30
    height = box[3] - box[1] + 18

    draw.rounded_rectangle(
        (x, y, x + width, y + height),
        radius=16,
        fill=fill
    )

    draw.text(
        (x + width / 2, y + 7),
        rendered,
        font=font,
        fill=text_fill,
        anchor="ma"
    )


def impact_style(level):

    if level == "مرتفع":
        return (
            "أهمية مرتفعة",
            (112, 44, 53),
            (255, 224, 224)
        )

    if level == "متوسط":
        return (
            "أهمية متوسطة",
            (105, 72, 34),
            (255, 235, 198)
        )

    return (
        "أهمية محدودة",
        (35, 82, 69),
        (207, 244, 222)
    )


# ==================================================
# OFFICIAL LOGO ENGINE
# ==================================================

def add_official_logo(image):

    if not os.path.exists(LOGO_PATH):

        print(
            "WARNING: Official logo not found: "
            + LOGO_PATH
        )

        return

    try:

        logo = Image.open(LOGO_PATH).convert("RGBA")

        logo.thumbnail(
            (175, 155),
            Image.Resampling.LANCZOS
        )

        # Logo position: upper-left brand area

        x = 65
        y = 48

        # Preserve transparency when available

        image.paste(
            logo,
            (x, y),
            logo
        )

        print("Official FX VOLUME TRADE logo added.")

    except Exception as error:

        print(f"Logo loading error: {error}")


# ==================================================
# PREMIUM POSTER DESIGN
# ==================================================

def draw_poster(data, now):

    width = 1080
    height = 1350

    image = Image.new(
        "RGB",
        (width, height),
        (8, 18, 36)
    )

    draw = ImageDraw.Draw(image)

    # Navy gradient

    for y in range(height):

        t = y / height

        color = (
            int(8 + 4 * t),
            int(18 + 7 * t),
            int(36 + 13 * t)
        )

        draw.line(
            (0, y, width, y),
            fill=color
        )

    fonts = load_fonts()

    gold = (225, 184, 106)
    white = (242, 246, 251)
    muted = (165, 182, 201)
    card = (15, 31, 51)
    cyan = (76, 190, 194)

    # Background decoration

    draw.ellipse(
        (790, -260, 1320, 270),
        outline=(29, 58, 83),
        width=3
    )

    draw.ellipse(
        (850, -205, 1260, 205),
        outline=(22, 44, 68),
        width=2
    )

    draw.rounded_rectangle(
        (38, 35, 1042, 1315),
        radius=32,
        outline=(38, 61, 83),
        width=2
    )

    # Official logo

    add_official_logo(image)

    draw = ImageDraw.Draw(image)

    # Brand name

    draw.text(
        (1005, 65),
        "FX VOLUME TRADE",
        font=fonts["brand"],
        fill=gold,
        anchor="ra"
    )

    draw.text(
        (1005, 116),
        "FINANCIAL MARKET INTELLIGENCE",
        font=fonts["small"],
        fill=muted,
        anchor="ra"
    )

    # Date

    date_label = (
        f"{WEEKDAYS_AR[now.weekday()]}، "
        f"{now.day} {MONTHS_AR[now.month]} {now.year}"
    )

    draw_rtl(
        draw,
        (1005, 164),
        date_label,
        fonts["body"],
        white
    )

    # Summary box

    draw.rounded_rectangle(
        (70, 210, 1010, 310),
        radius=20,
        fill=(17, 43, 64),
        outline=(42, 88, 109),
        width=2
    )

    draw_rtl(
        draw,
        (972, 224),
        "النشرة الصباحية للأسواق",
        fonts["section"],
        gold
    )

    draw_rtl(
        draw,
        (972, 270),
        data["day_summary"],
        fonts["body"],
        white,
        max_width=850,
        max_lines=1
    )

    # Scheduled events

    y = 340

    draw_rtl(
        draw,
        (1005, y),
        "أهم المواعيد المجدولة",
        fonts["section"],
        white
    )

    y += 52

    events = data["events"][:3]

    if not events:

        draw.rounded_rectangle(
            (70, y, 1010, y + 132),
            radius=20,
            fill=card,
            outline=(48, 73, 95),
            width=2
        )

        draw_rtl(
            draw,
            (970, y + 25),
            "لا توجد إصدارات اقتصادية كبرى مؤكدة اليوم",
            fonts["title"],
            gold,
            max_width=850,
            max_lines=2
        )

        draw_rtl(
            draw,
            (970, y + 88),
            "لن نملأ الأجندة بأحداث ثانوية أو غير مؤكدة.",
            fonts["small"],
            muted,
            max_width=850,
            max_lines=1
        )

        y += 150

    else:

        for event in events:

            draw.rounded_rectangle(
                (70, y, 1010, y + 145),
                radius=20,
                fill=card,
                outline=(43, 68, 91),
                width=2
            )

            draw_rtl(
                draw,
                (970, y + 15),
                event["title"],
                fonts["title"],
                white,
                max_width=760,
                max_lines=1
            )

            draw_rtl(
                draw,
                (970, y + 57),
                event["country"],
                fonts["small"],
                muted,
                max_width=750,
                max_lines=1
            )

            draw.text(
                (95, y + 20),
                event["time_beirut"],
                font=fonts["time"],
                fill=gold,
                anchor="la"
            )

            label, pill_fill, pill_text = impact_style(
                event["relevance"]
            )

            draw_pill(
                draw,
                88,
                y + 73,
                label,
                pill_fill,
                fonts["impact"],
                pill_text
            )

            draw_rtl(
                draw,
                (970, y + 105),
                event["reason"],
                fonts["small"],
                (205, 218, 230),
                max_width=850,
                max_lines=1
            )

            y += 158

    # Overnight headlines

    headlines = data["overnight_headlines"][:2]

    if headlines:

        draw_rtl(
            draw,
            (1005, y + 8),
            "أبرز تطورات الليل",
            fonts["section"],
            white
        )

        y += 57

        for headline in headlines:

            draw.rounded_rectangle(
                (70, y, 1010, y + 76),
                radius=17,
                fill=(13, 27, 45),
                outline=(36, 59, 79),
                width=1
            )

            draw_rtl(
                draw,
                (970, y + 8),
                headline["title"],
                fonts["body_bold"],
                gold,
                max_width=850,
                max_lines=1
            )

            draw_rtl(
                draw,
                (970, y + 43),
                headline["summary"],
                fonts["small"],
                muted,
                max_width=850,
                max_lines=1
            )

            y += 85

    # Market watch

    watch_y = min(max(y + 16, 850), 1150)

    draw.rounded_rectangle(
        (70, watch_y, 1010, watch_y + 76),
        radius=18,
        fill=(19, 48, 65),
        outline=(43, 106, 118),
        width=1
    )

    draw_rtl(
        draw,
        (970, watch_y + 7),
        "ما يستحق المتابعة",
        fonts["body_bold"],
        cyan
    )

    draw_rtl(
        draw,
        (970, watch_y + 42),
        data["overall_watch"],
        fonts["small"],
        white,
        max_width=850,
        max_lines=1
    )

    # Footer

    draw.line(
        (70, 1244, 1010, 1244),
        fill=(45, 68, 91),
        width=2
    )

    draw.text(
        (540, 1260),
        "FX VOLUME TRADE  •  SMART NEWS, CLEAR ANALYSIS",
        font=fonts["footer"],
        fill=gold,
        anchor="ma"
    )

    draw.text(
        (540, 1290),
        "محتوى إخباري وتحليلي — دون توصيات تداول",
        font=fonts["footer"],
        fill=muted,
        anchor="ma"
    )

    image.save(
        OUTPUT_IMAGE,
        "JPEG",
        quality=94,
        optimize=True
    )

    print(f"Poster created: {OUTPUT_IMAGE}")

    return OUTPUT_IMAGE


# ==================================================
# TELEGRAM CAPTION
# ==================================================

def build_caption(data, now):

    caption = (

        "🚀 <b>FX VOLUME TRADE | النشرة الصباحية</b>\n"

        f"📅 {now.strftime('%Y-%m-%d')} • بتوقيت بيروت\n\n"

        f"{html.escape(data.get('caption', 'أهم مواعيد الأسواق اليوم.'))}\n\n"

        "🌍 Forex | Gold | Indices\n\n"

        "⚠️ محتوى إخباري وتحليلي، وليس توصية تداول."

    )

    return caption[:950]


# ==================================================
# TELEGRAM PHOTO DELIVERY
# ==================================================

def send_telegram_photo(path, caption):

    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:

        raise RuntimeError(
            "Missing Telegram bot token or chat ID."
        )

    if not os.path.exists(path):
        raise RuntimeError(
            f"Image file does not exist: {path}"
        )

    boundary = (
        "----FXVolumeTradeBoundary"
        + str(int(time.time()))
    )

    body = bytearray()

    def add_field(name, value):

        body.extend(
            f"--{boundary}\r\n".encode()
        )

        body.extend(
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
        )

        body.extend(
            str(value).encode("utf-8")
        )

        body.extend(b"\r\n")

    add_field("chat_id", TELEGRAM_CHAT_ID)
    add_field("caption", caption)
    add_field("parse_mode", "HTML")

    with open(path, "rb") as photo:
        photo_bytes = photo.read()

    body.extend(
        f"--{boundary}\r\n".encode()
    )

    body.extend(
        b'Content-Disposition: form-data; name="photo"; filename="fx_morning.jpg"\r\n'
    )

    body.extend(
        b"Content-Type: image/jpeg\r\n\r\n"
    )

    body.extend(photo_bytes)
    body.extend(b"\r\n")

    body.extend(
        f"--{boundary}--\r\n".encode()
    )

    request = urllib.request.Request(

        f"{TELEGRAM_URL}/sendPhoto",

        data=bytes(body),

        headers={
            "Content-Type":
            f"multipart/form-data; boundary={boundary}"
        },

        method="POST"
    )

    try:

        with urllib.request.urlopen(
            request,
            timeout=60
        ) as response:

            result = json.loads(
                response.read().decode("utf-8")
            )

    except urllib.error.HTTPError as error:

        details = error.read().decode(
            "utf-8",
            errors="replace"
        )

        raise RuntimeError(
            f"Telegram error {error.code}: {details[:1500]}"
        )

    if not result.get("ok"):

        raise RuntimeError(
            f"Telegram rejected photo: {result}"
        )

    print(
        "Morning briefing photo delivered to Telegram."
    )


# ==================================================
# MAIN
# ==================================================

def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--force",
        action="store_true",
        help="Run outside scheduled Beirut time."
    )

    args = parser.parse_args()

    now = datetime.now(BEIRUT)

    # Scheduled execution window

    if not args.force and now.hour != 7:

        print(
            f"Skipping schedule. Beirut time: {now:%H:%M}"
        )

        return

    if not OPENAI_API_KEY:
        raise RuntimeError("Missing OPENAI_API_KEY.")

    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        raise RuntimeError(
            "Missing Telegram secrets."
        )

    print(
        f"Preparing morning briefing for {now:%Y-%m-%d}"
    )

    print(f"Repository directory: {BASE_DIR}")
    print(f"Logo available: {os.path.exists(LOGO_PATH)}")

    # 1. Research

    briefing = research_briefing(now)

    # 2. Design poster

    image_path = draw_poster(
        briefing,
        now
    )

    # 3. Build caption

    caption = build_caption(
        briefing,
        now
    )

    # 4. Send to Telegram

    send_telegram_photo(
        image_path,
        caption
    )

    print(
        "Morning briefing delivered. "
        f"Events: {len(briefing['events'])}; "
        f"Headlines: {len(briefing['overnight_headlines'])}."
    )


if __name__ == "__main__":
    main()
