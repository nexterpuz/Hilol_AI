"""Ma'lumotlar bazasi modellari."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .config import settings


def now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Account(Base):
    """Agent ishlaydigan Telegram akkaunt. Sessiya shifrlangan holda saqlanadi."""

    __tablename__ = "accounts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    phone: Mapped[str] = mapped_column(String(32), default="")
    session_enc: Mapped[str] = mapped_column(Text)
    premium: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class Setting(Base):
    """Paneldan o'zgartiriladigan umumiy sozlamalar (kalit -> qiymat)."""

    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class Target(Base):
    """Qabul qiluvchi (filial) kanal."""

    __tablename__ = "targets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    username: Mapped[str] = mapped_column(String(100), unique=True)
    mode: Mapped[str] = mapped_column(String(10), default="smart")  # auto | smart | manual
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    template_html: Mapped[str] = mapped_column(Text, default="")
    # Sotuvga oid bo'lmagan postlar (tabrik, iqtibos) ostiga qo'yiladigan qisqa imzo, masalan @Hilolnashr_qoqon
    signature_html: Mapped[str] = mapped_column(Text, default="", server_default="")
    keywords: Mapped[str] = mapped_column(Text, default="")
    # Filial menejerlari: sotuv postlarini o'z filiali uchun bot orqali tasdiqlaydi
    manager_phones: Mapped[str] = mapped_column(Text, default="", server_default="")
    manager_ids: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # {telegram id: telefon kaliti}
    manager_seen: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # {telegram id: oxirgi faollik vaqti}
    branch_approval: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    sync_edits: Mapped[bool] = mapped_column(Boolean, default=True)
    sync_deletes: Mapped[bool] = mapped_column(Boolean, default=True)
    silent: Mapped[bool] = mapped_column(Boolean, default=False)
    latin: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")  # postlar lotin yozuvida
    # To'liq nusxa (masalan, "Hilol Nashr (lotin)"): har bir post o'zgarishsiz, filtr va so'rovsiz
    mirror: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    latin_style: Mapped[str] = mapped_column(String(5), default="new", server_default="new")  # new: ö ğ ş ç; old: oʻ gʻ sh ch
    region: Mapped[str] = mapped_column(String(20), default="", server_default="")  # bo'lim: toshkent | vodiy | voha | ""
    bio_vars: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # kanal tavsifi uchun: filial, sahifa, murojaat, guruh


class Rule(Base):
    """Admin oddiy til bilan yozgan qoida yoki istisno."""

    __tablename__ = "rules"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    text: Mapped[str] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class SourcePost(Base):
    """Manba kanaldagi bitta post (albom bo'lsa, bir nechta xabar)."""

    __tablename__ = "source_posts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, index=True)
    msg_ids: Mapped[list] = mapped_column(JSON)  # albomdagi tartib bo'yicha
    grouped_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    text: Mapped[str] = mapped_column(Text, default="")
    text_hash: Mapped[str] = mapped_column(String(64), default="")
    cta_start_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    block_type: Mapped[str | None] = mapped_column(String(10), nullable=True)  # contact | signature | none
    media_ids: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # {xabar id: media id}
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Seen(Base):
    """Qayta ishlashga olingan manba xabar. Birlamchi kalit takrorni baza darajasida taqiqlaydi:
    bitta xabar ikki marta (yoki ikki jarayonda) kelsa ham faqat bir marta ko'chiriladi."""

    __tablename__ = "seen_messages"
    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    msg_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)


