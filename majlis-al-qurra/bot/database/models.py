"""نماذج قاعدة البيانات — SQLAlchemy 2 (غير متزامن)."""
from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # Telegram ID
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    first_name: Mapped[str] = mapped_column(String(128), default="")
    last_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    language_code: Mapped[str] = mapped_column(String(8), default="ar")
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_active_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    is_banned: Mapped[bool] = mapped_column(Boolean, default=False)
    ban_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # إعدادات المستخدم
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Riyadh")
    city: Mapped[str] = mapped_column(String(64), default="مكة المكرمة")
    country: Mapped[str] = mapped_column(String(8), default="SA")
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    calc_method: Mapped[int] = mapped_column(Integer, default=4)  # 4 = أم القرى
    notifications_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    notif_morning: Mapped[bool] = mapped_column(Boolean, default=True)
    notif_evening: Mapped[bool] = mapped_column(Boolean, default=True)
    notif_wird: Mapped[bool] = mapped_column(Boolean, default=True)
    notif_night: Mapped[bool] = mapped_column(Boolean, default=False)
    notif_prayer: Mapped[bool] = mapped_column(Boolean, default=False)
    notif_types: Mapped[dict] = mapped_column(JSON, default=dict)

    # تقدم الورد والختمة
    wird_pages_target: Mapped[int] = mapped_column(Integer, default=1)
    wird_reminder_time: Mapped[str] = mapped_column(String(5), default="17:00")
    last_sent_morning: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_sent_evening: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_sent_wird: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_sent_night: Mapped[date | None] = mapped_column(Date, nullable=True)

    # آخر موضع قراءة/استماع
    referred_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_page: Mapped[int] = mapped_column(Integer, default=1)
    last_surah: Mapped[int] = mapped_column(Integer, default=1)

    # المساعد الذكي
    ai_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    ai_active_conversation_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    settings_json: Mapped[dict] = mapped_column(JSON, default=dict)

    __table_args__ = (
        Index("ix_users_last_active", "last_active_at"),
        Index("ix_users_banned", "is_banned"),
    )


class UserSettingsMixin:  # pragma: no cover - توثيقي
    pass


class Reciter(Base):
    __tablename__ = "reciters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    name_ar: Mapped[str] = mapped_column(String(120))
    name_en: Mapped[str] = mapped_column(String(120), default="")
    source: Mapped[str] = mapped_column(String(20), default="alquran_cloud")  # quran_com / alquran_cloud / mp3quran
    edition: Mapped[str] = mapped_column(String(200))  # معرف المصدر
    riwaya: Mapped[str] = mapped_column(String(40), default="حفص عن عاصم")
    style: Mapped[str] = mapped_column(String(20), default="murattal")  # murattal / mujawwad
    audio_mode: Mapped[str] = mapped_column(String(20), default="surah")  # surah / ayah
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    bio: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (Index("ix_reciters_active_sort", "is_active", "sort_order"),)


class Recitation(Base):
    """تلاوة مضافة يدويًا من لوحة المالك (رابط صوت مباشر)."""

    __tablename__ = "recitations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    reciter_id: Mapped[int] = mapped_column(ForeignKey("reciters.id", ondelete="CASCADE"))
    surah_number: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(160))
    audio_url: Mapped[str] = mapped_column(String(500))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DhikrCategory(Base):
    __tablename__ = "dhikr_categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    icon: Mapped[str] = mapped_column(String(8), default="🌙")
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    adhkar: Mapped[list["Dhikr"]] = relationship(
        back_populates="category", cascade="all, delete-orphan", lazy="selectin"
    )


class Dhikr(Base):
    __tablename__ = "adhkar"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("dhikr_categories.id", ondelete="CASCADE"))
    text: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(200), default="")
    repeat_count: Mapped[int] = mapped_column(Integer, default=1)
    explanation: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=100)

    category: Mapped[DhikrCategory] = relationship(back_populates="adhkar")

    __table_args__ = (Index("ix_adhkar_category_active", "category_id", "is_active"),)


