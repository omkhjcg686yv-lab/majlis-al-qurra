"""محافل المالك: تنظيف العنوان، الاستيراد بالمرجع، والتكرار."""
from __future__ import annotations

from pathlib import Path

from bot.content.seed_mahafil import (
    MAHAFIL_IMPORT_HINT,
    MAHAFIL_RIWAYA_NOTE,
    mahafil_for,
)
from bot.services import mahafil_service


def test_section_metadata_is_local_only():
    section = mahafil_for("minshawi")
    assert section is not None
    assert "المنشاوي" in section["title"]
    assert "items" not in section
    assert mahafil_for("nobody") is None


def test_module_holds_no_external_source():
    """لا رابط صوتي خارجي في هذا القسم: المصدر الوحيد هو توجيه المالك."""
    source = (Path(__file__).resolve().parents[1] / "bot/content/seed_mahafil.py").read_text(encoding="utf-8")
    assert "http" not in source
    assert "alminshawi" not in source.lower()
    assert MAHAFIL_IMPORT_HINT
    assert "القراءات العشر" in MAHAFIL_RIWAYA_NOTE


def test_reciter_slug_accepts_names_and_ids():
    from bot.content.seed_mahafil import reciter_slug

    assert reciter_slug("الشيخ محمد صديق المنشاوي") == "minshawi"
    assert reciter_slug("الشيخ محمود خليل الحصري") == "husary"
    assert reciter_slug("husary") == "husary"
    assert reciter_slug("محمد صديق المنشاوي") == "minshawi"
    assert reciter_slug("قارئ آخر") is None
    assert reciter_slug(None) is None


async def test_seed_with_two_reciters_keeps_them_apart(session):
    items = [
        {
            "file_unique_id": "M1",
            "file_id": "FM1",
            "title": "سورة البقرة — المنشاوي",
            "section": "radio",
            "surah_number": 2,
            "reciter": "الشيخ محمد صديق المنشاوي",
        },
        {
            "file_unique_id": "H1",
            "file_id": "FH1",
            "title": "سورة البقرة — الحصري",
            "section": "murattal",
            "surah_number": 2,
            "reciter": "الشيخ محمود خليل الحصري",
        },
    ]
    merged = await mahafil_service.merge_seed(session, items)
    assert merged["added"] == 2
    assert await mahafil_service.count_recordings(session, reciter="minshawi") == 1
    assert await mahafil_service.count_recordings(session, reciter="husary") == 1
    assert await mahafil_service.count_recordings(session) == 2
    # نفس السورة عند القارئين: كل قسم يعرض صاحبه فقط
    minshawi = await mahafil_service.list_in(session, reciter="minshawi", section="radio")
    husary = await mahafil_service.list_in(session, reciter="husary", section="murattal")
    assert [row.file_unique_id for row in minshawi] == ["M1"]
    assert [row.file_unique_id for row in husary] == ["H1"]
    # لا يتسرّب الحصري إلى قسم المنشاوي
    assert await mahafil_service.count_in(session, reciter="minshawi", section="murattal") == 0
    assert await mahafil_service.count_in(session, reciter="husary", section="radio") == 0
    assert await mahafil_service.section_counts(session, reciter="husary") == [("murattal", 1)]
    assert await mahafil_service.reciter_counts(session) == [("minshawi", 1), ("husary", 1)]


async def test_surah_index_and_search_are_per_reciter(session):
    items = [
        {"file_unique_id": "M1", "file_id": "FM1", "title": "سورة البقرة", "section": "radio",
         "reciter": "الشيخ محمد صديق المنشاوي"},
        {"file_unique_id": "H1", "file_id": "FH1", "title": "سورة البقرة", "section": "murattal",
         "reciter": "الشيخ محمود خليل الحصري"},
        {"file_unique_id": "H2", "file_id": "FH2", "title": "سورة البقرة", "section": "murattal",
         "reciter": "الشيخ محمود خليل الحصري"},
    ]
    await mahafil_service.merge_seed(session, items)
    stats = await mahafil_service.reindex_surahs(session)
    assert stats["indexed"] == 3
    assert await mahafil_service.count_for_surah(session, 2) == 3
    assert await mahafil_service.count_for_surah(session, 2, reciter="husary") == 2
    assert await mahafil_service.count_for_surah(session, 2, reciter="minshawi") == 1
    husary_rows = await mahafil_service.recordings_for_surah(session, 2, 0, 10, reciter="husary")
    assert {row.file_unique_id for row in husary_rows} == {"H1", "H2"}


