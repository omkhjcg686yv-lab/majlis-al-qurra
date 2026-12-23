"""توليد ملف بحث مدرسي (docx) بالعربية من موضوع يكتبه الطالب.

المحتوى من نموذج الذكاء الاصطناعي الموجود في البوت، والملف يُبنى بـpython-docx
ليبقى قابلًا للتعديل عند الطالب. لا PDF: تشكيل العربية في PDF طريق طويل بلا داعٍ.
"""
from __future__ import annotations

import json
import re
import tempfile
import uuid
from pathlib import Path

import httpx
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

from bot.config.settings import get_settings

RESEARCH_DIR = Path(tempfile.gettempdir()) / "majlis_research"
FONT = "Arial"

DISCLAIMER = (
    "ملاحظة أمانة: هذا ملف مسودة أعده مساعد آلي، والمصادر المذكورة تحتاج منك "
    "التحقق منها بنفسك، وأضف عملك ومراجعتك قبل التسليم."
)

SYSTEM_PROMPT = """أنت كاتب أبحاث مدرسية بالعربية لطلاب الصف الثاني الثانوي في مصر.
تُرجع JSON فقط بلا أي نص خارجه، بهذا الشكل:
{"title": "...", "intro": "...", "sections": [{"heading": "...", "body": "..."}],
 "conclusion": "...", "sources": [{"title": "...", "publisher": "...", "url": "..."}]}

قواعد ملزمة:
- اكتب بلغة عربية فصحى واضحة مناسبة لطالب في السادسة عشرة، بلا حشو.
- المقدمة 80-120 كلمة، و4 إلى 6 عناوين فرعية، كل واحد 100-180 كلمة، والخاتمة 80-120 كلمة.
- اذكر المصادر التي تثق بوجودها فعلًا: كتب مدرسية مصرية معروفة، مراجع عامة، مواقع رسمية.
  لا تخترع أرقام صفحات ولا DOI ولا ISBN، ولا تنسب كتابًا لغير مؤلفه.
- إن لم تكن واثقًا من مصدر فاحذفه؛ قائمة قصيرة صحيحة أفضل من قائمة طويلة مخترعة.
- لا تنسخ نصًا حرفيًا من أي مصدر، واكتب بأسلوبك."""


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


def _clean(value, limit: int = 4000) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


async def generate_content(topic: str, subject: str | None, pages: int) -> dict:
    settings = get_settings()
    if not settings.openai_api_key:
        raise ResearchError("مفتاح الذكاء الاصطناعي غير مضبوط على الخادم حاليًا.")
    user_prompt = (
        f"الموضوع: {topic}\n"
        f"المادة: {subject or 'غير محددة'}\n"
        f"عدد الصفحات التقريبي: {pages}\n"
        "اكتب البحث الآن وأعد JSON فقط."
    )
    payload = {
        "model": settings.openai_model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.5,
        "max_tokens": 2500,
    }
    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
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
    content = (choices[0].get("message") or {}).get("content") or ""
    return normalize(_extract_json(content), topic)


def normalize(data: dict, topic: str) -> dict:
    """ينظّف رد النموذج ويتأكد من وجود كل أقسام الملف."""
    sections = []
    for item in (data.get("sections") or [])[:8]:
        if not isinstance(item, dict):
            continue
        heading = _clean(item.get("heading"), 160)
        body = _clean(item.get("body"), 4000)
        if heading and body:
            sections.append({"heading": heading, "body": body})
    sources = []
    for item in (data.get("sources") or [])[:10]:
        if isinstance(item, str):
            item = {"title": item}
        if not isinstance(item, dict):
            continue
        title = _clean(item.get("title"), 200)
        if not title:
            continue
        sources.append(
            {
                "title": title,
                "publisher": _clean(item.get("publisher"), 120),
                "url": _clean(item.get("url"), 200),
            }
        )
    result = {
        "title": _clean(data.get("title"), 200) or topic,
        "intro": _clean(data.get("intro"), 3000),
        "sections": sections,
        "conclusion": _clean(data.get("conclusion"), 3000),
        "sources": sources,
    }
    if not result["intro"] or not result["sections"] or not result["conclusion"]:
        raise ResearchError("رد المساعد ناقص. أعد المحاولة بموضوع أوضح.")
    return result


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
    """يبني الملف: صفحة عنوان، مقدمة، عناوين فرعية، خاتمة، مصادر، وسطر الأمانة."""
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
    _para(doc, data["intro"])

    for item in data["sections"]:
        _para(doc, item["heading"], size=16, bold=True, space_after=10)
        _para(doc, item["body"])

    _para(doc, "خاتمة", size=16, bold=True, space_after=10)
    _para(doc, data["conclusion"])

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
