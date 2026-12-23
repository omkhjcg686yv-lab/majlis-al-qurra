"""نقرات الرعاية: تُحسب النقرة ثم يُفتح رابط الراعي في خطوة واحدة."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery
from sqlalchemy.ext.asyncio import AsyncSession

from bot.database.models import Ad
from bot.services import ads_service

router = Router(name="ads")


@router.callback_query(F.data.startswith("ad:go:"))
async def ad_click(callback: CallbackQuery, session: AsyncSession) -> None:
    try:
        ad_id = int(callback.data.split(":")[2])
    except (IndexError, ValueError):
        await callback.answer()
        return
    ad = await session.get(Ad, ad_id)
    if ad is None or not ad.is_active:
        await callback.answer("انتهت هذه الرعاية.", show_alert=True)
        return
    await ads_service.record_click(session, ad, callback.from_user.id)
    if ad.url:
        # يفتح الرابط مباشرة في المتصفح مع تسجيل النقرة
        await callback.answer(url=ad.url)
    else:
        await callback.answer("شكرًا لاهتمامك.")
