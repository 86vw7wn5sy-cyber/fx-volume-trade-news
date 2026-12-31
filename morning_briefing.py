import os
import re
import json
import time
import html
import unicodedata
import argparse
import urllib.request
import urllib.error
from datetime import datetime
from zoneinfo import ZoneInfo

import arabic_reshaper
from bidi.algorithm import get_display
from PIL import Image, ImageDraw, ImageFont

# =========================================================
# FX VOLUME TRADE - MORNING BRIEFING
# Logo: fx_volume_trade_logo.png (same folder as this file)
# =========================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BEIRUT = ZoneInfo("Asia/Beirut")

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

OPENAI_URL = "https://api.openai.com/v1/responses"
TELEGRAM_URL = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"

OUTPUT_IMAGE = os.path.join(BASE_DIR, "fx_volume_trade_morning.jpg")
LOGO_PATH = os.path.join(BASE_DIR, "fx_volume_trade_logo.png")

MONTHS_AR = [
    "", "يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
    "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"
]
WEEKDAYS_AR = [
    "الاثنين", "الثلاثاء", "الأربعاء", "الخميس",
    "الجمعة", "السبت", "الأحد"
]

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
أعد موجزاً دقيقاً عن الأحداث المجدولة والأخبار الليلية المؤثرة في
الفوركس والذهب XAUUSD والمؤشرات الرئيسية.

قواعد إلزامية:
- ابحث عن تاريخ اليوم المحدد فقط، ولا تخلط أحداث أيام أخرى.
- أعط الأولوية للمصادر الرسمية: البنوك المركزية والجهات الحكومية.
- لا تدرج إلا الأحداث المجدولة فعلاً في ذلك التاريخ.
- حوّل الأوقات إلى توقيت بيروت Asia/Beirut.
- إذا لم يُعلن الوقت رسمياً فاكتب "غير معلن".
- لا تخمّن أوقاتاً أو نتائج أو توقعات.
- لا تضف Actual أو Forecast أو Previous.
- اختر أهم 3 أحداث مجدولة على الأكثر وخبرين ليليين على الأكثر.
- إذا لم توجد أحداث مؤكدة اجعل events فارغة و no_major_releases=true.
- لا تخترع اتجاه السوق أو مستويات سعرية أو توصيات شراء وبيع.
- اكتب بالعربية الفصحى وبجمل قصيرة واضحة.
- قيّم أهمية الحدث: مرتفع أو متوسط أو منخفض.
- أعد JSON مطابقاً للمخطط فقط.
"""


# ------------------------- HTTP / OPENAI -------------------------

def request_json(url, payload, headers, timeout=150):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url, data=body, headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        details = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {error.code}: {details[:1800]}")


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


# ------------------------- DATA CLEANING -------------------------

def clean_plain(value):
    value = str(value or "")
    value = re.sub(r"https?://\S+", "", value)
    value = re.sub(r"\[[0-9]+\]", "", value)
    value = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069]", "", value)

    # Keep readable Arabic/Latin letters, marks, numbers and punctuation.
    # Remove emoji and unsupported symbols that render as square boxes.
    allowed_symbols = set("$€£¥%+−=/|°")
    cleaned = []
    for char in value:
        category = unicodedata.category(char)
        if category[0] in ("L", "M", "N", "P", "Z") or char in allowed_symbols:
            cleaned.append(char)

    value = "".join(cleaned)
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
    data["overnight_headlines"] = data["overnight_headlines"][:2]

    for event in data["events"]:
        event_time = str(event.get("time_beirut", "")).strip()
        if event_time != "غير معلن" and not re.fullmatch(
            r"(?:[01]\d|2[0-3]):[0-5]\d", event_time
        ):
            event["time_beirut"] = "غير معلن"
        for field in ("country", "title", "reason", "watch"):
            event[field] = clean_plain(event.get(field, ""))[:220]
        if event.get("relevance") not in ("مرتفع", "متوسط", "منخفض"):
            event["relevance"] = "متوسط"

    for headline in data["overnight_headlines"]:
        for field in ("title", "summary", "markets"):
            headline[field] = clean_plain(headline.get(field, ""))[:220]

    for field, limit in (
        ("day_summary", 180), ("overall_watch", 220), ("caption", 500)
    ):
        data[field] = clean_plain(data.get(field, ""))[:limit]

    if not data["events"]:
        data["no_major_releases"] = True
    if not data["day_summary"]:
        data["day_summary"] = (
            "لا توجد إصدارات اقتصادية كبرى مؤكدة اليوم."
            if data.get("no_major_releases")
            else "متابعة أهم المحركات الاقتصادية اليوم."
        )
    if not data["caption"]:
        data["caption"] = "أهم مواعيد الأسواق لهذا اليوم."
    # The watch line must be a complete, useful sentence, never a bare label
    # such as "منخفض" or "متوسط".
    if len(data["overall_watch"].split()) < 5:
        data["overall_watch"] = (
            "راقب صدور البيانات الرسمية وحركة السيولة، "
            "وتجنب الاستنتاج من عناوين غير مؤكدة."
        )


# ------------------------- AI RESEARCH -------------------------

def research_briefing(now):
    if not OPENAI_API_KEY:
        raise RuntimeError("Missing OPENAI_API_KEY.")

    date_text = now.strftime("%Y-%m-%d")
    weekday = WEEKDAYS_AR[now.weekday()]
    user_prompt = f"""
