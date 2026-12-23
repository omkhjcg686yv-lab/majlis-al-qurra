from pathlib import Path

import pytest
from sqlalchemy import select

from bot.ai.assistant import ask
from bot.content.seed_reciters import RECITERS
from bot.database.models import AIUsage, Hadith, Reciter
from bot.services import actions_service as act
from bot.services import quran_service


class FakeMessage:
    def __init__(self):
        self.texts: list[str] = []
        self.audios: list[dict] = []
        self.status_deleted = False

    async def answer(self, text, **kwargs):
        self.texts.append(text)
        outer = self

        class Status:
            async def delete(self):
                outer.status_deleted = True

        return Status()

    async def answer_audio(self, **kwargs):
        audio = kwargs.get("audio")
        exists = None
        if hasattr(audio, "path"):
            exists = Path(audio.path).exists()
        self.audios.append({"kwargs": kwargs, "file_exists_during_send": exists})


async def _seed_reciters(session):
    for r in RECITERS:
        session.add(Reciter(**r))
    await session.commit()


def test_normalize_and_find_surah():
    assert act.normalize_ar("سُورَةُ النِّسَاءِ") == "سوره النساء"
    assert act.normalize_ar("٤") == "4"
    assert act.find_surah("النساء").number == 4
    assert act.find_surah("سورة النساء").number == 4
    assert act.find_surah("4").number == 4
    assert act.find_surah("٤").number == 4
    assert act.find_surah("الكهف").number == 18
    assert act.find_surah("الفاتحة").number == 1
    assert act.find_surah("سورة غير موجودة") is None


async def test_find_reciter_aliases(session, user):
    await _seed_reciters(session)
    assert (await act.find_reciter(session, "الحصري")).slug == "husary"
    assert (await act.find_reciter(session, "المصحف المعلم للحصري")).slug == "husary_muallim"
    assert (await act.find_reciter(session, "الحصري المجود")).slug == "husary_mujawwad"
    assert (await act.find_reciter(session, "المنشاوي")).slug == "minshawi"
    assert (await act.find_reciter(session, "المنشاوي المجود")).slug == "minshawi_mujawwad"
    assert (await act.find_reciter(session, "عبد الباسط")).slug == "abdulbasit_murattal"
    assert (await act.find_reciter(session, "عبد الباسط مجود")).slug == "abdulbasit_mujawwad"
    assert (await act.find_reciter(session, "نعينع")).slug == "ahmad_naina"
    assert (await act.find_reciter(session, "مصطفى إسماعيل")).slug == "mustafa_ismail"
    assert (await act.find_reciter(session, "البنا")).slug == "banna"
    assert (await act.find_reciter(session, "الشيخ محمود علي البنا")).slug == "banna"
    assert (await act.find_reciter(session, "البنا المجود")).slug == "banna_mujawwad"
    assert (await act.find_reciter(session, "الطبلاوي")).slug == "tablawi"
    assert (await act.find_reciter(session, "الطبلاوي المجود")).slug == "tablawi_mujawwad"
    assert (await act.find_reciter(session, "محمد رفعت")).slug == "muhammad_refaat"
    assert (await act.find_reciter(session, "الحذيفي")).slug == "ali_hudhaifi"
    assert (await act.find_reciter(session, "الحذيفي قالون")).slug == "ali_hudhaifi_qalun"
    assert (await act.find_reciter(session, "عبدالله خياط")).slug == "abdullah_khayyat"
    assert (await act.find_reciter(session, "المعصراوي")).slug == "ahmad_masarawi"
    assert (await act.find_reciter(session, "صابر عبدالحكم")).slug == "saber_abdulhakam_1"
    assert (await act.find_reciter(session, "عبد الباسط ورش")).slug == "abdulbasit_warsh"
    assert await act.find_reciter(session, "اسم غير موجود تماما") is None
    assert (await act.find_reciter(session, None, db_user=user)).slug == "minshawi"


async def test_find_reciter_default_is_minshawi(session, user):
    await _seed_reciters(session)
    husary = (await session.execute(select(Reciter).where(Reciter.slug == "husary"))).scalar_one()
    user.settings_json = {"last_reciter_id": husary.id}
    await session.commit()
    # عند عدم ذكر قارئ يُختار المنشاوي افتراضيًا حتى لو استمع المستخدم لغيره سابقًا
    assert (await act.find_reciter(session, None, db_user=user)).slug == "minshawi"


