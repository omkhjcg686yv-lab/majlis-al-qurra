"""اختبارات إدارة الجروب: الكتم والحظر والطرد والمسح، الترحيب، الكلمات الممنوعة."""
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from bot.database.models import GroupChatSettings, GroupSanction
from bot.handlers import group_admin


class FakeBot:
    def __init__(self, *, bot_status="administrator", can_restrict=True, can_delete=True,
                 admins=(5,), creator=None):
        self.bot_status = bot_status
        self.can_restrict = can_restrict
        self.can_delete = can_delete
        self.admins = set(admins)
        self.creator = creator
        self.restricted = []
        self.banned = []
        self.unbanned = []
        self.deleted = []
        self.sent = []

    async def me(self):
        return SimpleNamespace(id=999, username="MajlsAlQurraBot")

    async def get_chat(self, chat_id):
        return SimpleNamespace(id=chat_id, title="جروب الاختبار", type="supergroup", username=None)

    async def get_chat_member(self, chat_id, user_id):
        if user_id == 999:
            return SimpleNamespace(
                status=self.bot_status,
                can_restrict_members=self.can_restrict,
                can_delete_messages=self.can_delete,
                can_post_messages=True,
            )
        if self.creator is not None and user_id == self.creator:
            return SimpleNamespace(status="creator")
        if user_id in self.admins:
            return SimpleNamespace(status="administrator")
        return SimpleNamespace(status="member")

    async def restrict_chat_member(self, chat_id, user_id, **kwargs):
        self.restricted.append((chat_id, user_id, kwargs.get("until_date")))

    async def ban_chat_member(self, chat_id, user_id, **kwargs):
        self.banned.append((chat_id, user_id, kwargs.get("until_date")))

    async def unban_chat_member(self, chat_id, user_id, **kwargs):
        self.unbanned.append((chat_id, user_id))

    async def delete_message(self, chat_id, message_id):
        self.deleted.append((chat_id, message_id))

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text))


def make_message(text="", *, user_id=5, chat_id=-100500, reply_user=None, new_members=None):
    replies = []
    answers = []

    async def _reply(body, **kwargs):
        replies.append(body)

    async def _answer(body, **kwargs):
        answers.append(body)

    reply_msg = None
    if reply_user is not None:
        reply_msg = SimpleNamespace(
            message_id=55,
            from_user=SimpleNamespace(id=reply_user[0], full_name=reply_user[1], is_bot=False),
            text="رسالة العضو",
        )
    message = SimpleNamespace(
        chat=SimpleNamespace(id=chat_id, type="supergroup", title="جروب الاختبار"),
        from_user=SimpleNamespace(id=user_id, full_name="عمر", username="omar", is_bot=False),
        text=text,
        entities=[],
        message_id=99,
        reply_to_message=reply_msg,
        new_chat_members=new_members or [],
    )
    message.reply = _reply
    message.answer = _answer
    message.replies = replies
    message.answers = answers
    return message


def test_normalize_and_durations():
    assert group_admin.normalize("قيّد") == "قيد"
    assert group_admin.normalize("/mute@MajlsAlQurraBot") == "mute"
    assert group_admin._minutes("10 د") == 10
    assert group_admin._minutes("ساعتين") == 120
    assert group_admin._minutes("٣ ساعات") == 180
    assert group_admin._minutes("دائم") is None
    assert group_admin.duration_text(120) == "2 ساعة"
    assert group_admin.duration_text(None) == "دائم"


async def test_mute_by_reply(session):
    bot = FakeBot()
    message = make_message("اكتم", reply_user=(77, "أحمد"))
    await group_admin.group_command(message, session, bot)
    assert bot.restricted and bot.restricted[0][1] == 77
    assert "اتكتم" in message.replies[0]
    rows = (await session.execute(select(GroupSanction))).scalars().all()
    assert rows[0].kind == "mute" and rows[0].user_id == 77


