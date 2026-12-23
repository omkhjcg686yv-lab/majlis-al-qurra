from bot.services import prayer_service


async def test_fetch_timings_parses_payload(monkeypatch):
    async def fake_get_json(url, *, params=None, **kwargs):
        assert "timingsByCity" in url
        assert params["city"] == "Makkah"
        return {
            "code": 200,
            "data": {
                "timings": {
                    "Fajr": "05:01 (AST)",
                    "Sunrise": "06:22 (AST)",
                    "Dhuhr": "12:18 (AST)",
                    "Asr": "15:27 (AST)",
                    "Maghrib": "18:10 (AST)",
                    "Isha": "19:40 (AST)",
                },
                "date": {
                    "hijri": {"day": "1", "month": {"ar": "رجب"}, "year": "1447"},
                    "gregorian": {"readable": "22 Dec 2026"},
                },
                "meta": {
                    "timezone": "Asia/Riyadh",
                    "latitude": 8.8888888,
                    "longitude": 7.7777777,
                    "method": {"location": {"latitude": 21.4225, "longitude": 39.8262}},
                },
            },
        }

    monkeypatch.setattr(prayer_service, "get_json", fake_get_json)
    prayer_service._cache.clear()
    data = await prayer_service.fetch_timings("Makkah", "SA", method=4, tz="Asia/Riyadh")
    assert data["timings"]["Fajr"] == "05:01"
    assert data["hijri"]["month_ar"] == "رجب"
    assert data["timezone"] == "Asia/Riyadh"
    assert data["latitude"] == 21.4225
    # cache hit must not call network again
    data2 = await prayer_service.fetch_timings("Makkah", "SA", method=4, tz="Asia/Riyadh")
    assert data2 is data


def test_next_prayer_shape():
    timings = {"Fajr": "05:00", "Dhuhr": "12:00", "Asr": "15:00", "Maghrib": "18:00", "Isha": "19:30"}
    result = prayer_service.next_prayer(timings, "Asia/Riyadh")
    assert result is not None
    label, time_str, remaining = result
    assert label in set(prayer_service.PRAYER_LABELS.values())
    assert ":" in time_str
    assert "دقيقة" in remaining


def test_qibla_description_and_distance():
    assert "الشمال" in prayer_service.qibla_description(0)
    assert "الجنوب" in prayer_service.qibla_description(180)
    assert "الشرق" in prayer_service.qibla_description(90)
    d = prayer_service.haversine_km(21.4225, 39.8262, 21.4225, 39.8262)
    assert d == 0
    d2 = prayer_service.haversine_km(24.7136, 46.6753, 21.4225, 39.8262)
    assert 600 < d2 < 900  # Riyadh -> Makkah approx


async def test_geocode_city_picks_matching_country(monkeypatch):
    async def fake_get_json(url, *, params=None, **kwargs):
        assert "geocoding-api.open-meteo.com" in url
        assert params["name"] == "Riyadh"
        return {
            "results": [
                {"name": "Riyadh", "country_code": "US", "country": "United States", "latitude": 1.0, "longitude": 2.0, "timezone": "UTC"},
                {"name": "الرياض", "country_code": "SA", "country": "Saudi Arabia", "latitude": 24.6877, "longitude": 46.7219, "timezone": "Asia/Riyadh"},
            ]
        }

    monkeypatch.setattr(prayer_service, "get_json", fake_get_json)
    geo = await prayer_service.geocode_city("Riyadh", "SA")
    assert geo["latitude"] == 24.6877
    assert geo["longitude"] == 46.7219
    assert geo["timezone"] == "Asia/Riyadh"


async def test_geocode_city_returns_none_on_failure(monkeypatch):
    async def fake_get_json(url, *, params=None, **kwargs):
        raise prayer_service.HttpError("boom")

    monkeypatch.setattr(prayer_service, "get_json", fake_get_json)
    assert await prayer_service.geocode_city("Nowhere") is None
