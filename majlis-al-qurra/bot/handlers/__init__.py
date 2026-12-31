"""تجميع جميع مسارات البوت بالترتيب الصحيح."""
from aiogram import Router

from bot.handlers import (
    account,
    ads,
    adhkar,
    assistant,
    community,
    exams,
    extras,
    fallback,
    group_admin,
    favorites,
    hadith,
    haram,
    library,
    mahafil,
    muadh,
    mushaf,
    prayer,
    quran,
    radio,
    research,
    start,
    tasbih,
)
from bot.handlers.admin import build_admin_router


def build_root_router() -> Router:
    root = Router(name="root")
    root.include_router(start.router)
    root.include_router(ads.router)
    root.include_router(account.router)
    root.include_router(quran.router)
    root.include_router(mahafil.router)
    root.include_router(muadh.router)
    root.include_router(mushaf.router)
    root.include_router(radio.router)
    root.include_router(adhkar.router)
    root.include_router(hadith.router)
    root.include_router(haram.router)
    root.include_router(prayer.router)
    root.include_router(tasbih.router)
    root.include_router(library.router)
    root.include_router(research.router)
    root.include_router(community.router)
    root.include_router(favorites.router)
    root.include_router(extras.router)
    # الامتحانات قبل المساعد: طلب الامتحان يُنفَّذ بلا ذكاء اصطناعي
    root.include_router(exams.router)
    root.include_router(assistant.router)
    root.include_router(build_admin_router())
    root.include_router(group_admin.router)
    root.include_router(fallback.router)
    return root
