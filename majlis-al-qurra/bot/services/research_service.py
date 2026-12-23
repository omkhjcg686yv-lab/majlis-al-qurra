"""توليد ملف بحث مدرسي (docx) بالعربية على مراحل، بحجم حقيقي لا حشو.

لماذا مراحل؟ طلب 25 صفحة من نداء واحد يعطي إما نصًا سطحيًا أو يُقطع. فنبني
الملف كما يُبنى بحث حقيقي: مخطط أولًا (عنوان + أقسام بعدد يتناسب مع الصفحات)،
ثم مقدمة، ثم كل قسم في نداء مستقل بطول مستهدف ونقاط محددة، ثم خاتمة، ثم تجميع.
"""
from __future__ import annotations

import asyncio
import json
import re
import tempfile
import time
import uuid
from pathlib import Path
from typing import Awaitable, Callable

import httpx
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

from bot.config.settings import get_settings

RESEARCH_DIR = Path(tempfile.gettempdir()) / "majlis_research"
FONT = "Arial"
WORDS_PER_PAGE = 250          # صفحة A4 بخط 14 وتباعد 1.5
MIN_PAGES, MAX_PAGES = 1, 25
TOTAL_TIMEOUT = 480.0         # سقف زمني صارم لأي ملف
CALL_TIMEOUT = 90.0

DISCLAIMER = (
    "ملاحظة أمانة: هذا ملف مسودة أعده مساعد آلي، والمصادر المذكورة تحتاج منك "
    "التحقق منها بنفسك، وأضف عملك ومراجعتك قبل التسليم."
)

SYSTEM_PROMPT = """أنت باحث ومحرر عربي تكتب أبحاثًا مدرسية لطلاب الصف الثاني الثانوي في مصر.
معاييرك: مادة حقيقية، لا حشو، لا تكرار، لا جمل عامة فارغة.
ممنوع تمامًا: تكرار الجملة نفسها بصيغ مختلفة، حشو الصفحات بعبارات إنشائية،
أو ادّعاء معلومات بلا أساس. كل فقرة يجب أن تحمل معلومة: تعريف، سبب، نتيجة،
مثال محدد، رقم، أو اسم جهة/كتاب.
لا تخترع أرقام صفحات ولا DOI ولا ISBN، ولا تنسب كتابًا لغير مؤلفه،
ولا تذكر مصدرًا لا تثق بوجوده."""

OUTLINE_PROMPT = """أعد JSON فقط بلا أي نص خارجه:
{"title": "...", "sections": [{"heading": "...", "points": ["...", "..."]}],
 "sources": [{"title": "...", "publisher": "...", "url": "..."}]}

اصنع مخطط بحث حقيقي: العنوان دقيق، وكل قسم عنوانه محدد غير عام، ومعه 3-5 نقاط
محتوى ملموسة (تعريفات، أسباب، أمثلة، أرقام، جهات) تميّزه عن غيره.
اجعل الأقسام متتابعة منطقيًا بلا تداخل. والمصادر 5-8 مصادر حقيقية معروفة
(كتب مدرسية مصرية، مراجع عامة، جهات رسمية) بلا أرقام صفحات."""


class ResearchError(Exception):
    pass


