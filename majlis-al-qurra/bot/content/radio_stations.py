"""محطات إذاعة القرآن الكريم — روابط بث مباشر جرى التحقق منها بتاريخ 2026-12-23.

كل رابط هنا أُختبر من الخارج: يستجيب بـ 200/206 أو إعادة توجيه إلى بث، ونوع المحتوى
audio/mpeg، ويستمر في الإرسال بلا نهاية (بث حي وليس ملفًا قصيرًا).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RadioStation:
    """محطة إذاعية واحدة."""

    key: str
    name: str
    subtitle: str
    region: str
    url: str


STATIONS: tuple[RadioStation, ...] = (
    RadioStation(
        key="cairo",
        name="إذاعة القرآن الكريم من القاهرة",
        subtitle="الإذاعة المصرية — تلاوات وبرامج قرآنية على مدار الساعة",
        region="مصر",
        url="https://stream.radiojar.com/8s5u5tpdtwzuv",
    ),
    RadioStation(
        key="makkah",
        name="إذاعة القرآن الكريم من مكة المكرمة",
        subtitle="الإذاعة السعودية — تلاوات من الحرم المكي وبرامج دينية",
        region="السعودية",
        url="https://stream.radiojar.com/4wqre23fytzuv",
    ),
    RadioStation(
        key="tartil",
        name="إذاعة ترتيل",
        subtitle="تلاوات مرتّلة متواصلة بجودة عالية",
        region="السعودية",
        url="https://radio.trtel.vip/",
    ),
    RadioStation(
        key="algeria",
        name="إذاعة القرآن الكريم — الجزائر",
        subtitle="الإذاعة الجزائرية — تلاوات وقراءات على مدار الساعة",
        region="الجزائر",
        url="https://webradio1.tda.dz:8001/Coran_64K.mp3",
    ),
    RadioStation(
        key="tarateel",
        name="تراتيل — تلاوات متجددة",
        subtitle="بث متواصل لتلاوات مختارة من أرشيف mp3quran",
        region="قراء متعددون",
        url="https://qurango.net/radio/tarateel",
    ),
)

STATION_BY_KEY: dict[str, RadioStation] = {station.key: station for station in STATIONS}