تاريخ النشرة: {date_text}
اليوم: {weekday}
المنطقة الزمنية: Asia/Beirut
وقت إعداد النشرة: {now.strftime('%H:%M')}

ابحث في الويب عن:
1. أهم الإصدارات الاقتصادية لهذا اليوم.
2. اجتماعات وتصريحات البنوك المركزية.
3. الإغلاقات الاستثنائية للأسواق.
4. أهم الأخبار الليلية المؤثرة في Forex وGold وIndices.

تحقق من المصادر الرسمية والمواعيد. لا تستخدم أحداث الغد أو الأيام السابقة.
إذا لم توجد أحداث كبرى مؤكدة: events=[] و no_major_releases=true.
لا تخترع أي معلومات. أعد JSON فقط حسب المخطط.
"""
    payload = {
        "model": OPENAI_MODEL,
        "tools": [{"type": "web_search", "search_context_size": "high"}],
        "input": [
            {
                "role": "system",
                "content": [{"type": "input_text", "text": SYSTEM_PROMPT}]
            },
            {
                "role": "user",
                "content": [{"type": "input_text", "text": user_prompt}]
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
        OPENAI_URL, payload,
        {
            "Authorization": f"Bearer {OPENAI_API_KEY}",
            "Content-Type": "application/json"
        }
    )
    if response.get("status") not in (None, "completed"):
        raise RuntimeError(f"OpenAI status: {response.get('status')}")

    try:
        data = json.loads(extract_output_text(response))
    except json.JSONDecodeError as error:
        raise RuntimeError(f"Invalid JSON from OpenAI: {error}")

    citations = extract_citations(response)
    print(f"Research sources found: {len(citations)}")
    for source in citations[:12]:
        print(f"Source: {source.get('title')} | {source.get('url')}")

    validate_briefing(data)
    return data


# ------------------------- ARABIC TEXT / FONTS -------------------------

def shape(text):
    text = str(text or "")
    try:
        return get_display(arabic_reshaper.reshape(text))
    except Exception:
        return text


def load_fonts():
    regular_candidates = [
        "/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    bold_candidates = [
        "/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]

    regular = next((p for p in regular_candidates if os.path.exists(p)), None)
    bold = next((p for p in bold_candidates if os.path.exists(p)), regular)

    if not regular:
        raise RuntimeError(
            "Arabic font not found. Install fonts-noto-core and fonts-dejavu-core."
        )

    # BASIC is intentional: Arabic is reshaped/bidi-processed above before drawing.
    basic = ImageFont.Layout.BASIC

    def font(path, size):
        return ImageFont.truetype(path, size, layout_engine=basic)

    latin_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"

    return {
        "small": font(regular, 19),
        "body": font(regular, 23),
        "body_bold": font(bold, 25),
        "title": font(bold, 29),
        "section": font(bold, 30),
        "impact": font(bold, 18),
        "time": font(bold, 26),
        "footer": font(regular, 17),
        "latin": font(latin_path if os.path.exists(latin_path) else regular, 15),
    }


# ------------------------- POSTER HELPERS -------------------------

def measured_width(draw, text, font):
    box = draw.textbbox((0, 0), shape(text), font=font)
    return box[2] - box[0]


def wrap_text(draw, text, font, max_width, max_lines=2):
    words = str(text or "").split()
    lines, current = [], ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if not current or measured_width(draw, candidate, font) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)

    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and measured_width(draw, last + "…", font) > max_width:
            last = last.rsplit(" ", 1)[0] if " " in last else last[:-1]
        lines[-1] = last.rstrip() + "…"
    return lines


def draw_rtl(draw, xy, text, font, fill, max_width=None, max_lines=2, spacing=5):
    x, y = xy
    if max_width is None:
        draw.text((x, y), shape(text), font=font, fill=fill, anchor="ra")
        return y + font.size + spacing

    for line in wrap_text(draw, text, font, max_width, max_lines):
        draw.text((x, y), shape(line), font=font, fill=fill, anchor="ra")
        y += font.size + spacing
    return y


def draw_pill(draw, x, y, text, fill, font, text_fill):
    rendered = shape(text)
    box = draw.textbbox((0, 0), rendered, font=font)
    width = box[2] - box[0] + 30
    height = box[3] - box[1] + 18
    draw.rounded_rectangle((x, y, x + width, y + height), radius=16, fill=fill)
    draw.text((x + width / 2, y + 7), rendered, font=font, fill=text_fill, anchor="ma")


def impact_style(level):
    if level == "مرتفع":
        return "أهمية مرتفعة", (112, 44, 53), (255, 224, 224)
    if level == "متوسط":
        return "أهمية متوسطة", (105, 72, 34), (255, 235, 198)
    return "أهمية محدودة", (35, 82, 69), (207, 244, 222)


def draw_logo(image):
    """Draw the uploaded transparent PNG logo centered at the top."""
    if not os.path.isfile(LOGO_PATH):
        print(f"WARNING: Logo file not found: {LOGO_PATH}")
        return False

    try:
        logo = Image.open(LOGO_PATH).convert("RGBA")
        logo.thumbnail((360, 175), Image.Resampling.LANCZOS)
        x = (image.width - logo.width) // 2
        y = 48
        image.alpha_composite(logo, (x, y)) if image.mode == "RGBA" else image.paste(
            logo, (x, y), logo
        )
        print(f"Logo loaded successfully: {LOGO_PATH}")
        return True
    except Exception as error:
        print(f"WARNING: Could not load logo: {error}")
        return False


# ------------------------- POSTER DESIGN -------------------------

def draw_poster(data, now):
    width, height = 1080, 1350
    image = Image.new("RGBA", (width, height), (8, 18, 36, 255))
    draw = ImageDraw.Draw(image)

    # Deep navy vertical gradient.
    for y in range(height):
        t = y / height
        color = (
            int(7 + 5 * t), int(17 + 8 * t), int(34 + 15 * t), 255
        )
        draw.line((0, y, width, y), fill=color)

    fonts = load_fonts()
    gold = (225, 184, 106)
    white = (242, 246, 251)
    muted = (165, 182, 201)
    card = (15, 31, 51)
    cyan = (76, 190, 194)

    # Outer frame and subtle decorative rings.
    draw.ellipse((790, -260, 1320, 270), outline=(29, 58, 83), width=3)
    draw.ellipse((850, -205, 1260, 205), outline=(22, 44, 68), width=2)
    draw.rounded_rectangle(
        (38, 35, 1042, 1315), radius=32,
        outline=(38, 61, 83), width=2
    )

    # Official logo centered at the top.
    logo_ok = draw_logo(image)
    draw = ImageDraw.Draw(image)

    if not logo_ok:
        # Visible fallback brand if the PNG was accidentally moved or renamed.
        draw.text(
            (540, 82), "FX VOLUME TRADE",
            font=ImageFont.truetype(
                "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 42
            ) if os.path.exists("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
            else fonts["section"],
            fill=gold, anchor="mm"
        )

    # The uploaded logo already contains the Forex / Gold / Indices descriptor.
    # Do not print a second line over the artwork.
    date_label = (
        f"{WEEKDAYS_AR[now.weekday()]}، "
        f"{now.day} {MONTHS_AR[now.month]} {now.year}"
    )
    draw_rtl(draw, (1005, 246), date_label, fonts["body"], white)

    # Summary banner.
    draw.rounded_rectangle(
        (70, 290, 1010, 390), radius=20,
        fill=(17, 43, 64), outline=(42, 88, 109), width=2
    )
    draw_rtl(
        draw, (972, 302), "النشرة الصباحية للأسواق",
        fonts["section"], gold
    )
    draw_rtl(
        draw, (972, 348), data["day_summary"],
        fonts["body"], white, max_width=850, max_lines=1
    )

    # Scheduled events.
    y = 418
    draw_rtl(
        draw, (1005, y), "أهم المواعيد المجدولة",
        fonts["section"], white
    )
    y += 52
    events = data["events"][:3]

    if not events:
        draw.rounded_rectangle(
            (70, y, 1010, y + 132), radius=20,
            fill=card, outline=(48, 73, 95), width=2
        )
        draw_rtl(
            draw, (970, y + 25),
            "لا توجد إصدارات اقتصادية كبرى مؤكدة اليوم",
            fonts["title"], gold, max_width=850, max_lines=2
        )
        draw_rtl(
            draw, (970, y + 88),
            "لن نملأ الأجندة بأحداث ثانوية أو غير مؤكدة.",
            fonts["small"], muted, max_width=850, max_lines=1
        )
        y += 150
    else:
        for event in events:
            draw.rounded_rectangle(
                (70, y, 1010, y + 145), radius=20,
                fill=card, outline=(43, 68, 91), width=2
            )
            draw_rtl(
                draw, (970, y + 14), event["title"],
                fonts["title"], white, max_width=760, max_lines=1
            )
            draw_rtl(
                draw, (970, y + 54), event["country"],
                fonts["small"], muted, max_width=750, max_lines=1
            )
            draw.text(
                (95, y + 20), event["time_beirut"],
                font=fonts["time"], fill=gold, anchor="la"
            )
            label, pill_fill, pill_text = impact_style(event["relevance"])
            draw_pill(
                draw, 88, y + 73, label,
                pill_fill, fonts["impact"], pill_text
            )
            draw_rtl(
                draw, (970, y + 105), event["reason"],
                fonts["small"], (205, 218, 230),
                max_width=850, max_lines=1
            )
            y += 158

    # Overnight headlines.
    headlines = data["overnight_headlines"][:2]
    if headlines:
        draw_rtl(
            draw, (1005, y + 8), "أبرز تطورات الليل",
            fonts["section"], white
        )
        y += 57
        for headline in headlines:
            draw.rounded_rectangle(
                (70, y, 1010, y + 76), radius=17,
                fill=(13, 27, 45), outline=(36, 59, 79), width=1
            )
            draw_rtl(
                draw, (970, y + 7), headline["title"],
                fonts["body_bold"], gold, max_width=850, max_lines=1
            )
            draw_rtl(
                draw, (970, y + 42), headline["summary"],
                fonts["small"], muted, max_width=850, max_lines=1
            )
            y += 85

    # Market watch box.
    # Place the watch panel directly after the last populated section.
    # Avoid a large artificial blank area when the calendar/news is quiet.
    watch_y = min(y + 24, 1150)
    draw.rounded_rectangle(
        (70, watch_y, 1010, watch_y + 76), radius=18,
        fill=(19, 48, 65), outline=(43, 106, 118), width=1
    )
    draw_rtl(
        draw, (970, watch_y + 7), "ما يستحق المتابعة",
        fonts["body_bold"], cyan
    )
    draw_rtl(
        draw, (970, watch_y + 42), data["overall_watch"],
        fonts["small"], white, max_width=850, max_lines=1
    )

    # Footer.
    draw.line((70, 1244, 1010, 1244), fill=(45, 68, 91), width=2)
    draw.text(
        (540, 1260),
        "FX VOLUME TRADE  •  SMART NEWS, CLEAR ANALYSIS",
        font=fonts["latin"], fill=gold, anchor="ma"
    )
    draw.text(
        (540, 1290), "محتوى إخباري وتحليلي - دون توصيات تداول",
        font=fonts["footer"], fill=muted, anchor="ma"
    )

    image.convert("RGB").save(
        OUTPUT_IMAGE, "JPEG", quality=94, optimize=True
    )
    print(f"Poster created: {OUTPUT_IMAGE}")
    return OUTPUT_IMAGE


# ------------------------- TELEGRAM -------------------------

def build_caption(data, now):
    caption = (
        "🚀 <b>FX VOLUME TRADE | النشرة الصباحية</b>\n"
        f"📅 {now.strftime('%Y-%m-%d')} • بتوقيت بيروت\n\n"
        f"{html.escape(data.get('caption', 'أهم مواعيد الأسواق اليوم.'))}\n\n"
        "🌍 Forex | Gold | Indices\n"
        "⚠️ محتوى إخباري وتحليلي، وليس توصية تداول."
    )
    return caption[:950]


def send_telegram_photo(path, caption):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID.")

    boundary = "----FXVolumeTradeBoundary" + str(int(time.time()))
    body = bytearray()

    def add_field(name, value):
        body.extend(f"--{boundary}\r\n".encode())
        body.extend(
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
        )
        body.extend(str(value).encode("utf-8"))
        body.extend(b"\r\n")

    add_field("chat_id", TELEGRAM_CHAT_ID)
    add_field("caption", caption)
    add_field("parse_mode", "HTML")

    with open(path, "rb") as photo:
        photo_bytes = photo.read()

    body.extend(f"--{boundary}\r\n".encode())
    body.extend(
        b'Content-Disposition: form-data; name="photo"; filename="fx_morning.jpg"\r\n'
    )
    body.extend(b"Content-Type: image/jpeg\r\n\r\n")
    body.extend(photo_bytes)
    body.extend(b"\r\n")
    body.extend(f"--{boundary}--\r\n".encode())

    request = urllib.request.Request(
        f"{TELEGRAM_URL}/sendPhoto",
        data=bytes(body),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST"
    )

    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        details = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Telegram error {error.code}: {details[:1500]}")

    if not result.get("ok"):
        raise RuntimeError(f"Telegram rejected photo: {result}")
    print("Morning briefing photo delivered to Telegram.")


# ------------------------- MAIN -------------------------

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--force", action="store_true",
        help="Run outside scheduled Beirut time."
    )
    args = parser.parse_args()
    now = datetime.now(BEIRUT)

    # Scheduled execution window: 07:00 Beirut time.
    if not args.force and now.hour != 7:
        print(f"Skipping schedule. Beirut time: {now:%H:%M}")
        return

    if not OPENAI_API_KEY:
        raise RuntimeError("Missing OPENAI_API_KEY.")
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID.")

    if not os.path.isfile(LOGO_PATH):
        print(
            "WARNING: Logo is not in the script folder. "
            f"Expected file: {LOGO_PATH}"
        )

    print(f"Preparing morning briefing for {now:%Y-%m-%d}")

    briefing = research_briefing(now)
    image_path = draw_poster(briefing, now)
    caption = build_caption(briefing, now)
    send_telegram_photo(image_path, caption)

    print(
        "Morning briefing delivered. "
        f"Events: {len(briefing['events'])}; "
        f"Headlines: {len(briefing['overnight_headlines'])}."
    )


if __name__ == "__main__":
    main()