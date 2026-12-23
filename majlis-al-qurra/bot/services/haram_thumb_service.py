"""صور مصغّرة لفيديوهات الحرم المكي: تنزيل، تخزين مؤقت، وشبكة معاينات."""
from __future__ import annotations

import asyncio
import hashlib
import io
import os
import tempfile
from pathlib import Path

import httpx
from PIL import Image, ImageDraw, ImageFont, ImageOps

from bot.services.card_service import FONT_FALLBACK, FONT_PATH

CACHE_DIR = Path(__file__).resolve().parents[2] / "data" / "haram_thumbs"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    )
}

CELL_W, CELL_H = 640, 360
COLS, ROWS = 2, 3
HEADER_H = 80
GRID_W = CELL_W * COLS
GRID_H = HEADER_H + CELL_H * ROWS


def _cache_path(url: str) -> Path:
    name = hashlib.sha1(url.encode("utf-8")).hexdigest() + ".jpg"
    return CACHE_DIR / name


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in (FONT_PATH, FONT_FALLBACK):
        if path.exists():
            try:
                return ImageFont.truetype(str(path), size)
            except Exception:  # noqa: BLE001
                continue
    return ImageFont.load_default()


async def fetch_image_bytes(url: str | None) -> bytes | None:
    """يجلب صورة مصغّرة من الرابط مع تخزين مؤقت على القرص."""
    if not url:
        return None
    path = _cache_path(url)
    if path.exists():
        try:
            data = path.read_bytes()
            if data:
                return data
        except OSError:
            pass
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
            resp = await client.get(url, headers=HEADERS)
        if resp.status_code != 200 or not resp.content:
            return None
        # التحقق من أنها صورة فعلًا
        Image.open(io.BytesIO(resp.content)).verify()
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            path.write_bytes(resp.content)
        except OSError:
            pass
        return resp.content
    except Exception:  # noqa: BLE001
        return None


async def get_thumbnail_file(url: str | None) -> str | None:
    """يرجع مسار ملف مؤقت للصورة المصغّرة لعرضها كصورة في تيليجرام."""
    data = await fetch_image_bytes(url)
    if not data:
        return None
    try:
        fd, tmp = tempfile.mkstemp(prefix="haram_thumb_", suffix=".jpg")
        os.close(fd)
        Path(tmp).write_bytes(data)
        return tmp
    except OSError:
        return None


def _placeholder() -> Image.Image:
    img = Image.new("RGB", (CELL_W, CELL_H), (10, 42, 38))
    draw = ImageDraw.Draw(img)
    for y in range(CELL_H):
        t = y / CELL_H
        draw.line(
            [(0, y), (CELL_W, y)],
            fill=(int(10 + 8 * t), int(52 - 22 * t), int(46 - 12 * t)),
        )
    gold = (212, 175, 55)
    cx, cy = CELL_W // 2, CELL_H // 2
    draw.ellipse([cx - 46, cy - 46, cx + 46, cy + 46], fill=(8, 30, 28), outline=gold, width=3)
    draw.polygon([(cx - 12, cy - 20), (cx - 12, cy + 20), (cx + 22, cy)], fill=gold)
    return img


def _cell_image(data: bytes | None) -> Image.Image:
    if not data:
        return _placeholder()
    try:
        img = Image.open(io.BytesIO(data)).convert("RGB")
        return ImageOps.fit(img, (CELL_W, CELL_H), method=Image.Resampling.LANCZOS)
    except Exception:  # noqa: BLE001
        return _placeholder()


def _truncate(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> str:
    text = " ".join((text or "").split())
    if draw.textlength(text, font=font) <= max_width:
        return text
    while len(text) > 4 and draw.textlength(text + "…", font=font) > max_width:
        text = text[:-1]
    return text.rstrip() + "…"


def render_grid(
    items: list[dict],
    page: int,
    pages: int,
    images: list[bytes | None] | None = None,
    header: str | None = None,
) -> str:
    """يرسم شبكة 2×3 من الصور المصغّرة مع أرقام وعناوين، ويعيد مسار PNG مؤقت."""
    canvas = Image.new("RGB", (GRID_W, GRID_H), (7, 22, 26))
    draw = ImageDraw.Draw(canvas)
    gold = (212, 175, 55)

    header_font = _font(36)
    title_font = _font(20)
    num_font = _font(30)
    if header is None:
        header = f"فيديوهات الحرم المكي — صفحة {page + 1} من {pages}"
    draw.text((GRID_W // 2, HEADER_H // 2), header, font=header_font, fill=gold, anchor="mm")
    draw.line([(30, HEADER_H - 6), (GRID_W - 30, HEADER_H - 6)], fill=(120, 98, 34), width=2)

    for i in range(COLS * ROWS):
        col, row = i % COLS, i // COLS
        x0 = col * CELL_W
        y0 = HEADER_H + row * CELL_H
        if i >= len(items):
            # خلية فارغة
            draw.rectangle([x0 + 4, y0 + 4, x0 + CELL_W - 4, y0 + CELL_H - 4], fill=(10, 32, 34))
            continue
        item = items[i]
        data = images[i] if images and i < len(images) else None
        cell = _cell_image(data)
        canvas.paste(cell, (x0, y0))

        # شريط سفلي مع العنوان
        overlay = Image.new("RGBA", (CELL_W, 70), (0, 0, 0, 165))
        canvas.paste(Image.alpha_composite(
            cell.convert("RGBA").crop((0, CELL_H - 70, CELL_W, CELL_H)),
            overlay,
        ).convert("RGB"), (x0, y0 + CELL_H - 70))

        title = _truncate(draw, str(item.get("title", "")), title_font, CELL_W - 90)
        draw.text((x0 + 60, y0 + CELL_H - 36), title, font=title_font, fill=(247, 242, 230), anchor="lm")

        # رقم المقطع في دائرة ذهبية
        cx, cy, r = x0 + 30, y0 + CELL_H - 36, 20
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=gold, outline=(80, 60, 10), width=2)
        draw.text((cx, cy), str(i + 1), font=num_font, fill=(20, 30, 20), anchor="mm")

        # إطار خفيف وأيقونة تشغيل
        draw.rectangle([x0 + 2, y0 + 2, x0 + CELL_W - 3, y0 + CELL_H - 3], outline=(120, 98, 34), width=2)
        px, py = x0 + CELL_W // 2, y0 + CELL_H // 2 - 18
        draw.ellipse([px - 30, py - 30, px + 30, py + 30], fill=(8, 30, 28), outline=gold, width=3)
        draw.polygon([(px - 8, py - 13), (px - 8, py + 13), (px + 14, py)], fill=(250, 246, 232))

    fd, tmp = tempfile.mkstemp(prefix="haram_grid_", suffix=".png")
    os.close(fd)
    canvas.save(tmp, format="PNG")
    return tmp


async def render_grid_async(
    items: list[dict],
    page: int,
    pages: int,
    header: str | None = None,
) -> str:
    """ينزّل الصور بالتوازي ثم يرسم الشبكة."""
    images = await asyncio.gather(*[fetch_image_bytes(it.get("thumb")) for it in items])
    return render_grid(items, page, pages, list(images), header=header)