class Hadith(Base):
    __tablename__ = "hadiths"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    book: Mapped[str] = mapped_column(String(100), index=True)
    number: Mapped[str | None] = mapped_column(String(40), nullable=True)
    text: Mapped[str] = mapped_column(Text)
    narrator: Mapped[str | None] = mapped_column(String(160), nullable=True)
    source: Mapped[str] = mapped_column(String(200))
    grade: Mapped[str | None] = mapped_column(String(120), nullable=True)
    explanation: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (Index("ix_hadith_book", "book", "is_active"),)


class Book(Base):
    __tablename__ = "books"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200))
    author: Mapped[str] = mapped_column(String(160), default="")
    category: Mapped[str] = mapped_column(String(60), index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    file_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class HaramMedia(Base):
    """محتوى الحرم المكي — يُدار بالكامل من لوحة المالك."""

    __tablename__ = "haram_media"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20), default="video")  # video / live / clip / playlist
    url: Mapped[str] = mapped_column(String(500))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    thumbnail_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Favorite(Base):
    __tablename__ = "favorites"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    item_type: Mapped[str] = mapped_column(String(30))  # ayah / hadith / dhikr / reciter / video / book
    item_id: Mapped[str] = mapped_column(String(100))
    title: Mapped[str] = mapped_column(String(200))
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        UniqueConstraint("user_id", "item_type", "item_id", name="uq_favorite_user_item"),
    )


class Bookmark(Base):
    __tablename__ = "bookmarks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    surah: Mapped[int] = mapped_column(Integer)
    ayah: Mapped[int] = mapped_column(Integer)
    page: Mapped[int] = mapped_column(Integer, default=1)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Khatma(Base):
    __tablename__ = "khatmas"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(120), default="ختمة")
    total_pages: Mapped[int] = mapped_column(Integer, default=604)
    current_page: Mapped[int] = mapped_column(Integer, default=0)
    daily_target: Mapped[int] = mapped_column(Integer, default=4)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DailyWird(Base):
    __tablename__ = "daily_wird"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    day: Mapped[date] = mapped_column(Date, default=lambda: datetime.now(timezone.utc).date())
    pages_target: Mapped[int] = mapped_column(Integer, default=1)
    pages_done: Mapped[int] = mapped_column(Integer, default=0)

    __table_args__ = (UniqueConstraint("user_id", "day", name="uq_wird_user_day"),)


class TasbihCounter(Base):
    __tablename__ = "tasbih_counters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(40), default="subhanallah")
    label: Mapped[str] = mapped_column(String(80), default="سبحان الله")
    count: Mapped[int] = mapped_column(Integer, default=0)
    daily_goal: Mapped[int] = mapped_column(Integer, default=33)
    total_count: Mapped[int] = mapped_column(Integer, default=0)
    vibration: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    __table_args__ = (UniqueConstraint("user_id", "key", name="uq_tasbih_user_key"),)


class Achievement(Base):
    __tablename__ = "achievements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    code: Mapped[str] = mapped_column(String(60))
    title: Mapped[str] = mapped_column(String(160))
    earned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (UniqueConstraint("user_id", "code", name="uq_achievement_user_code"),)


class AIConversation(Base):
    __tablename__ = "ai_conversations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(160), default="محادثة جديدة")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    messages: Mapped[list["AIMessage"]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan"
    )


class AIMessage(Base):
    __tablename__ = "ai_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("ai_conversations.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(16))  # user / assistant / system
    content: Mapped[str] = mapped_column(Text)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    conversation: Mapped[AIConversation] = relationship(back_populates="messages")


class AIUsage(Base):
    __tablename__ = "ai_usage"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    day: Mapped[date] = mapped_column(Date)
    messages: Mapped[int] = mapped_column(Integer, default=0)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)

    __table_args__ = (UniqueConstraint("user_id", "day", name="uq_aiusage_user_day"),)


