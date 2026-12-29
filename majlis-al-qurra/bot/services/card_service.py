"""توليد بطاقة آية قرآنية كصورة PNG باستخدام Pillow وتشكيل عربي."""
from __future__ import annotations

import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, features

ASSETS_DIR = Path(__file__).resolve().parents[2] / "assets"
FONT_PATH = ASSETS_DIR / "Amiri-Regular.ttf"
FONT_FALLBACK = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")

SIZE = 1080


class CardError(Exception):
    pass


HAS_RAQM = bool(features.check("raqm"))


def _shape(text: str) -> str:
    """Pillow المزود بـ libraqm يشكّل العربية ويرتبها بنفسه؛ وإلا نستخدم reshaper+bidi."""
    if HAS_RAQM:
        return text
    import arabic_reshaper
    from bidi.algorithm import get_display

    return get_display(arabic_reshaper.reshape(text))


def _font_path() -> Path:
    if FONT_PATH.exists():
        return FONT_PATH
    if FONT_FALLBACK.exists():
        return FONT_FALLBACK
    raise CardError("لا يتوفر خط عربي لتوليد الصورة.")


def _wrap(text: str, font: ImageFont.FreeTypeFont, max_width: int, draw: ImageDraw.ImageDraw) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        width = draw.textlength(_shape(candidate), font=font)
        if width <= max_width or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def render_ayah_card(surah_name: str, surah_number: int, ayah_number: int, text: str) -> str:
    """ينشئ صورة للآية ويعيد مسار الملف المؤقت (PNG)."""
    try:
        import arabic_reshaper  # noqa: F401
        from bidi.algorithm import get_display  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        raise CardError("مكتبة تشكيل الحروف العربية غير مثبتة.") from exc

    font_path = _font_path()
    img = Image.new("RGB", (SIZE, SIZE), (8, 28, 32))
    draw = ImageDraw.Draw(img)

    # خلفية متدرجة من الأخضر الداكن إلى الكحلي
    for y in range(SIZE):
        t = y / SIZE
        r = int(8 + 6 * t)
        g = int(46 - 24 * t)
        b = int(44 - 14 * t)
        draw.line([(0, y), (SIZE, y)], fill=(r, g, b))

    # إطار ذهبي وزخارف دائرية
    gold = (212, 175, 55)
    draw.rounded_rectangle([38, 38, SIZE - 38, SIZE - 38], radius=40, outline=gold, width=5)
    draw.rounded_rectangle([58, 58, SIZE - 58, SIZE - 58], radius=28, outline=(120, 98, 34), width=2)
    draw.ellipse([SIZE // 2 - 420, 90, SIZE // 2 + 420, 150], fill=(16, 62, 55))

    verse = text.strip() if text else ""
    # تحديد حجم الخط تلقائيًا حتى تتسع الآية
    chosen_font = None
    chosen_lines: list[str] = []
    max_text_width = 900
    max_text_height = 640
    for size in (62, 56, 50, 44, 40, 36, 32, 28):
        font = ImageFont.truetype(str(font_path), size)
        lines = _wrap(verse, font, max_text_width, draw)
        line_height = int(size * 1.55)
        if len(lines) * line_height <= max_text_height:
            chosen_font = font
            chosen_lines = lines
            break
    if chosen_font is None:
        chosen_font = ImageFont.truetype(str(font_path), 26)
        chosen_lines = _wrap(verse, chosen_font, max_text_width, draw)

    line_height = int(chosen_font.size * 1.55)
    total_height = len(chosen_lines) * line_height
    y = max(200, (SIZE - total_height) // 2 - 20)
    for line in chosen_lines:
        draw.text((SIZE // 2, y + line_height // 2), _shape(line), font=chosen_font, fill=(250, 246, 232), anchor="mm")
        y += line_height

    # فاصل زخرفي
    sep_y = min(SIZE - 210, y + 24)
    draw.line([(SIZE // 2 - 180, sep_y), (SIZE // 2 + 180, sep_y)], fill=gold, width=2)
    draw.ellipse([SIZE // 2 - 7, sep_y - 7, SIZE // 2 + 7, sep_y + 7], fill=gold)

    ref_font = ImageFont.truetype(str(font_path), 40)
    ref = f"سورة {surah_name} — الآية {ayah_number}"
    draw.text((SIZE // 2, sep_y + 58), _shape(ref), font=ref_font, fill=gold, anchor="mm")

    foot_font = ImageFont.truetype(str(font_path), 30)
    draw.text((SIZE // 2, SIZE - 100), _shape("مجلس القراء | Majlis Al-Qurra"), font=foot_font, fill=(178, 190, 184), anchor="mm")

    fd, path = tempfile.mkstemp(prefix="ayah_card_", suffix=".png")
    import os

    os.close(fd)
    img.save(path, format="PNG")
    return path


CERT_SIZE = (1080, 760)


def render_certificate(title: str, name: str, lines: list[str], footer: str) -> str:
    """شهادة إنجاز كصورة PNG بنفس هوية بطاقة الآية، وتعيد مسار ملف مؤقت."""
    try:
        import arabic_reshaper  # noqa: F401
        from bidi.algorithm import get_display  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        raise CardError("مكتبة تشكيل الحروف العربية غير مثبتة.") from exc

    font_path = _font_path()
    width, height = CERT_SIZE
    img = Image.new("RGB", CERT_SIZE, (8, 28, 32))
    draw = ImageDraw.Draw(img)
    for y in range(height):
        t = y / height
        draw.line(
            [(0, y), (width, y)],
            fill=(int(8 + 6 * t), int(46 - 24 * t), int(44 - 14 * t)),
        )

    gold = (212, 175, 55)
    draw.rounded_rectangle([28, 28, width - 28, height - 28], radius=32, outline=gold, width=4)
    draw.rounded_rectangle([44, 44, width - 44, height - 44], radius=26, outline=(120, 100, 40), width=2)

    title_font = ImageFont.truetype(str(font_path), 54)
    name_font = ImageFont.truetype(str(font_path), 68)
    line_font = ImageFont.truetype(str(font_path), 34)
    foot_font = ImageFont.truetype(str(font_path), 26)

    draw.text((width // 2, 140), _shape(title), font=title_font, fill=gold, anchor="mm")
    draw.text((width // 2, 260), _shape(name), font=name_font, fill=(255, 255, 255), anchor="mm")
    draw.line([(width // 2 - 220, 320), (width // 2 + 220, 320)], fill=gold, width=3)

    y = 390
    for line in lines[:6]:
        draw.text((width // 2, y), _shape(line), font=line_font, fill=(226, 232, 230), anchor="mm")
        y += 58
    draw.text((width // 2, height - 90), _shape(footer), font=foot_font, fill=(200, 200, 200), anchor="mm")

    handle = tempfile.NamedTemporaryFile(delete=False, suffix=".png")
    handle.close()
    img.save(handle.name, "PNG")
    return handle.name
