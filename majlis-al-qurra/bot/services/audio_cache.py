"""ذاكرة معرّفات ملفات التلاوات في تيليجرام.

أول إرسال لتلاوة كبيرة يمرّ بـ ffmpeg ثم رفع عشرات الميجابايت. تيليجرام يعيد
`file_id` بعد الإرسال، وإعادة استخدامه ترسل الملف نفسه في لحظة بلا ضغط ولا
رفع. المعرّفات تُخزَّن في قاعدة البيانات، فتعمل سواء كانت وحدة التخزين `/data`
مثبتة أم لا، وتبقى بعد إعادة النشر عندما تكون مثبتة.
"""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import SurahAudioCache


def _key(reciter_slug: str, surah_number: int) -> tuple[str, int]:
    return reciter_slug, int(surah_number)


async def get_file_id(
    session: AsyncSession, reciter_slug: str, surah_number: int
) -> str | None:
    """معرّف الملف المحفوظ لهذه التلاوة، أو None إن لم تُرسل بعد."""
    row = await session.get(SurahAudioCache, _key(reciter_slug, surah_number))
    return row.file_id if row is not None else None


async def save_file_id(
    session: AsyncSession,
    reciter_slug: str,
    surah_number: int,
    file_id: str,
    size_bytes: int | None = None,
) -> None:
    """يحفظ معرّف الملف الذي أعاده تيليجرام بعد إرسال ناجح."""
    if not file_id:
        return
    row = await session.get(SurahAudioCache, _key(reciter_slug, surah_number))
    if row is None:
        session.add(
            SurahAudioCache(
                reciter_slug=reciter_slug,
                surah_number=int(surah_number),
                file_id=file_id,
                size_bytes=size_bytes,
            )
        )
    else:
        row.file_id = file_id
        if size_bytes is not None:
            row.size_bytes = size_bytes
    await session.flush()


async def forget_file_id(
    session: AsyncSession, reciter_slug: str, surah_number: int
) -> None:
    """يحذف معرّفًا لم يعد صالحًا عند تيليجرام."""
    row = await session.get(SurahAudioCache, _key(reciter_slug, surah_number))
    if row is not None:
        await session.delete(row)
        await session.flush()
