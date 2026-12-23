"""اختبارات قسم «إذاعة القرآن الكريم» — بيانات المحطات وسلامة روابطها."""
from __future__ import annotations

from bot.content.radio_stations import STATION_BY_KEY, STATIONS


def test_stations_are_defined_and_unique():
    assert len(STATIONS) >= 2
    keys = [s.key for s in STATIONS]
    names = [s.name for s in STATIONS]
    assert len(keys) == len(set(keys))
    assert len(names) == len(set(names))
    assert set(STATION_BY_KEY) == set(keys)


def test_every_station_has_https_url_and_arabic_text():
    for station in STATIONS:
        assert station.url.startswith("https://"), station.key
        assert " " not in station.url, station.key
        assert station.name.strip(), station.key
        assert station.subtitle.strip(), station.key
        assert station.region.strip(), station.key
        # الاسم عربي حتى يظهر مفهومًا في القائمة
        assert any("\u0600" <= ch <= "\u06ff" for ch in station.name), station.key


def test_cairo_and_makkah_are_present():
    """القاهرة ومكة مطلوبتان في القسم."""
    assert "cairo" in STATION_BY_KEY
    assert "makkah" in STATION_BY_KEY
    assert "قاهرة" in STATION_BY_KEY["cairo"].name or "القاهرة" in STATION_BY_KEY["cairo"].name
    assert "مكة" in STATION_BY_KEY["makkah"].name