async def test_old_single_reciter_seed_still_loads(tmp_path):
    import json

    path = tmp_path / "old.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "reciter": "الشيخ محمد صديق المنشاوي",
                "items": [
                    {"file_unique_id": "OLD1", "file_id": "FOLD", "title": "سورة يس", "section": "radio"}
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    items = mahafil_service.load_seed(path)
    assert len(items) == 1
    assert items[0]["reciter"] == "minshawi"


async def test_default_reciter_round_trips(session):
    assert await mahafil_service.get_default_reciter(session) == "minshawi"
    await mahafil_service.set_default_reciter(session, "husary")
    assert await mahafil_service.get_default_reciter(session) == "husary"


def test_short_mahafil_request_is_a_list_request():
    from bot.handlers.mahafil import is_mahafil_list_request

    for text in ["محافل", "محافل الشيخ", "اعرض محافل الشيخ", "المحافل", "وريني محافل"]:
        assert is_mahafil_list_request(text), text


def test_mahafil_question_goes_to_the_assistant():
    from bot.handlers.mahafil import is_mahafil_list_request

    for text in [
        "كم محفلًا عند المنشاوي؟",
        "ما معنى محافل؟",
        "مين عنده محافل الشيخ",
        "ايه أحسن محافل؟",
        "محافل",
    ]:
        if text == "محافل":
            continue
        assert not is_mahafil_list_request(text), text


def test_long_mahafil_message_is_not_a_list_request():
    from bot.handlers.mahafil import is_mahafil_list_request

    assert not is_mahafil_list_request("محافل الشيخ " + "كلام طويل " * 8)
    assert not is_mahafil_list_request("")
    assert not is_mahafil_list_request("عندك تلاوات؟")


def test_title_from_caption_is_cleaned():
    title = mahafil_service.clean_title(
        "سورة يوسف كاملة | تابعونا على القناة | https://t.me/example @someone"
    )
    assert "سورة يوسف" in title
    assert "تابعونا" not in title
    assert "t.me" not in title
    assert "@" not in title


def test_title_falls_back_to_file_name():
    assert "يوسف" in mahafil_service.clean_title(None, file_name="سورة يوسف.mp3")
    # التسمية اسم البوت وحده لا تصلح عنوانًا
    assert "يوسف" in mahafil_service.clean_title(
        "Al_Minshawi_bot", file_name="سورة يوسف.mp3"
    )


def test_title_falls_back_to_reciter_and_index():
    title = mahafil_service.clean_title(None, file_name=None, index=7)
    assert "المنشاوي" in title
    assert "7" in title


def test_title_is_trimmed_and_bounded():
    title = mahafil_service.clean_title("سورة " + "ا" * 400)
    assert len(title) <= mahafil_service.MAX_TITLE


async def test_import_adds_then_dedupes(session):
    first = await mahafil_service.import_recording(
        session,
        file_id="F1",
        file_unique_id="U1",
        title="سورة يوسف",
        media_kind="audio",
        duration=120,
        file_size=1024,
    )
    assert first == "added"
    again = await mahafil_service.import_recording(
        session,
        file_id="F2",
        file_unique_id="U1",
        title="سورة يوسف",
        media_kind="audio",
    )
    assert again == "known"
    assert await mahafil_service.count_recordings(session) == 1
    row = (await mahafil_service.list_recordings(session, 0, 10))[0]
    assert row.file_id == "F2"  # المرجع يُحدَّث لأحدث إرسال


async def test_reimport_restores_a_broken_reference(session):
    await mahafil_service.import_recording(
        session,
        file_id="F1",
        file_unique_id="U1",
        title="سورة يوسف",
        media_kind="audio",
    )
    row = (await mahafil_service.list_recordings(session, 0, 10))[0]
    await mahafil_service.mark_needs_reimport(session, row)
    assert row.file_id == "" and row.needs_reimport is True
    outcome = await mahafil_service.import_recording(
        session,
        file_id="F9",
        file_unique_id="U1",
        title="سورة يوسف",
        media_kind="audio",
    )
    assert outcome == "restored"
    assert row.file_id == "F9" and row.needs_reimport is False


async def test_clear_removes_everything(session):
    for i in range(3):
        await mahafil_service.import_recording(
            session,
            file_id=f"F{i}",
            file_unique_id=f"U{i}",
            title=f"تلاوة {i}",
            media_kind="audio",
        )
    assert await mahafil_service.clear_recordings(session) == 3
    assert await mahafil_service.count_recordings(session) == 0


async def test_export_payload_carries_every_field(session):
    await mahafil_service.import_recording(
        session,
        file_id="F1",
        file_unique_id="U1",
        title="سورة البقرة ١٨٣–١٨٩",
        media_kind="audio",
        section="hafalat",
        surah_number=2,
        ayah_from=183,
        ayah_to=189,
        hashtags=["محافل", "الأقصى"],
        duration=1534,
        file_size=6355036,
    )
    payload = await mahafil_service.export_payload(session)
    assert payload["version"] == 2
    item = payload["items"][0]
    for field in (
        "file_id",
        "file_unique_id",
        "title",
        "media_kind",
        "section",
        "surah_number",
        "ayah_from",
        "ayah_to",
        "hashtags",
        "duration",
        "file_size",
    ):
        assert field in item, field
    assert item["hashtags"] == ["محافل", "الأقصى"]


async def test_merge_seed_adds_new_and_keeps_the_live_reference(session):
    await mahafil_service.import_recording(
        session,
        file_id="LIVE-ID",
        file_unique_id="U1",
        title="حيّ",
        media_kind="audio",
    )
    merged = await mahafil_service.merge_seed(
        session,
        [
            {"file_unique_id": "U1", "file_id": "SEED-OLD", "title": "قديم"},
            {
                "file_unique_id": "U2",
                "file_id": "SEED-NEW",
                "title": "سورة يوسف",
                "section": "hafalat",
                "surah_number": 12,
            },
        ],
    )
    assert merged == {"added": 1, "known": 1}
    rows = {r.file_unique_id: r for r in await mahafil_service.list_recordings(session, 0, 10)}
    assert rows["U1"].file_id == "LIVE-ID"  # البذرة لا تُطمس المرجع الأحدث
    assert rows["U2"].section == "hafalat" and rows["U2"].surah_number == 12


def test_load_seed_survives_a_bad_file(tmp_path):
    import json

    bad = tmp_path / "bad.json"
    bad.write_text("{ليس JSON", encoding="utf-8")
    assert mahafil_service.load_seed(bad) == []

    good = tmp_path / "good.json"
    good.write_text(json.dumps({"items": [{"file_unique_id": "A"}]}), encoding="utf-8")
    assert mahafil_service.load_seed(good)[0]["file_unique_id"] == "A"

    assert mahafil_service.load_seed(tmp_path / "missing.json") == []


def test_surah_number_from_text_handles_arabic_forms():
    assert mahafil_service.surah_number_from_text("يوسف") == 12
    assert mahafil_service.surah_number_from_text("سُورَةُ يُوسُفَ") == 12
    assert mahafil_service.surah_number_from_text("البقره") == 2
    assert mahafil_service.surah_number_from_text("الكهف") == 18
    assert mahafil_service.surah_number_from_text("٣٦") == 36
    assert mahafil_service.surah_number_from_text("لا شيء هنا") is None
    assert mahafil_service.surah_number_from_text("") is None


async def test_rederive_places_unsorted_rows_by_their_tags(session):
    cases = [
        ("T1", ["إذاعة", "تلاوات"], "murattal-studio", "radio"),
        ("T2", ["محافل", "خارجية"], "حفل خارجي", "hafalat"),
        ("T3", ["فيديو"], "مرئي", "video"),
        ("T4", ["شعبة"], "مصحف شعبة", "shubah"),
        ("T5", [], "تلاوة بلا وسم", "unsorted"),
    ]
    for unique, tags, title, _ in cases:
        await mahafil_service.import_recording(
            session,
            file_id=f"F-{unique}",
            file_unique_id=unique,
            title=title,
            media_kind="audio",
            section="unsorted",
            hashtags=tags,
        )
    fixed = await mahafil_service.rederive_sections(session)
    rows = {r.file_unique_id: r for r in await mahafil_service.list_recordings(session, 0, 20)}
    for unique, _, _, expected in cases:
        assert rows[unique].section == expected, (unique, rows[unique].section)
    assert fixed == 4  # الخامس يبقى غير مصنّف


async def test_section_counts_follow_the_source_order(session):
    for unique, section in [("C1", "video"), ("C2", "radio"), ("C3", "radio"), ("C4", "unsorted")]:
        await mahafil_service.import_recording(
            session,
            file_id=f"F-{unique}",
            file_unique_id=unique,
            title=f"تلاوة {unique}",
            media_kind="audio",
            section=section,
        )
    counts = dict(await mahafil_service.section_counts(session))
    assert counts["radio"] == 2 and counts["video"] == 1 and counts["unsorted"] == 1
    ordered = [key for key, _ in await mahafil_service.section_counts(session)]
    assert ordered.index("radio") < ordered.index("video") < ordered.index("unsorted")


def test_primary_surah_comes_from_the_leading_number():
    svc = mahafil_service
    assert svc.primary_surah("01-الفاتحة البقرة من 1 الى 29 الاذاعة المصرية 5-11-1955م") == 1
    assert svc.primary_surah("12-يوسف 1-20") == 12
    assert svc.primary_surah("تلاوة من سورة الكهف") == 18


def test_every_named_surah_is_found_in_order():
    svc = mahafil_service
    assert svc.surahs_in_title("01-الفاتحة البقرة من 1 الى 29") == [1, 2]
    assert svc.surahs_in_title("44-الدخان 17-59 الجاثية 1-9 مصر") == [44, 45]
    assert svc.surahs_in_title("حجة الوداع") == []


def test_dates_are_not_ayah_ranges():
    svc = mahafil_service
    assert svc.ayah_range_for("01-الفاتحة البقرة 5-11-1955م", 1) == (None, None)
    assert svc.ayah_range_for("02-البقرة 183-189 الأقصى 1964", 2) == (183, 189)
    assert svc.ayah_range_for("01-الفاتحة 5-11", 1) == (None, None)


async def test_reindex_indexes_second_surah_and_fixes_ranges(session):
    svc = mahafil_service
    await svc.import_recording(
        session,
        file_id="F1",
        file_unique_id="U1",
        title="01-الفاتحة البقرة 5-11-1955م",
        media_kind="audio",
        section="radio",
        surah_number=1,
        ayah_from=5,
        ayah_to=11,
    )
    await svc.reindex_surahs(session)
    row = (await svc.list_recordings(session, 0, 10))[0]
    assert row.surah_number == 1  # الأساسية تحكم موضع التصفح
    assert (row.ayah_from, row.ayah_to) == (None, None)  # التاريخ لم يبق نطاقًا
    assert await svc.count_for_surah(session, 1) == 1
    assert await svc.count_for_surah(session, 2) == 1  # البقرة مذكورة فتُوجد بالبحث


async def test_ack_survives_a_stale_callback():
    """زر على رسالة عُدّلت قد يرفض الرد؛ لا يسقط المعالج بسببه."""
    from aiogram.exceptions import TelegramBadRequest

    from bot.handlers.mahafil import _ack

    class StaleCallback:
        def __init__(self):
            self.calls = 0

        async def answer(self, *args, **kwargs):
            self.calls += 1
            raise TelegramBadRequest(method=None, message="Encrypted data invalid")

    callback = StaleCallback()
    await _ack(callback)
    await _ack(callback, "نص", alert=True)
    assert callback.calls == 2


async def test_seed_sync_skips_when_nothing_changed(session, monkeypatch):
    items = [
        {"file_unique_id": "S1", "file_id": "FS1", "title": "سورة يس", "section": "radio",
         "reciter": "الشيخ محمد صديق المنشاوي"}
    ]
    monkeypatch.setattr(mahafil_service, "load_seed", lambda path=None: items)
    monkeypatch.setattr(mahafil_service, "seed_digest", lambda path=None: "digest-1")

    first = await mahafil_service.sync_seed(session)
    assert first["skipped"] is False and first["total"] == 1

    second = await mahafil_service.sync_seed(session)
    assert second["skipped"] is True and second["total"] == 1


async def test_seed_sync_merges_an_empty_table_even_with_a_matching_hash(session, monkeypatch):
    """قاعدة البيانات فُرّغت (نشر جديد): ندمج دائمًا مهما كانت البصمة."""
    items = [
        {"file_unique_id": "S2", "file_id": "FS2", "title": "سورة يس", "section": "radio",
         "reciter": "الشيخ محمد صديق المنشاوي"}
    ]
    monkeypatch.setattr(mahafil_service, "load_seed", lambda path=None: items)
    monkeypatch.setattr(mahafil_service, "seed_digest", lambda path=None: "digest-2")
    await mahafil_service.sync_seed(session)

    await mahafil_service.clear_recordings(session)
    await session.commit()
    again = await mahafil_service.sync_seed(session)
    assert again["skipped"] is False
    assert again["total"] == 1


async def test_seed_sync_merges_when_the_seed_changes(session, monkeypatch):
    one = [
        {"file_unique_id": "S3", "file_id": "FS3", "title": "سورة يس", "section": "radio",
         "reciter": "الشيخ محمد صديق المنشاوي"}
    ]
    two = one + [
        {"file_unique_id": "S4", "file_id": "FS4", "title": "سورة الكهف", "section": "radio",
         "reciter": "الشيخ محمود خليل الحصري"}
    ]
    current = {"items": one, "digest": "d1"}
    monkeypatch.setattr(mahafil_service, "load_seed", lambda path=None: current["items"])
    monkeypatch.setattr(mahafil_service, "seed_digest", lambda path=None: current["digest"])
    await mahafil_service.sync_seed(session)

    current["items"], current["digest"] = two, "d2"
    again = await mahafil_service.sync_seed(session)
    assert again["skipped"] is False
    assert again["total"] == 2