async def test_mute_by_numeric_id_with_duration(session):
    bot = FakeBot()
    message = make_message("اكتم 123456 10 د")
    await group_admin.group_command(message, session, bot)
    assert bot.restricted and bot.restricted[0][1] == 123456
    assert "10 دقيقة" in message.replies[0]


async def test_ban_and_kick(session):
    bot = FakeBot()
    await group_admin.group_command(make_message("احظر", reply_user=(78, "سامي")), session, bot)
    assert bot.banned and bot.banned[0][1] == 78
    await group_admin.group_command(make_message("اطرد", reply_user=(79, "هاني")), session, bot)
    assert bot.unbanned and bot.unbanned[0][1] == 79


async def test_non_admin_actor_is_ignored(session):
    bot = FakeBot(admins=(5,))
    message = make_message("احظر", user_id=42, reply_user=(80, "محمود"))
    await group_admin.group_command(message, session, bot)
    assert bot.banned == []
    assert message.replies == []


async def test_bot_without_rights_says_what_is_missing(session):
    bot = FakeBot(can_restrict=False)
    message = make_message("اكتم", reply_user=(81, "كريم"))
    await group_admin.group_command(message, session, bot)
    assert bot.restricted == []
    assert "كتم وحظر الأعضاء" in message.replies[0]


async def test_refuses_to_act_on_another_admin(session):
    bot = FakeBot(admins=(5, 82))
    message = make_message("احظر", reply_user=(82, "مشرف تاني"))
    await group_admin.group_command(message, session, bot)
    assert bot.banned == []
    assert "مشرف" in message.replies[0]


async def test_delete_replied_message(session):
    bot = FakeBot()
    message = make_message("امسح", reply_user=(83, "عضو"))
    await group_admin.group_command(message, session, bot)
    assert (message.chat.id, 55) in bot.deleted
    assert (message.chat.id, 99) in bot.deleted


async def test_delete_without_reply_explains(session):
    bot = FakeBot()
    message = make_message("امسح")
    await group_admin.group_command(message, session, bot)
    assert bot.deleted == []
    assert "اردّ على الرسالة" in message.replies[0]


async def test_welcome_toggle_and_text(session):
    bot = FakeBot()
    await group_admin.group_command(make_message("الترحيب"), session, bot)
    row = (await session.execute(select(GroupChatSettings))).scalars().first()
    assert row.welcome_enabled is False
    await group_admin.group_command(make_message("الترحيب أهلاً {name} في {chat}"), session, bot)
    await session.refresh(row)
    assert row.welcome_enabled is True
    assert "{name}" in row.welcome_text


async def test_new_member_greeting_uses_saved_text(session):
    bot = FakeBot()
    await group_admin.group_command(make_message("الترحيب يا {name} نورت {chat}"), session, bot)
    member = SimpleNamespace(id=555, full_name="يوسف", is_bot=False)
    message = make_message("", new_members=[member])
    await group_admin.welcome_new_members(message, session)
    assert message.answers and "يوسف" in message.answers[0]


async def test_banned_word_is_deleted(session):
    bot = FakeBot()
    await group_admin.group_command(make_message("منع كلمة سباب"), session, bot)
    row = (await session.execute(select(GroupChatSettings))).scalars().first()
    assert "سباب" in row.banned_words
    offender = make_message("ده كلام فيه سباب واضح")
    await group_admin.group_command(offender, session, bot)
    assert bot.deleted and bot.deleted[0][1] == offender.message_id
    assert "ممنوعة" in offender.replies[0]


async def test_muted_list_shows_active_only(session):
    bot = FakeBot()
    await group_admin.group_command(make_message("اكتم", reply_user=(90, "مكتوم")), session, bot)
    listing = make_message("المكتومين")
    await group_admin.group_command(listing, session, bot)
    assert "مكتوم" in listing.replies[0]
    assert "90" in listing.replies[0]