class Admin(Base):
    __tablename__ = "admins"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    role: Mapped[str] = mapped_column(String(30), default="content_admin")
    permissions: Mapped[list] = mapped_column(JSON, default=list)
    added_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor_id: Mapped[int] = mapped_column(BigInteger, index=True)
    action: Mapped[str] = mapped_column(String(80))
    target_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Broadcast(Base):
    __tablename__ = "broadcasts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    admin_id: Mapped[int] = mapped_column(BigInteger)
    content_type: Mapped[str] = mapped_column(String(20), default="text")
    text: Mapped[str] = mapped_column(Text, default="")
    media_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    audience: Mapped[str] = mapped_column(String(30), default="all")  # all / active / inactive / active_7d
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending / scheduled / sending / done / failed / cancelled
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    total: Mapped[int] = mapped_column(Integer, default=0)
    sent: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RevenueRecord(Base):
    __tablename__ = "revenue_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(30), default="donation")  # ad / sponsorship / donation / other
    title: Mapped[str] = mapped_column(String(160))
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    currency: Mapped[str] = mapped_column(String(8), default="SAR")
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class Ad(Base):
    """سطر رعاية واحد يظهر أسفل القائمة الرئيسية فقط، وليس داخل أي محتوى ديني."""

    __tablename__ = "ads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    text: Mapped[str] = mapped_column(String(200))
    url: Mapped[str | None] = mapped_column(String(300), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    impressions: Mapped[int] = mapped_column(Integer, default=0)
    clicks: Mapped[int] = mapped_column(Integer, default=0)
    last_shown_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class AdEvent(Base):
    """ظهور أو نقرة واحدة: منه تُحسب الأرقام ويُضبط حد التكرار لكل مستخدم."""

    __tablename__ = "ad_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ad_id: Mapped[int] = mapped_column(Integer, index=True)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    kind: Mapped[str] = mapped_column(String(12), default="impression")  # impression / click
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )


class PointsEntry(Base):
    """حركة نقاط واحدة: الرصيد مجموع الحركات، فكل رقم قابل للتفسير."""

    __tablename__ = "points_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    delta: Mapped[int] = mapped_column(Integer, default=0)
    reason: Mapped[str] = mapped_column(String(30), default="adjust")
    # file / referral / refund / first_file_free / adjust
    ref_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    note: Mapped[str | None] = mapped_column(String(160), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )


