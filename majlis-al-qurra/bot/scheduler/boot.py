"""لحظة الإقلاع: لا نُلحق ما فات قبل التشغيل.

إعادة النشر تُفرغ القاعدة، فتجد العوامل الدورية كل تذكيرات اليوم «متأخرة»
فتُرسلها كلها في ثانية واحدة. هذا ليس جدولًا، هذا انفجار. القاعدة هنا:
الفترة التي بدأت قبل الإقلاع تُستهلك بلا إرسال، وما يأتي بعد الإقلاع يُرسل
في وقته.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

BOOT_AT_UTC = datetime.now(timezone.utc)

# سماحية صغيرة: ما بدأ قبل الإقلاع بأقل من خمس دقائق يُعدّ وقته الآن
CATCHUP_GRACE = timedelta(minutes=5)


def slot_is_catchup(slot_start_local: datetime, now_utc: datetime | None = None) -> bool:
    """هل بدأت هذه الفترة قبل إقلاع البوت (أي أنها فاتتنا)؟

    إن كان «الآن» الذي يُحسب عليه قبل الإقلاع نفسه، فنحن نستعرض لحظة سابقة
    (اختبار، أو ساعة متأخرة) ولا معنى للكبح هنا.
    """
    if now_utc is not None and now_utc < BOOT_AT_UTC:
        return False
    boot_local = BOOT_AT_UTC.astimezone(slot_start_local.tzinfo or timezone.utc)
    return slot_start_local < boot_local - CATCHUP_GRACE