def test_parse_direct_action():
    parsed = act.parse_direct_action("آت سورة النساء بصوت الحصري")
    assert parsed and parsed["name"] == "send_surah_recitation"
    assert parsed["args"]["surah"] == 4
    assert parsed["args"]["reciter"] == "husary"

    parsed = act.parse_direct_action("عايز سورة الكهف")
    assert parsed and parsed["args"]["surah"] == 18
    assert parsed["args"]["reciter"] is None

    parsed = act.parse_direct_action("سورة الفاتحة")
    assert parsed and parsed["name"] == "send_surah_recitation"
    assert parsed["args"]["surah"] == 1
    assert parsed["args"]["reciter"] is None

    parsed = act.parse_direct_action("هات لي سورة الملك بصوت المنشاوي")
    assert parsed["args"]["surah"] == 67
    assert parsed["args"]["reciter"] == "minshawi"

    assert act.parse_direct_action("ما معنى سورة النساء؟") is None
    assert act.parse_direct_action("هات آية من سورة النساء") is None
    assert act.parse_direct_action("ما أعظم سورة في القرآن؟") is None


def test_pick_mp3_options_fits_under_telegram_limit():
    # سورة النساء للحصري (~6901 ثانية): 48kbps أحادي يعطي ~41MB
    assert act.pick_mp3_options(6901.5) == (48, 44100)
    # سورة البقرة للبنا المجوَّد (~15200 ثانية): 16kbps @ 22050Hz يعطي ~30MB
    bitrate, sr = act.pick_mp3_options(15200)
    assert (bitrate, sr) == (16, 22050)
    assert bitrate * 1000 * 15200 / 8 < act.HARD_AUDIO_BYTES
    assert act.pick_mp3_options(None) == (48, 44100)


async def test_send_surah_recitation_small_url(session, user, monkeypatch):
    await _seed_reciters(session)
    msg = FakeMessage()

    async def fake_resolve(reciter, number):
        return "https://cdn.example/004.mp3"

    async def fake_head(url):
        return 5000

    monkeypatch.setattr(quran_service, "resolve_surah_audio", fake_resolve)
    monkeypatch.setattr(act, "_head_size", fake_head)

    result = await act.send_surah_recitation(msg, session, user, "النساء", "الحصري")
    assert result["ok"] is True
    assert result["surah"] == 4
    assert result["reciter_slug"] == "husary"
    assert len(msg.audios) == 1
    assert msg.audios[0]["kwargs"]["audio"] == "https://cdn.example/004.mp3"
    assert "النساء" in msg.audios[0]["kwargs"]["caption"]
    assert "الحصري" in msg.audios[0]["kwargs"]["caption"]
    assert user.last_surah == 4
    assert user.settings_json["last_reciter_id"] is not None


async def test_send_surah_recitation_unknown_reciter(session, user):
    await _seed_reciters(session)
    msg = FakeMessage()
    result = await act.send_surah_recitation(msg, session, user, 4, "قارئ وهمي")
    assert result["ok"] is False
    assert "لم أجد قارئًا" in result["message"]


async def test_partial_reciter_rejects_unavailable_surah(session, user):
    await _seed_reciters(session)
    msg = FakeMessage()
    # محمد رفعت متاح منه 31 سورة فقط (الفاتحة متاحة، البقرة غير متاحة)
    res = await act.send_surah_recitation(msg, session, user, 2, "محمد رفعت")
    assert res["ok"] is False
    assert "غير متوفرة" in res["message"]