class ResearchDoc(Base):
    """ملف بحث وُلّد لطالب: منه تُحسب الحدود اليومية وإحصاءات المالك."""

    __tablename__ = "research_docs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    topic: Mapped[str] = mapped_column(String(200))
    subject: Mapped[str | None] = mapped_column(String(80), nullable=True)
    pages: Mapped[int] = mapped_column(Integer, default=5)
    cost: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(12), default="ok")  # ok / failed
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class CommunityGroup(Base):
    __tablename__ = "community_groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(30), default="hifz")  # hifz / revision / khatma / discussion
    owner_id: Mapped[int] = mapped_column(BigInteger, index=True)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    telegram_chat_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class GroupMember(Base):
    __tablename__ = "group_members"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("community_groups.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    role: Mapped[str] = mapped_column(String(20), default="member")  # member / moderator / admin
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (UniqueConstraint("group_id", "user_id", name="uq_group_member"),)


class Report(Base):
    __tablename__ = "reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    reporter_id: Mapped[int] = mapped_column(BigInteger, index=True)
    target_id: Mapped[int] = mapped_column(BigInteger, index=True)
    group_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reason: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(20), default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Violation(Base):
    __tablename__ = "violations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    kind: Mapped[str] = mapped_column(String(60))
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UserEvent(Base):
    """أحداث استخدام مجمعة للإحصائيات (أكثر الأقسام استخدامًا، معدل العودة)."""

    __tablename__ = "user_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    event: Mapped[str] = mapped_column(String(50), index=True)  # section_open / listen / adhkar / ai...
    detail: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (Index("ix_events_event_created", "event", "created_at"),)


class SurahAudioCache(Base):
    """معرّف ملف تيليجرام لتلاوة أُرسلت سابقًا (حسب القارئ والسورة).

    الضغط والرفع في كل طلب يستهلك دقائق وعشرات الميجابايت؛ تيليجرام يعيد
    file_id بعد أول إرسال، وإعادة استخدامه ترسل الملف نفسه في لحظة.
    """

    __tablename__ = "surah_audio_cache"

    reciter_slug: Mapped[str] = mapped_column(String(80), primary_key=True)
    surah_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    file_id: Mapped[str] = mapped_column(String(255))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MahfilRecording(Base):
    """محفل مستورد: مرجع ملف في تيليجرام، لا صوت محفوظ عندنا.

    المالك يوجّه التسجيل إلى البوت فيصل file_id صالح للبوت نفسه، ويعيد إرساله
    بلا حدّ حجم ولا رفع. لا نحفظ بايتات، فلا نحتاج وحدة تخزين.
    """

    __tablename__ = "mahfil_recordings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    file_unique_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    file_id: Mapped[str] = mapped_column(String(255), default="")
    title: Mapped[str] = mapped_column(String(200))
    media_kind: Mapped[str] = mapped_column(String(16), default="audio")  # audio / voice / document / video
    # القارئ صاحب التسجيل: نفس القسم يحمل أكثر من قارئ، والنسبة لكل عنصر
    reciter: Mapped[str] = mapped_column(String(32), default="minshawi", index=True)
    # قسم المصدر كما استُنتج من الهاشتاقات أو من القسم الافتراضي الذي يضبطه المالك
    section: Mapped[str] = mapped_column(String(24), default="unsorted", index=True)
    surah_number: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    ayah_from: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ayah_to: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hashtags: Mapped[str] = mapped_column(Text, default="")
    duration: Mapped[int | None] = mapped_column(Integer, nullable=True)
    file_size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # مجموعة المحتوى: محافل القرآن أو قسم معاذ عليان
    collection: Mapped[str] = mapped_column(String(16), default="mahafil", index=True)
    # السلسلة أو البرنامج الذي ينتمي إليه العنصر، تُستخرج من العنوان أو من هاشتاق
    series: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    # القناة أو الجروب الذي جاء منه العنصر (اسم مستخدم أو عنوان)
    source_channel: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # رفض تيليجرام المعرّف: نحتاج إعادة توجيه من المالك
    needs_reimport: Mapped[bool] = mapped_column(Boolean, default=False)
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MahfilRecordingSurah(Base):
    """فهرس السور التي يذكرها عنوان التسجيل، لا السورة الأساسية فقط.

    التسجيل الواحد يمرّ من سورة إلى أخرى، والبحث يجب أن يجده بأي منهما،
    بينما يبقى موضعه في التصفح على السورة الأساسية في mahfil_recordings.
    """

    __tablename__ = "mahfil_recording_surahs"

    recording_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    surah_number: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)


class DailyQuizAnswer(Base):
    """إجابة سؤال اليوم: إجابة واحدة لكل مستخدم في اليوم، والسؤال نفسه للجميع."""

    __tablename__ = "daily_quiz_answers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    day: Mapped[date] = mapped_column(Date)
    option: Mapped[int] = mapped_column(Integer, default=-1)
    correct: Mapped[bool] = mapped_column(Boolean, default=False)
    answered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        UniqueConstraint("user_id", "day", name="uq_daily_quiz_user_day"),
    )


