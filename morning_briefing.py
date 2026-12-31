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
- يجب استخدام بحث الويب فعلياً قبل كتابة النشرة، وإرفاق استشهادات ويب بالمعلومات المنشورة.
- لا تدرج أي موعد أو خبر إلا إذا كان مدعوماً بمصدر واضح يمكن التحقق منه.
- أعط الأولوية للمصادر الأولية الرسمية، مثل Federal Reserve وECB وBLS وBEA والبنوك المركزية والهيئات الإحصائية الحكومية.
- للأخبار الليلية، استخدم بيانات رسمية أو مؤسسات إخبارية موثوقة، ولا تعتمد على منشورات مجهولة.
- لا تعلن عطلة سوق أو إغلاق بورصة إلا بناءً على إعلان رسمي من الجهة المسؤولة.
- إذا لم تجد مصدراً موثوقاً لخبر، احذفه ولا تستنتجه.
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
    """Read current flat Responses API citations and legacy nested citations."""
    citations = []
    for item in response.get("output", []):
        if item.get("type") != "message":
            continue
        for part in item.get("content", []):
            for annotation in part.get("annotations", []):
                if annotation.get("type") != "url_citation":
                    continue

                # Current Responses API shape: url/title are on the annotation.
                # Older responses may wrap these fields in url_citation.
                info = annotation.get("url_citation") or annotation
                url = info.get("url") or annotation.get("url")
                title = info.get("title") or annotation.get("title", "")

                if url:
                    citations.append({
                        "title": title,
                        "url": url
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

أجرِ بحث ويب فعلياً، ولا تعتمد على المعرفة السابقة وحدها.
استخدم المصادر الرسمية أولاً، وأرفق استشهادات ويب مباشرة لكل معلومة أساسية.
تحقق من المصادر الرسمية والمواعيد. لا تستخدم أحداث الغد أو الأيام السابقة.
إذا لم تجد أخباراً أو مواعيد مؤكدة بمصادر قابلة للتحقق، اجعل القوائم فارغة ولا تخمّن.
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
    unique_citations = []
    seen_urls = set()
    for source in citations:
        url = str(source.get("url", "")).strip()
        if url.startswith("https://") and url not in seen_urls:
            seen_urls.add(url)
            unique_citations.append({
                "title": clean_plain(source.get("title", ""))[:90],
                "url": url
            })

    if not unique_citations:
        raise RuntimeError(
            "No verifiable web citations were returned; refusing to publish an unverified briefing."
        )

    print(f"Research sources verified: {len(unique_citations)}")
    for source in unique_citations[:12]:
        print(f"Source: {source.get('title')} | {source.get('url')}")

    validate_briefing(data)
    data["sources"] = unique_citations[:5]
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
    """Render the daily data in the new FX VOLUME TRADE visual identity."""
    width, height = 1080, 1350
    image = Image.new("RGB", (width, height), (5, 15, 30))
    draw = ImageDraw.Draw(image)

    # Deep navy gradient.
    for y in range(height):
        t = y / height
        color = (
            int(4 + 4 * t),
            int(13 + 8 * t),
            int(28 + 14 * t)
        )
        draw.line((0, y, width, y), fill=color)

    fonts = load_fonts()
    gold = (235, 190, 100)
    white = (244, 248, 252)
    muted = (171, 190, 207)
    cyan = (38, 190, 225)
    panel = (7, 27, 46)
    panel_alt = (9, 35, 56)

    # Outer frame.
    draw.rounded_rectangle(
        (28, 24, 1052, 1326),
        radius=34,
        outline=(24, 92, 128),
        width=2
    )

    # Dotted world map in the upper-left corner.
    def inside_polygon(px, py, polygon):
        inside = False
        j = len(polygon) - 1
        for i in range(len(polygon)):
            xi, yi = polygon[i]
            xj, yj = polygon[j]
            crosses = ((yi > py) != (yj > py)) and (
                px < (xj - xi) * (py - yi) / ((yj - yi) or 1) + xi
            )
            if crosses:
                inside = not inside
            j = i
        return inside

    continents = [
        [(18, 46), (42, 22), (82, 18), (118, 38), (135, 64),
         (116, 91), (88, 88), (69, 108), (40, 91), (22, 70)],
        [(91, 111), (117, 124), (120, 154), (105, 190),
         (91, 211), (78, 174), (80, 143)],
        [(170, 42), (195, 28), (222, 42), (232, 63),
         (214, 82), (188, 77), (174, 60)],
        [(229, 36), (270, 28), (310, 47), (329, 72),
         (309, 93), (278, 85), (255, 67), (237, 59)]
    ]
    for polygon in continents:
        min_x = min(p[0] for p in polygon)
        max_x = max(p[0] for p in polygon)
        min_y = min(p[1] for p in polygon)
        max_y = max(p[1] for p in polygon)
        for py in range(min_y, max_y, 10):
            for px in range(min_x, max_x, 10):
                if inside_polygon(px, py, polygon):
                    draw.ellipse(
                        (px, py, px + 3, py + 3),
                        fill=(19, 76, 112)
                    )

    # Decorative candlesticks on both sides of the logo.
    def draw_candles(start_x, base_y, heights, step=22, body_w=8):
        for i, candle_h in enumerate(heights):
            x = start_x + i * step
            top = base_y - candle_h
            body_bottom = top + max(12, candle_h // 3)
            color = (20, 174, 211) if i % 2 == 0 else (28, 107, 145)
            draw.line(
                (x, top - 16, x, body_bottom + 17),
                fill=(27, 145, 183),
                width=2
            )
            draw.rounded_rectangle(
                (x - body_w // 2, top, x + body_w // 2, body_bottom),
                radius=2,
                fill=color
            )

    draw_candles(18, 226, [42, 70, 58, 92, 78, 116, 98], 22, 9)
    draw_candles(870, 226, [58, 84, 72, 110, 95, 136, 118, 151], 23, 9)

    # Stylized bull/bear silhouettes on the upper-right side.
    draw.line(
        [(805, 150), (824, 119), (856, 108), (885, 119),
         (910, 109), (931, 124), (925, 153), (901, 166),
         (868, 163), (845, 174), (820, 164), (805, 150)],
        fill=(18, 119, 165),
        width=3,
        joint="curve"
    )
    draw.line((824, 121, 812, 101), fill=(28, 164, 207), width=3)
    draw.line((824, 121, 842, 103), fill=(28, 164, 207), width=3)
    draw.line(
        [(936, 150), (950, 122), (979, 116), (1004, 129),
         (1027, 123), (1040, 145), (1030, 171), (1004, 179),
         (975, 172), (954, 179), (936, 150)],
        fill=(15, 91, 133),
        width=3,
        joint="curve"
    )

    # Main logo. The fallback keeps the brand visible if the uploaded PNG is missing.
    logo_ok = draw_logo(image)
    draw = ImageDraw.Draw(image)
    if not logo_ok:
        draw.text(
            (540, 115),
            "FX VOLUME TRADE",
            font=fonts["section"],
            fill=gold,
            anchor="mm"
        )

    # Date and Beirut timezone.
    draw.rounded_rectangle(
        (60, 236, 1020, 288),
        radius=22,
        fill=(5, 30, 51),
        outline=cyan,
        width=2
    )
    date_label = (
        f"{WEEKDAYS_AR[now.weekday()]}، "
        f"{now.day} {MONTHS_AR[now.month]} {now.year}"
    )
    draw_rtl(
        draw, (980, 247), date_label,
        fonts["body_bold"], white,
        max_width=650, max_lines=1
    )
    offset = now.strftime("%z")
    offset_label = (
        f"BEIRUT  |  UTC{offset[:3]}:{offset[3:]}"
        if len(offset) == 5 else "BEIRUT TIME"
    )
    draw.text(
        (88, 253), offset_label,
        font=fonts["latin"], fill=gold, anchor="la"
    )

    # Morning summary.
    draw.rounded_rectangle(
        (60, 304, 1020, 394),
        radius=22,
        fill=panel_alt,
        outline=(32, 151, 190),
        width=2
    )
    draw.line((86, 307, 994, 307), fill=gold, width=2)
    draw_rtl(
        draw, (975, 315), "النشرة الصباحية للأسواق",
        fonts["section"], gold,
        max_width=820, max_lines=1
    )
    draw_rtl(
        draw, (975, 357), data["day_summary"],
        fonts["body"], white,
        max_width=780, max_lines=1
    )
    # Small sunrise symbol.
    draw.arc((88, 334, 150, 386), 180, 360, fill=gold, width=4)
    draw.line((119, 331, 119, 318), fill=gold, width=3)
    draw.line((91, 340, 81, 331), fill=gold, width=3)
    draw.line((147, 340, 157, 331), fill=gold, width=3)

    # Economic calendar heading.
    draw.rounded_rectangle(
        (625, 407, 1020, 449),
        radius=18,
        fill=(5, 34, 57),
        outline=cyan,
        width=2
    )
    draw_rtl(
        draw, (980, 413), "أهم المواعيد المجدولة",
        fonts["section"], white,
        max_width=330, max_lines=1
    )
    draw.rounded_rectangle(
        (648, 416, 678, 441),
        radius=4,
        outline=gold,
        width=2
    )
    draw.line((648, 423, 678, 423), fill=gold, width=2)
    draw.line((656, 412, 656, 421), fill=gold, width=3)
    draw.line((670, 412, 670, 421), fill=gold, width=3)

    # Scheduled events.
    y = 458
    events = data["events"][:3]
    if not events:
        draw.rounded_rectangle(
            (60, y, 1020, y + 100),
            radius=20,
            fill=panel,
            outline=(30, 116, 153),
            width=2
        )
        draw_rtl(
            draw, (975, y + 22),
            "لا توجد إصدارات اقتصادية كبرى مؤكدة اليوم",
            fonts["title"], gold,
            max_width=760, max_lines=1
        )
        draw_rtl(
            draw, (975, y + 62),
            "لن ندرج أحداثاً ثانوية أو مواعيد لم يتم التحقق منها.",
            fonts["small"], muted,
            max_width=760, max_lines=1
        )
        # Calendar/check symbol.
        draw.rounded_rectangle(
            (105, y + 20, 168, y + 78),
            radius=9,
            outline=cyan,
            width=3
        )
        draw.line((105, y + 36, 168, y + 36), fill=cyan, width=3)
        draw.line((119, y + 15, 119, y + 28), fill=cyan, width=4)
        draw.line((153, y + 15, 153, y + 28), fill=cyan, width=4)
        draw.line(
            [(119, y + 58), (132, y + 68), (154, y + 48)],
            fill=(90, 220, 177),
            width=4
        )
        y += 112
    else:
        for event in events:
            draw.rounded_rectangle(
                (60, y, 1020, y + 88),
                radius=18,
                fill=panel,
                outline=(29, 122, 161),
                width=2
            )
            draw.line((80, y + 2, 1000, y + 2), fill=(158, 126, 68), width=1)

            draw_rtl(
                draw, (975, y + 8), event["title"],
                fonts["title"], white,
                max_width=700, max_lines=1
            )
            draw_rtl(
                draw, (975, y + 38), event["country"],
                fonts["small"], muted,
                max_width=700, max_lines=1
            )
            draw_rtl(
                draw, (975, y + 62), event["reason"],
                fonts["small"], (211, 224, 235),
                max_width=700, max_lines=1
            )
            draw.text(
                (92, y + 12), event["time_beirut"],
                font=fonts["time"], fill=gold, anchor="la"
            )
            label, pill_fill, pill_text = impact_style(event["relevance"])
            draw_pill(
                draw, 82, y + 50, label,
                pill_fill, fonts["impact"], pill_text
            )
            y += 96

    # Verified overnight headlines.
    headlines = data["overnight_headlines"][:2]
    if headlines:
        y += 8
        draw.rounded_rectangle(
            (625, y, 1020, y + 38),
            radius=16,
            fill=(5, 34, 57),
            outline=cyan,
            width=2
        )
        draw_rtl(
            draw, (980, y + 4), "أبرز تطورات الليل",
            fonts["body_bold"], white,
            max_width=330, max_lines=1
        )
        y += 44

        for headline in headlines:
            draw.rounded_rectangle(
                (60, y, 1020, y + 52),
                radius=15,
                fill=(7, 25, 43),
                outline=(25, 89, 122),
                width=1
            )
            draw_rtl(
                draw, (975, y + 4), headline["title"],
                fonts["body_bold"], gold,
                max_width=860, max_lines=1
            )
            draw_rtl(
                draw, (975, y + 29), headline["summary"],
                fonts["small"], muted,
                max_width=860, max_lines=1
            )
            y += 58

    # What to watch: always based on the verified briefing, not a market prediction.
    watch_y = min(y + 12, 920)
    draw.rounded_rectangle(
        (60, watch_y, 1020, watch_y + 84),
        radius=20,
        fill=(8, 42, 59),
        outline=(39, 173, 188),
        width=2
    )
    draw_rtl(
        draw, (975, watch_y + 7), "ما يستحق المتابعة",
        fonts["body_bold"], (91, 218, 211),
        max_width=760, max_lines=1
    )
    draw_rtl(
        draw, (975, watch_y + 40), data["overall_watch"],
        fonts["small"], white,
        max_width=760, max_lines=2, spacing=2
    )
    # Target icon.
    draw.ellipse((91, watch_y + 20, 145, watch_y + 74), outline=gold, width=3)
    draw.ellipse((104, watch_y + 33, 132, watch_y + 61), outline=gold, width=2)
    draw.ellipse((114, watch_y + 43, 122, watch_y + 51), fill=gold)
    draw.line((126, watch_y + 37, 151, watch_y + 13), fill=gold, width=3)

    # Bottom market artwork: candles, gold bars and a globe.
    base_y = 1242
    candle_heights = [34, 52, 43, 75, 61, 94, 83, 110, 96, 122, 105]
    for i, candle_h in enumerate(candle_heights):
        x = 300 + i * 43
        top = base_y - candle_h
        body_bottom = top + max(13, candle_h // 3)
        color = (12, 156, 202) if i % 2 == 0 else (32, 91, 128)
        draw.line((x, top - 16, x, body_bottom + 15), fill=(20, 111, 157), width=2)
        draw.rectangle((x - 6, top, x + 6, body_bottom), fill=color)

    # Gold bars on the lower-left.
    def gold_bar(x, y0, w, h):
        top = [
            (x, y0), (x + w // 2, y0 - 14),
            (x + w, y0), (x + w // 2, y0 + 16)
        ]
        front_left = [
            (x, y0), (x + w // 2, y0 + 16),
            (x + w // 2, y0 + h), (x, y0 + h - 14)
        ]
        front_right = [
            (x + w // 2, y0 + 16), (x + w, y0),
            (x + w, y0 + h - 14), (x + w // 2, y0 + h)
        ]
        draw.polygon(front_left, fill=(133, 91, 28), outline=gold)
        draw.polygon(front_right, fill=(185, 137, 45), outline=gold)
        draw.polygon(top, fill=(239, 197, 91), outline=(255, 226, 145))
        draw.line((x + 12, y0 + 2, x + w // 2, y0 + 12), fill=(255, 229, 153), width=2)

    gold_bar(55, 1170, 118, 55)
    gold_bar(145, 1170, 118, 55)
    gold_bar(100, 1127, 118, 55)

    # Globe on the lower-right.
    globe = (850, 1065, 1040, 1255)
    draw.ellipse(globe, outline=(37, 183, 224), width=3)
    draw.ellipse((895, 1065, 995, 1255), outline=(22, 124, 174), width=2)
    draw.ellipse((920, 1065, 970, 1255), outline=(22, 124, 174), width=2)
    draw.arc((850, 1108, 1040, 1212), 0, 360, fill=(22, 124, 174), width=2)
    draw.arc((850, 1137, 1040, 1183), 0, 360, fill=(22, 124, 174), width=2)

    # Footer.
    draw.line((60, 1282, 1020, 1282), fill=(35, 100, 132), width=2)
    draw.text(
        (540, 1292),
        "FX VOLUME TRADE  •  SMART NEWS, CLEAR ANALYSIS",
        font=fonts["latin"], fill=gold, anchor="ma"
    )
    draw.text(
        (540, 1320),
        "محتوى إخباري وتحليلي موثق — دون توصيات تداول",
        font=fonts["footer"], fill=muted, anchor="ma"
    )

    image.save(
        OUTPUT_IMAGE,
        "JPEG",
        quality=94,
        optimize=True,
        subsampling=0
    )
    print(f"Poster created: {OUTPUT_IMAGE}")
    return OUTPUT_IMAGE


# ------------------------- TELEGRAM -------------------------

# ------------------------- TELEGRAM -------------------------

def build_telegram_message(data, now):
    """Build a text-only, source-linked Telegram briefing."""
    date_label = (
        f"{WEEKDAYS_AR[now.weekday()]}، "
        f"{now.day} {MONTHS_AR[now.month]} {now.year}"
    )

    lines = [
        "<b>FX VOLUME TRADE | موجز الأسواق الصباحي</b>",
        f"📅 {html.escape(date_label)} • توقيت بيروت",
        "",
        html.escape(data.get("day_summary", "")),
        "",
        "<b>أهم المواعيد المجدولة</b>"
    ]

    events = data.get("events", [])[:3]
    if not events:
        lines.append("لا توجد إصدارات اقتصادية كبرى مؤكدة اليوم.")
    else:
        for index, event in enumerate(events, 1):
            title = html.escape(clean_plain(event.get("title", ""))[:130])
            country = html.escape(clean_plain(event.get("country", ""))[:65])
            event_time = html.escape(clean_plain(event.get("time_beirut", "غير معلن")))
            relevance = html.escape(clean_plain(event.get("relevance", "متوسط")))
            reason = html.escape(clean_plain(event.get("reason", ""))[:150])
            watch = html.escape(clean_plain(event.get("watch", ""))[:110])

            lines.extend([
                "",
                f"<b>{index}. {title}</b>",
                f"🕒 {event_time} | {country} | الأهمية: {relevance}",
                reason
            ])
            if watch:
                lines.append(f"المتابعة: {watch}")

    headlines = data.get("overnight_headlines", [])[:2]
    if headlines:
        lines.extend(["", "<b>أبرز تطورات الليل</b>"])
        for headline in headlines:
            title = html.escape(clean_plain(headline.get("title", ""))[:130])
            summary = html.escape(clean_plain(headline.get("summary", ""))[:160])
            markets = html.escape(clean_plain(headline.get("markets", ""))[:90])
            lines.extend(["", f"<b>{title}</b>", summary])
            if markets:
                lines.append(f"الأسواق المعنية: {markets}")

    lines.extend([
        "",
        "<b>ما يستحق المتابعة</b>",
        html.escape(clean_plain(data.get("overall_watch", ""))[:200]),
        "",
        "🌍 Forex | Gold | Indices",
        "⚠️ محتوى إخباري وتحليلي، وليس توصية تداول."
    ])

    source_links = []
    for source in data.get("sources", [])[:3]:
        url = str(source.get("url", "")).strip()
        if not url.startswith("https://"):
            continue
        title = html.escape(clean_plain(source.get("title") or "المصدر")[:55])
        safe_url = html.escape(url, quote=True)
        source_links.append(f'<a href="{safe_url}">{title}</a>')

    if source_links:
        lines.extend(["", "<b>المصادر:</b> " + " | ".join(source_links)])

    message = "\n".join(lines)

    # Telegram message limit is 4096 characters. Keep a safe margin.
    if len(message) > 3900:
        lines = lines[:]
        while len("\n".join(lines)) > 3900 and source_links:
            source_links.pop()
            # Rebuild without the source line, then append remaining links.
            lines = [line for line in lines if not line.startswith("<b>المصادر:</b>")]
            if source_links:
                lines.extend(["", "<b>المصادر:</b> " + " | ".join(source_links)])
        message = "\n".join(lines)

    if len(message) > 4096:
        raise RuntimeError("Text briefing exceeds Telegram's message limit.")

    return message


def send_telegram_message(message):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID.")

    result = request_json(
        f"{TELEGRAM_URL}/sendMessage",
        {
            "chat_id": TELEGRAM_CHAT_ID,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": True
        },
        {"Content-Type": "application/json"},
        timeout=60
    )

    if not result.get("ok"):
        raise RuntimeError(f"Telegram rejected text briefing: {result}")

    print("Text-only morning briefing delivered to Telegram.")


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

    print(f"Preparing text-only morning briefing for {now:%Y-%m-%d}")

    # Research and verify news, then send text only.
    # No poster is generated or sent automatically.
    briefing = research_briefing(now)
    message = build_telegram_message(briefing, now)
    send_telegram_message(message)

    print(
        "Text-only morning briefing delivered. "
        f"Events: {len(briefing['events'])}; "
        f"Headlines: {len(briefing['overnight_headlines'])}; "
        f"Sources: {len(briefing.get('sources', []))}."
    )


if __name__ == "__main__":
    main()