class Delivery(Base):
    """Xarita: manba post -> filial kanaldagi nusxa."""

    __tablename__ = "deliveries"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    post_id: Mapped[int] = mapped_column(ForeignKey("source_posts.id"), index=True)
    target_id: Mapped[int] = mapped_column(ForeignKey("targets.id"), index=True)
    # pending (tasdiq kutmoqda) | sent | skipped | rejected | failed | deleted
    status: Mapped[str] = mapped_column(String(10), default="pending")
    reason: Mapped[str] = mapped_column(Text, default="")
    target_msg_ids: Mapped[list] = mapped_column(JSON, default=list)
    # Admin navbatda qo'lda tuzatgan bo'lsa: kesish qatori (-1 = kesilmasin) va yakun turi
    cut_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    closing: Mapped[str | None] = mapped_column(String(10), nullable=True)  # contact | signature | none
    # Asl post o'rniga chiqadigan matn (masalan, yakshanba ish tartibi: "do'konimiz ochiq" / "dam olish kuni")
    override_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Menejer tasdiqlagan, Telegram'ning "Отправить позже" bo'limida turgan nusxa (status "scheduled")
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    scheduled: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # {"ids": [...rejadagi xabar id], "text": "..."}
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Decision(Base):
    """Adminning qo'lda qabul qilgan qarori: o'xshash post kelganda qayta so'ralmaydi."""

    __tablename__ = "decisions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    target_id: Mapped[int] = mapped_column(ForeignKey("targets.id"), index=True)
    text: Mapped[str] = mapped_column(Text)
    send: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Event(Base):
    """Jurnal: agent nima qildi va nega."""

    __tablename__ = "events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(30))
    detail: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class StatChannel(Base):
    __tablename__ = "stats_channel"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    target_id: Mapped[int] = mapped_column(ForeignKey("targets.id"), index=True)
    subscribers: Mapped[int] = mapped_column(Integer)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Subscriber(Base):
    """Kanal obunachisi (unikal auditoriyani hisoblash uchun).

    Maxfiylik uchun Telegram ID ning o'zi emas, qaytarib bo'lmaydigan xeshi saqlanadi:
    bir odam ikki kanalda bo'lsa xeshlar mos keladi, lekin kimligini tiklab bo'lmaydi.
    """

    __tablename__ = "subscribers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    target_id: Mapped[int] = mapped_column(ForeignKey("targets.id"), index=True)
    user_hash: Mapped[str] = mapped_column(String(64), index=True)


class StatPost(Base):
    __tablename__ = "stats_post"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    delivery_id: Mapped[int] = mapped_column(ForeignKey("deliveries.id"), index=True)
    views: Mapped[int] = mapped_column(Integer)
    reach: Mapped[float | None] = mapped_column(Float, nullable=True)  # views / subscribers
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


engine = create_async_engine(settings.database_url)

# ---------- bitta nusxa qulfi ----------
# Railway yangilanayotganda eski va yangi nusxa bir necha soniya birga ishlaydi. Ikkalasi bitta Telegram
# sessiyasi bilan ulansa, Telegram sessiyani bekor qiladi. Postgres advisory lock: Telegram'ga faqat qulfni
# ushlagan nusxa ulanadi; eski nusxa o'chganda (ulanishi yopilganda) qulf o'zi bo'shaydi.
INSTANCE_LOCK_ID = 727001
_lock_conn = None


async def hold_instance_lock(timeout: float = 600, on_wait=None) -> bool:
    """Qulfni oladi va jarayon tugaguncha ushlab turadi. SQLite'da (bitta nusxa) darhol True."""
    import asyncio

    from sqlalchemy import text

    global _lock_conn
    if _lock_conn is not None or not engine.url.get_backend_name().startswith("postgres"):
        return True
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        conn = await engine.connect()
        try:
            got = (await conn.execute(text(f"SELECT pg_try_advisory_lock({INSTANCE_LOCK_ID})"))).scalar()
        except Exception:
            await conn.close()
            raise
        if got:
            _lock_conn = conn
            return True
        await conn.close()
        if loop.time() > deadline:
            return False
        if on_wait:
            on_wait()
        await asyncio.sleep(5)
Session = async_sessionmaker(engine, expire_on_commit=False)


def _migrate(conn) -> None:
    """Mavjud jadvallarga keyin qo'shilgan ustunlarni qo'shadi (create_all buni qilmaydi)."""
    from sqlalchemy import inspect, text

    wanted = {
        "source_posts": {"media_ids": "JSON", "block_type": "VARCHAR(10)"},
        "deliveries": {"cut_line": "INTEGER", "closing": "VARCHAR(10)", "override_text": "TEXT", "scheduled_at": "TIMESTAMP WITH TIME ZONE", "scheduled": "JSON"},
        "targets": {
            "signature_html": "TEXT DEFAULT '' NOT NULL", "manager_phones": "TEXT DEFAULT '' NOT NULL",
            "manager_ids": "JSON", "manager_seen": "JSON", "latin": "BOOLEAN DEFAULT FALSE NOT NULL", "latin_style": "VARCHAR(5) DEFAULT 'new' NOT NULL", "mirror": "BOOLEAN DEFAULT FALSE NOT NULL", "branch_approval": "BOOLEAN DEFAULT FALSE NOT NULL",
            "region": "VARCHAR(20) DEFAULT '' NOT NULL", "bio_vars": "JSON",
        },
    }
    inspector = inspect(conn)
    for table, columns in wanted.items():
        if not inspector.has_table(table):
            continue
        have = {c["name"] for c in inspector.get_columns(table)}
        for name, sql_type in columns.items():
            if name not in have:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}"))


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_migrate)


async def log(kind: str, detail: str = "") -> None:
    async with Session() as s:
        s.add(Event(kind=kind, detail=detail))
        await s.commit()