class ChannelFeed(Base):
    """قناة يملكها المالك: البوت ينشر فيها من مكتبته بجدول يحدده هو.

    الصف نفسه هو الإعدادات كلها (نوع المحتوى، المعاد، عدد المنشورات)، فتبقى
    بعد أي إعادة تشغيل ولا تحتاج ذاكرة في العملية.
    """

    __tablename__ = "channel_feeds"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    # أنواع المحتوى المختارة: recitations / hadith / adhkar / tafsir / wird
    content_types: Mapped[list] = mapped_column(JSON, default=list)
    schedule_mode: Mapped[str] = mapped_column(String(16), default="interval")  # interval / daily
    interval_hours: Mapped[int] = mapped_column(Integer, default=6)
    daily_time: Mapped[str] = mapped_column(String(5), default="09:00")
    posts_per_run: Mapped[int] = mapped_column(Integer, default=1)
    timezone: Mapped[str] = mapped_column(String(64), default="Africa/Cairo")
    last_published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # آخر سبب فشل: لا نرسل للمالك إلا عندما يتغيّر النص، فلا إزعاج متكرر
    last_error: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ChannelPost(Base):
    """منشور نُشر فعلًا في القناة: يمنع تكرار نفس الحديث أو الذكر، ويكوّن سجلًا للمالك."""

    __tablename__ = "channel_posts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    feed_id: Mapped[int] = mapped_column(
        ForeignKey("channel_feeds.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16), default="hadith")
    ref: Mapped[str] = mapped_column(String(64), default="")
    title: Mapped[str] = mapped_column(String(200), default="")
    message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class GroupChatSettings(Base):
    """إعدادات إدارة جروب واحد: الترحيب والكلمات الممنوعة."""

    __tablename__ = "group_chat_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    owner_id: Mapped[int] = mapped_column(BigInteger, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    welcome_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    welcome_text: Mapped[str] = mapped_column(Text, default="")
    banned_words: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class GroupSanction(Base):
    """عقوبة نفّذها البوت في جروب: منها تُقرأ قوائم المكتومين والمحظورين."""

    __tablename__ = "group_sanctions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, index=True)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    user_name: Mapped[str] = mapped_column(String(160), default="")
    kind: Mapped[str] = mapped_column(String(16), default="mute")  # mute / ban / kick
    until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reason: Mapped[str] = mapped_column(String(200), default="")
    by_id: Mapped[int] = mapped_column(BigInteger, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class Exam(Base):
    """امتحان واحد في مكتبة الامتحانات الذكية، ببياناته الكاملة."""

    __tablename__ = "exams"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    subject: Mapped[str] = mapped_column(String(30), index=True)  # arabic / english / math / ...
    title: Mapped[str] = mapped_column(String(200))
    url: Mapped[str] = mapped_column(String(500))
    scope: Mapped[str] = mapped_column(String(20), default="full")  # lesson / chapter / unit / term / full
    scope_label: Mapped[str] = mapped_column(String(160), default="")
    term: Mapped[str | None] = mapped_column(String(10), nullable=True)
    unit: Mapped[str | None] = mapped_column(String(120), nullable=True)
    lesson: Mapped[str | None] = mapped_column(String(120), nullable=True)
    difficulty: Mapped[str] = mapped_column(String(10), default="medium")  # easy / medium / hard
    questions: Mapped[int] = mapped_column(Integer, default=0)
    question_type: Mapped[str] = mapped_column(String(40), default="اختيار من متعدد")
    marks: Mapped[int] = mapped_column(Integer, default=0)
    minutes: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (Index("ix_exams_subject_active", "subject", "is_active"),)


class ExamClaim(Base):
    """استلام طالب لامتحان مادة: القيد الفريد هو منع التكرار لكل User ID."""

    __tablename__ = "exam_claims"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)  # رقم تيليجرام لا الاسم
    subject: Mapped[str] = mapped_column(String(30), index=True)
    exam_id: Mapped[int] = mapped_column(ForeignKey("exams.id", ondelete="CASCADE"))
    scope: Mapped[str] = mapped_column(String(20), default="")
    scope_label: Mapped[str] = mapped_column(String(160), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    __table_args__ = (UniqueConstraint("user_id", "subject", name="uq_exam_claim_user_subject"),)


class ExamRequest(Base):
    """طلب امتحان غير متوفر، ليضيفه المالك لاحقًا."""

    __tablename__ = "exam_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    text: Mapped[str] = mapped_column(String(500), default="")
    subject: Mapped[str | None] = mapped_column(String(30), nullable=True)
    scope: Mapped[str | None] = mapped_column(String(20), nullable=True)
    scope_label: Mapped[str | None] = mapped_column(String(160), nullable=True)
    difficulty: Mapped[str | None] = mapped_column(String(10), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="open")  # open / done
    reason: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