def _extract_json(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            pass
    raise ResearchError("لم يصل رد منظم من المساعد. حاول مرة أخرى.")


def _clean(value, limit: int = 6000) -> str:
    return re.sub(r"[ \t]+", " ", str(value or "")).strip()[:limit]


def words(text: str) -> int:
    return len(re.findall(r"[\w\u0600-\u06FF]+", text or ""))


def clamp_pages(value: int) -> int:
    return max(MIN_PAGES, min(MAX_PAGES, int(value)))


def plan(pages: int) -> dict:
    """خطة الحجم: عدد الأقسام وطول كل جزء يتناسبان مع عدد الصفحات المطلوب."""
    pages = clamp_pages(pages)
    total_words = pages * WORDS_PER_PAGE
    intro_words = min(300, max(110, 90 + pages * 12))
    conclusion_words = min(300, max(110, 90 + pages * 12))
    sections = max(2, min(12, 2 + round(pages * 0.45)))
    per_section = max(140, (total_words - intro_words - conclusion_words) // sections)
    return {
        "pages": pages,
        "total_words": total_words,
        "sections": sections,
        "intro_words": intro_words,
        "conclusion_words": conclusion_words,
        "per_section": per_section,
    }


async def _chat(system: str, user: str, *, max_tokens: int, temperature: float = 0.5) -> str:
    settings = get_settings()
    if not settings.openai_api_key:
        raise ResearchError("مفتاح الذكاء الاصطناعي غير مضبوط على الخادم حاليًا.")
    payload = {
        "model": settings.openai_model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    try:
        async with httpx.AsyncClient(timeout=CALL_TIMEOUT) as client:
            resp = await client.post(
                f"{settings.openai_base_url.rstrip('/')}/chat/completions",
                headers={
                    "Authorization": f"Bearer {settings.openai_api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise ResearchError("تعذّر الوصول إلى المساعد الآن. حاول بعد قليل.") from exc
    choices = data.get("choices") or []
    if not choices:
        raise ResearchError("لم يصل رد من المساعد. حاول مرة أخرى.")
    return ((choices[0].get("message") or {}).get("content") or "").strip()


async def _outline(topic: str, subject: str | None, pages: int, shape: dict) -> dict:
    prompt = (
        f"الموضوع: {topic}\nالمادة: {subject or 'غير محددة'}\n"
        f"المطلوب ملف بحث من {pages} صفحات ({shape['total_words']} كلمة تقريبًا) "
        f"مقسم إلى {shape['sections']} أقسام.\n"
        "أعد المخطط JSON فقط."
    )
    raw = await _chat(SYSTEM_PROMPT + "\n\n" + OUTLINE_PROMPT, prompt, max_tokens=1200)
    data = _extract_json(raw)
    sections = []
    for item in (data.get("sections") or [])[: shape["sections"] + 2]:
        if not isinstance(item, dict):
            continue
        heading = _clean(item.get("heading"), 160)
        points = [
            _clean(point, 200)
            for point in (item.get("points") or [])
            if _clean(point, 200)
        ][:5]
        if heading:
            sections.append({"heading": heading, "points": points})
    if len(sections) < 2:
        raise ResearchError("لم يصل مخطط واضح للبحث. أعد المحاولة بموضوع أدق.")
    sources = []
    for item in (data.get("sources") or [])[:10]:
        if isinstance(item, str):
            item = {"title": item}
        if not isinstance(item, dict):
            continue
        title = _clean(item.get("title"), 200)
        if title:
            sources.append(
                {
                    "title": title,
                    "publisher": _clean(item.get("publisher"), 120),
                    "url": _clean(item.get("url"), 200),
                }
            )
    return {
        "title": _clean(data.get("title"), 200) or topic,
        "sections": sections[: shape["sections"]],
        "sources": sources,
    }


async def _write_part(
    topic: str,
    subject: str | None,
    heading: str,
    points: list[str],
    target_words: int,
    *,
    retry: bool = True,
) -> str:
    prompt = (
        f"الموضوع العام: {topic}\nالمادة: {subject or 'غير محددة'}\n"
        f"اكتب الآن قسمًا عنوانه: «{heading}»\n"
        f"الطول المطلوب: نحو {target_words} كلمة (لا تقل عن {int(target_words * 0.8)}).\n"
    )
    if points:
        prompt += "يجب أن تغطي هذه النقاط بمعلومات ملموسة:\n- " + "\n- ".join(points) + "\n"
    prompt += (
        "اكتب فقرات متصلة بلغة عربية فصحى. لا تكتب عنوان القسم، ولا مقدمات إنشائية، "
        "ولا تكرر فكرة. الحشو والتكرار يُعدّان فشلًا."
    )
    body = _clean(await _chat(SYSTEM_PROMPT, prompt, max_tokens=1800), 6000)
    if retry and words(body) < int(target_words * 0.6):
        # قسم رقيق: نطلب إعادة كتابته بصراحة، مرة واحدة فقط
        body2 = _clean(
            await _chat(
                SYSTEM_PROMPT,
                prompt
                + f"\n\nمحاولتك السابقة كانت {words(body)} كلمة فقط وهذا غير مقبول. "
                "أعد كتابة القسم بمعلومات إضافية حقيقية (تعريفات، أسباب، أمثلة، أرقام، جهات) "
                f"حتى تقترب من {target_words} كلمة بلا حشو.",
                max_tokens=1800,
                temperature=0.6,
            ),
            6000,
        )
        if words(body2) > words(body):
            body = body2
    return body


Progress = Callable[[str, int, int], Awaitable[None]] | None


async def generate(
    topic: str,
    subject: str | None,
    pages: int,
    on_progress: Progress = None,
) -> dict:
    """يولّد البحث كاملًا على مراحل، ويرفع تقدّمًا بعد كل جزء."""
    pages = clamp_pages(pages)
    shape = plan(pages)
    started = time.monotonic()

    def check_time() -> None:
        if time.monotonic() - started > TOTAL_TIMEOUT:
            raise ResearchError("استغرق التجهيز وقتًا أطول من المسموح. أُعيدت نقاطك.")

    outline = await _outline(topic, subject, pages, shape)
    check_time()
    sections = outline["sections"]
    total_steps = len(sections) + 2
    done = 0
    if on_progress:
        await on_progress("المخطط", done, total_steps)

    intro = _clean(
        await _chat(
            SYSTEM_PROMPT,
            f"اكتب مقدمة بحث عن «{outline['title']}» في نحو {shape['intro_words']} كلمة: "
            "تعرّف بالموضوع وأهميته وأسئلته، بلا حشو ولا وعود فارغة.",
            max_tokens=900,
        ),
        4000,
    )
    done += 1
    check_time()
    if on_progress:
        await on_progress("المقدمة", done, total_steps)

    written = []
    for index, item in enumerate(sections, 1):
        body = await _write_part(
            topic, subject, item["heading"], item["points"], shape["per_section"]
        )
        written.append({"heading": item["heading"], "body": body})
        done += 1
        check_time()
        if on_progress:
            await on_progress(f"القسم {index}", done, total_steps)

    conclusion = _clean(
        await _chat(
            SYSTEM_PROMPT,
            f"اكتب خاتمة بحث «{outline['title']}» في نحو {shape['conclusion_words']} كلمة: "
            "أهم النتائج والتوصيات، بلا تكرار لما سبق.",
            max_tokens=900,
        ),
        4000,
    )
    done += 1
    if on_progress:
        await on_progress("الخاتمة", done, total_steps)

    if not intro or not conclusion or not written:
        raise ResearchError("رد المساعد ناقص. أعد المحاولة بموضوع أوضح.")
    return {
        "title": outline["title"],
        "intro": intro,
        "sections": written,
        "conclusion": conclusion,
        "sources": outline["sources"],
        "pages": pages,
    }


# ---------------------------------------------------------------------------
# بناء ملف Word
# ---------------------------------------------------------------------------

def _rtl(paragraph) -> None:
    paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    pPr = paragraph._p.get_or_add_pPr()
    pPr.append(OxmlElement("w:bidi"))
    for run in paragraph.runs:
        rPr = run._element.get_or_add_rPr()
        rPr.append(OxmlElement("w:rtl"))
        rFonts = rPr.find(qn("w:rFonts"))
        if rFonts is None:
            rFonts = OxmlElement("w:rFonts")
            rPr.append(rFonts)
        rFonts.set(qn("w:cs"), FONT)
        rFonts.set(qn("w:ascii"), FONT)
        rFonts.set(qn("w:hAnsi"), FONT)


def _para(doc, text: str, size: int = 14, bold: bool = False, space_after: int = 8):
    paragraph = doc.add_paragraph()
    run = paragraph.add_run(text)
    run.bold = bold
    run.font.size = Pt(size)
    run.font.name = FONT
    paragraph.paragraph_format.space_after = Pt(space_after)
    paragraph.paragraph_format.line_spacing = 1.5
    _rtl(paragraph)
    return paragraph


def build_docx(
    data: dict, student_name: str = "", subject: str | None = None, pages: int = 5
) -> Path:
    """يبني الملف: صفحة عنوان، مقدمة، أقسام، خاتمة، مصادر، وسطر الأمانة."""
    RESEARCH_DIR.mkdir(parents=True, exist_ok=True)
    doc = Document()
    section = doc.sections[0]
    section.left_margin = Cm(2.5)
    section.right_margin = Cm(2.5)
    style = doc.styles["Normal"]
    style.font.name = FONT
    style.font.size = Pt(14)

    _para(doc, data["title"], size=22, bold=True, space_after=18)
    if subject:
        _para(doc, f"المادة: {subject}", size=14)
    _para(doc, f"إعداد الطالب: {student_name or '................................'}", size=14)
    _para(doc, "الصف: الثاني الثانوي", size=14)
    _para(doc, f"عدد الصفحات التقريبي: {pages}", size=14)
    doc.paragraphs[-1].add_run().add_break(WD_BREAK.PAGE)

    _para(doc, "مقدمة", size=16, bold=True, space_after=10)
    for chunk in _paragraphs(data["intro"]):
        _para(doc, chunk)

    for item in data["sections"]:
        _para(doc, item["heading"], size=16, bold=True, space_after=10)
        for chunk in _paragraphs(item["body"]):
            _para(doc, chunk)

    _para(doc, "خاتمة", size=16, bold=True, space_after=10)
    for chunk in _paragraphs(data["conclusion"]):
        _para(doc, chunk)

    _para(doc, "قائمة المصادر", size=16, bold=True, space_after=10)
    if data["sources"]:
        for index, source in enumerate(data["sources"], 1):
            line = f"{index}. {source['title']}"
            if source["publisher"]:
                line += f" — {source['publisher']}"
            if source["url"]:
                line += f" ({source['url']})"
            _para(doc, line, size=13)
    else:
        _para(
            doc,
            "لم يذكر المساعد مصادر موثوقة لهذا الموضوع؛ أضف مصادرك بنفسك.",
            size=13,
        )

    _para(doc, DISCLAIMER, size=11)

    path = RESEARCH_DIR / f"research_{uuid.uuid4().hex}.docx"
    doc.save(path)
    return path


def _paragraphs(text: str) -> list[str]:
    """يقسّم النص إلى فقرات معقولة بدل كتلة واحدة."""
    blocks = [block.strip() for block in re.split(r"\n{1,}", text or "") if block.strip()]
    if len(blocks) == 1:
        blocks = [
            part.strip()
            for part in re.split(r"(?<=[.!؟])\s+", blocks[0])
            if part.strip()
        ]
        merged: list[str] = []
        for part in blocks:
            if merged and len(merged[-1]) < 220:
                merged[-1] = merged[-1] + " " + part
            else:
                merged.append(part)
        blocks = merged
    return blocks or [""]