async def test_send_surah_recitation_large_transcodes(session, user, monkeypatch):
    await _seed_reciters(session)
    msg = FakeMessage()

    async def fake_resolve(reciter, number):
        return "https://cdn.example/004.mp3"

    async def fake_head(url):
        return 110_000_000

    async def fake_download(url, dest: Path):
        dest.write_bytes(b"a" * 2048)

    async def fake_ffprobe(path):
        return 6901.5

    async def fake_transcode(src: Path, out: Path, duration):
        out.write_bytes(b"b" * 1024)
        return True

    monkeypatch.setattr(quran_service, "resolve_surah_audio", fake_resolve)
    monkeypatch.setattr(act, "_head_size", fake_head)
    monkeypatch.setattr(act, "_download_audio", fake_download)
    monkeypatch.setattr(act, "_ffprobe_duration", fake_ffprobe)
    monkeypatch.setattr(act, "_transcode_to_mp3", fake_transcode)

    result = await act.send_surah_recitation(msg, session, user, 4, "الحصري")
    assert result["ok"] is True
    assert result["compressed"] is True
    assert any("⏳" in t for t in msg.texts)
    assert msg.status_deleted is True
    assert len(msg.audios) == 1
    assert msg.audios[0]["file_exists_during_send"] is True
    # الملف المؤقت يُحذف بعد الإرسال
    assert not Path(msg.audios[0]["kwargs"]["audio"].path).exists()


async def test_send_ayah_and_hadith_and_dhikr(session, user, monkeypatch):
    await _seed_reciters(session)
    msg = FakeMessage()

    async def fake_get_ayah(s, a):
        return {"key": f"{s}:{a}", "text": "قُلْ هُوَ اللَّهُ أَحَدٌ"}

    async def fake_get_tafsir(s, a):
        return "سورة الإخلاص"

    monkeypatch.setattr(quran_service, "get_ayah", fake_get_ayah)
    monkeypatch.setattr(quran_service, "get_tafsir", fake_get_tafsir)
    res = await act.send_ayah(msg, session, user, "الإخلاص", 1, True)
    assert res["ok"] is True
    assert "الإخلاص" in msg.texts[-1]
    assert "تفسير الميسر" in msg.texts[-1]

    session.add(Hadith(
        book="صحيح البخاري", number="1", text="إِنَّمَا الأَعْمَالُ بِالنِّيَّاتِ",
        source="صحيح البخاري (1)", grade="صحيح", is_active=True,
    ))
    await session.commit()
    res = await act.send_hadith(msg, session, user, "الاعمال بالنيات")
    assert res["ok"] is True
    assert "الأَعْمَالُ" in msg.texts[-1]

    res = await act.send_dhikr(msg, session, user)
    assert res["ok"] is False  # لا توجد أذكار في قاعدة الاختبار الفارغة


async def test_ask_tool_calling_loop(session, user, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-key")
    from bot.config.settings import get_settings
    get_settings.cache_clear()

    calls = []
    payloads = []

    class FakeResponse:
        def __init__(self, data):
            self._data = data

        def raise_for_status(self):
            return None

        def json(self):
            return self._data

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, headers=None, json=None):
            payloads.append(json)
            if len(payloads) == 1:
                return FakeResponse({
                    "choices": [{
                        "message": {
                            "content": "",
                            "tool_calls": [{
                                "id": "call_1",
                                "type": "function",
                                "function": {
                                    "name": "send_surah_recitation",
                                    "arguments": '{"surah": "النساء", "reciter": "الحصري"}',
                                },
                            }],
                        },
                    }],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                })
            return FakeResponse({
                "choices": [{"message": {"content": "تم إرسال سورة النساء بصوت الحصري."}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 7},
            })

    async def executor(name, args):
        calls.append((name, args))
        return {"ok": True, "message": "أُرسلت سورة النساء بصوت الحصري."}

    monkeypatch.setattr("bot.ai.assistant.httpx.AsyncClient", FakeClient)
    answer, _ = await ask(session, user.id, "آت سورة النساء بصوت الحصري", tool_executor=executor)
    await session.commit()
    assert "النساء" in answer
    assert calls == [("send_surah_recitation", {"surah": "النساء", "reciter": "الحصري"})]
    assert payloads[0]["tools"]
    assert len(payloads) == 2
    tool_msgs = [m for m in payloads[1]["messages"] if m["role"] == "tool"]
    assert tool_msgs and tool_msgs[0]["tool_call_id"] == "call_1"
    usage = (await session.execute(select(AIUsage).where(AIUsage.user_id == user.id))).scalar_one()
    assert usage.messages == 1
    assert usage.prompt_tokens == 30
    assert usage.completion_tokens == 12
