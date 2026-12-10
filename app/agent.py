"""Agentning ishlash holati: Telegram akkaunt, hodisalar, panel orqali kirish/almashtirish."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import logging

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select, update
from telethon import TelegramClient, errors, events
from telethon.sessions import StringSession

from . import stats
from .config import settings
from .db import Account, Session, Setting, Target, log as db_log
from .pipeline import Pipeline

log = logging.getLogger(__name__)


def _fernet() -> Fernet:
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(settings.secret_key.encode()).digest()))


def encrypt(text: str) -> str:
    return _fernet().encrypt(text.encode()).decode()


def decrypt(token: str) -> str | None:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        return None


def _code_hint(sent_type) -> str:
    """Telegram tasdiqlash kodini qayerga yuborganini tushuntiradi."""
    name = type(sent_type).__name__
    if name == "SentCodeTypeApp":
        return "Kod Telegram ilovasiga yuborildi: \"Telegram\" nomli rasmiy chatni (arxiv va boshqa qurilmalarda ham) tekshiring."
    if name in ("SentCodeTypeSms", "SentCodeTypeFragmentSms", "SentCodeTypeFirebaseSms"):
        return "Kod SMS orqali yuborildi."
    if name == "SentCodeTypeEmailCode":
        return f"Kod akkauntga bog'langan emailga yuborildi ({getattr(sent_type, 'email_pattern', '')})."
    if name in ("SentCodeTypeCall", "SentCodeTypeFlashCall", "SentCodeTypeMissedCall"):
        return "Kod telefon qo'ng'irog'i orqali beriladi."
    if name == "SentCodeTypeSetUpEmailRequired":
        return "Telegram bu akkauntga kod yuborish uchun email ulashni talab qilyapti. QR orqali kiring."
    return f"Kod yuborildi ({name})."


class Agent:
    def __init__(self, source_username: str, notifier=None):
        self.source_username = source_username
        self.notifier = notifier
        self.client: TelegramClient | None = None
        self.pipeline: Pipeline | None = None
        self.status: dict = {"connected": False, "error": ""}
        self._start_lock = asyncio.Lock()
        self._stats_task: asyncio.Task | None = None
        self._watch_task: asyncio.Task | None = None
        self._login: dict | None = None  # panel orqali kirish jarayoni
        self._session: str | None = None  # joriy sessiya (manba almashganda qayta ulanish uchun)

    # ---------- ishga tushirish / to'xtatish ----------

    async def start_delayed(self, delay: int) -> None:
        """Ishga tushishdan oldin kutadi: eski nusxa sessiyani bo'shatib ulgurishi kerak."""
        if delay:
            self.status = {"connected": False, "error": f"Ishga tushmoqda… ({delay} soniya kutilmoqda)", "starting": True}
            await asyncio.sleep(delay)
        await self.start_from_storage()
        if self.notifier:
            if self.status["connected"]:
                await self.notifier.say("Agent ishga tushdi.")
            else:
                await self.notifier.say(f"Agent ishga tushmadi: {self.status['error']}")

    async def _lost(self, reason: str) -> None:
        """Sessiya yo'qoldi: holatni yangilaydi va adminga xabar beradi."""
        log.error("Telegram sessiyasi yo'qoldi: %s", reason)
        self.status = {"connected": False, "error": reason}
        await db_log("account_lost", reason)
        if self.notifier:
            await self.notifier.say(f"DIQQAT: agent Telegram akkauntdan uzildi. {reason} Panelda qayta kiring.")

    async def _watch(self, client: TelegramClient) -> None:
        """Har daqiqada sessiya tirikligini tekshiradi."""
        while True:
            await asyncio.sleep(60)
            try:
                if not client.is_connected():
                    await client.connect()
                alive = await client.is_user_authorized()
            except (errors.AuthKeyDuplicatedError, errors.AuthKeyUnregisteredError, errors.UserDeactivatedError):
                alive = False
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("Sessiyani tekshirib bo'lmadi (tarmoq?), keyinroq urinib ko'riladi", exc_info=True)
                continue
            if not alive and client is self.client:
                self._watch_task = None  # o'zini bekor qilmasligi uchun
                await self.stop()
                self._session = None
                await self._lost("Sessiya Telegram tomonidan bekor qilingan (boshqa qurilmadan tugatilgan yoki bir vaqtda ikki joydan ulangan).")
                return

    async def start_from_storage(self) -> None:
        """Bazadagi faol akkaunt, bo'lmasa .env dagi TG_SESSION_STRING bilan ishga tushadi."""
        async with Session() as s:
            acc = (await s.execute(select(Account).where(Account.active))).scalars().first()
        session = decrypt(acc.session_enc) if acc else None
        if acc and session is None:
            self.status = {"connected": False, "error": "Saqlangan sessiya o'qilmadi (SECRET_KEY o'zgargan). Qayta kiring."}
            return
        session = session or settings.session_string
        if not session:
            self.status = {"connected": False, "error": "Telegram akkaunt ulanmagan."}
            return
        await self.start(session)

    async def start(self, session: str) -> None:
        # Ketma-ket bajariladi: parallel ikki chaqiruv bitta sessiyada ikkita mijoz qoldirmasin
        # (ikkita mijoz har bir postni ikki martadan qabul qilardi)
        async with self._start_lock:
            await self._start(session)

    async def _start(self, session: str) -> None:
        from .db import hold_instance_lock

        def waiting() -> None:
            self.status = {"connected": False, "error": "Eski nusxa to'xtashi kutilmoqda (yangilanish)…", "starting": True}

        if not await hold_instance_lock(on_wait=waiting):
            # Boshqa nusxa hali ishlayapti: unga parallel ulanish sessiyani bekor qildiradi
            self.status = {"connected": False, "error": "Boshqa nusxa hali ishlayapti — Telegram'ga ulanilmadi. Railway'da faqat bitta nusxa qoldiring."}
            return
        await self.stop()
        client = TelegramClient(StringSession(session), settings.api_id, settings.api_hash)
        try:
            await client.connect()
            if not await client.is_user_authorized():
                await client.disconnect()
                self.status = {"connected": False, "error": "Sessiya eskirgan. Akkauntga qayta kiring."}
                return
            me = await client.get_me()
            source = await client.get_entity(self.source_username)
        except (errors.AuthKeyDuplicatedError, errors.AuthKeyUnregisteredError):
            await client.disconnect()
            self.status = {"connected": False, "error": "Sessiya Telegram tomonidan bekor qilingan. Akkauntga qayta kiring."}
            return
        except Exception as e:
            log.exception("Telegram'ga ulanib bo'lmadi")
            await client.disconnect()
            self.status = {"connected": False, "error": f"Telegram'ga ulanib bo'lmadi: {e}"}
            return

        pipeline = Pipeline(client, source, self.notifier, premium=bool(me.premium))

        @client.on(events.NewMessage(chats=source))
        async def _new(event):
            if event.message.grouped_id is None:  # albomlar pastda alohida ushlanadi
                await pipeline.on_new([event.message])

        @client.on(events.Album(chats=source))
        async def _album(event):
            await pipeline.on_new(list(event.messages))

        @client.on(events.MessageEdited(chats=source))
        async def _edit(event):
            await pipeline.on_edit(event.message)

        @client.on(events.MessageDeleted(chats=source))
        async def _delete(event):
            await pipeline.on_delete(event.chat_id, list(event.deleted_ids))

        self.client, self.pipeline, self._session = client, pipeline, session
        if self.notifier:
            self.notifier.pipeline = pipeline
        self._stats_task = asyncio.create_task(stats.run(client))
        self._watch_task = asyncio.create_task(self._watch(client))
        asyncio.create_task(self._catch_up(pipeline))  # o'chiq turgan paytda tushgan postlar
        self._poll_task = asyncio.create_task(self._poll(pipeline))
        name = " ".join(x for x in (me.first_name, me.last_name) if x)
        self.status = {
            "connected": True, "error": "", "name": name, "username": me.username or "",
            "phone": "+" + me.phone[:5] + "…" + me.phone[-2:] if me.phone else "",
            "id": me.id, "premium": bool(me.premium), "source": self.source_username,
        }
        log.info("Akkaunt ulandi: %s (premium=%s); manba: %s", name, bool(me.premium), self.source_username)
        await db_log("account_started", name)

    async def _catch_up(self, pipeline: Pipeline) -> None:
        try:
            await pipeline.cleanup_empty_posts()
        except Exception:
            log.exception("Bo'sh postlarni tozalab bo'lmadi")
        try:
            await pipeline.fix_holiday_texts()
        except Exception:
            log.exception("Bayram matnlarini tuzatib bo'lmadi")
        try:
            n = await pipeline.catch_up()
            if n and self.notifier:
                more = (f" Eng oxirgisi kanallarga odatdagidek chiqdi, qolgan {n - 1} tasi filial menejerlaridan so'raldi."
                        if n > 1 else " U odatdagidek qayta ishlandi.")
                await self.notifier.say(f"Agent o'chiq turgan paytda bosh kanalga {n} ta post tushgan ekan.{more}")
        except Exception:
            log.exception("O'tkazib yuborilgan postlarni tekshirib bo'lmadi")
        # Akkaunt huquqlarini tekshirish: muammo bo'lsa bosh adminga aytiladi
        try:
            problems = await self.check_targets()
            if getattr(pipeline.source, "left", False):
                problems.insert(0, f"Agent akkaunti @{self.source_username} kanaliga obuna emas. Postlar baribir har daqiqada tekshiriladi, lekin tahrir va o'chirish sinxronlanmaydi — obuna bo'ling.")
            if problems:
                self.status["problems"] = problems
                if self.notifier:
                    await self.notifier.say("Agent akkauntida muammo bor:\n\n" + "\n".join("• " + p for p in problems))
        except Exception:
            log.exception("Huquqlarni tekshirib bo'lmadi")

    async def _poll(self, pipeline: Pipeline) -> None:
        """Har daqiqada bosh kanalni o'zi tekshiradi.

        Telegram yangi post haqida xabar bermasa ham (akkaunt kanalga obuna emas, ulanish
        uzilgan va h.k.) post ko'chiriladi. Takrorga qarshi qulf tufayli ikki marta chiqmaydi.
        """
        while True:
            await asyncio.sleep(60)
            try:
                await pipeline.catch_up()
                await pipeline.resolve_scheduled()  # vaqti kelib chiqqan "Отправить позже" postlari
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("Bosh kanalni tekshirib bo'lmadi, keyinroq urinib ko'riladi", exc_info=True)

    async def stop(self) -> None:
        for task in (self._stats_task, self._watch_task, getattr(self, "_poll_task", None)):
            if task and task is not asyncio.current_task():
                task.cancel()
        self._stats_task = self._watch_task = self._poll_task = None
        if self.client:
            await self.client.disconnect()
        self.client = self.pipeline = None
        if self.notifier:
            self.notifier.pipeline = None

    async def load_source(self) -> None:
        """Panelda saqlangan manba kanal bo'lsa, seed.json dagisining o'rniga shuni oladi."""
        async with Session() as s:
            row = await s.get(Setting, "source")
        if row and row.value:
            self.source_username = row.value

    async def set_source(self, username: str) -> str:
        """Manba kanalni almashtiradi va agentni qayta ulaydi. Xato matni yoki bo'sh satr."""
        username = username.strip().removeprefix("https://t.me/").lstrip("@")
        if not username:
            return "Kanal username'ini kiriting."
        if self.client:
            try:
                entity = await self.client.get_entity(username)
            except Exception as e:
                return f"Kanal topilmadi (@{username}): {e}"
            if not getattr(entity, "broadcast", False):
                return f"@{username} kanal emas."
            if getattr(entity, "left", False):
                return f"Agent akkaunti @{username} kanaliga obuna emas. Avval obuna bo'ling — aks holda yangi postlar kelmaydi."
        async with Session() as s:
            row = await s.get(Setting, "source")
            if row:
                row.value = username
            else:
                s.add(Setting(key="source", value=username))
            await s.commit()
        self.source_username = username
        await db_log("source_changed", username)
        if self._session:
            await self.start(self._session)
            return self.status.get("error", "")
        return ""

    async def check_targets(self) -> list[str]:
        """Faol kanallarning qaysilarida akkaunt post joylay olmaydi."""
        if not self.pipeline:
            return []
        async with Session() as s:
            targets = list((await s.execute(select(Target).where(Target.active))).scalars())
        return [p for p in [await self.pipeline.check_target(t.username) for t in targets] if p]

    # ---------- panel orqali kirish ----------

    async def begin_login(self, phone: str) -> str:
        """Telegram'ga tasdiqlash kodi so'rovini yuboradi. Xato matni yoki bo'sh satr."""
        if not settings.secret_from_env:
            return "Avval SECRET_KEY o'zgaruvchisini o'rnating — usiz sessiya qayta ishga tushganda yo'qoladi."
        await self.cancel_login()
        client = TelegramClient(StringSession(), settings.api_id, settings.api_hash)
        try:
            await client.connect()
            sent = await client.send_code_request(phone)
        except errors.FloodWaitError as e:
            await client.disconnect()
            return f"Telegram kutishni so'radi: {e.seconds} soniyadan keyin urinib ko'ring."
        except Exception as e:
            await client.disconnect()
            return f"Kod yuborilmadi: {e}"
        self._login = {
            "mode": "code", "client": client, "phone": phone, "hash": sent.phone_code_hash,
            "need_password": False, "hint": _code_hint(sent.type), "error": "",
        }
        return ""

    async def begin_qr(self) -> str:
        """QR orqali kirishni boshlaydi (kod kelmasa ishlatiladi)."""
        if not settings.secret_from_env:
            return "Avval SECRET_KEY o'zgaruvchisini o'rnating — usiz sessiya qayta ishga tushganda yo'qoladi."
        await self.cancel_login()
        client = TelegramClient(StringSession(), settings.api_id, settings.api_hash)
        try:
            await client.connect()
            qr = await client.qr_login()
        except Exception as e:
            await client.disconnect()
            return f"QR yaratilmadi: {e}"
        self._login = {"mode": "qr", "client": client, "qr": qr, "need_password": False, "hint": "", "error": ""}
        self._login["task"] = asyncio.create_task(self._qr_wait(self._login))
        return ""

    async def _qr_wait(self, st: dict) -> None:
        """QR skanerlanishini kutadi; har 30 soniyada eskirgan QR yangilanadi (jami ~5 daqiqa)."""
        for _ in range(10):
            try:
                await st["qr"].wait()
                await self._complete(st["client"])
                return
            except asyncio.TimeoutError:
                try:
                    await st["qr"].recreate()
                except Exception as e:
                    st["error"] = f"QR yangilanmadi: {e}"
                    return
            except errors.SessionPasswordNeededError:
                st["need_password"] = True
                return
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.exception("qr login")
                st["error"] = f"Kirib bo'lmadi: {e}"
                return
        st["error"] = "QR muddati tugadi. Qaytadan boshlang."

    def qr_svg(self) -> str:
        if not self._login or self._login.get("mode") != "qr":
            return ""
        import segno

        return segno.make(self._login["qr"].url, error="m").svg_inline(scale=6, border=2)

    @property
    def login_hint(self) -> str:
        return self._login.get("hint", "") if self._login else ""

    @property
    def login_error(self) -> str:
        return self._login.get("error", "") if self._login else ""

    @property
    def login_step(self) -> str:
        if not self._login:
            return "phone"
        if self._login["need_password"]:
            return "password"
        return "qr" if self._login.get("mode") == "qr" else "code"

    async def cancel_login(self) -> None:
        if self._login:
            task = self._login.get("task")
            if task and task is not asyncio.current_task():
                task.cancel()
            await self._login["client"].disconnect()
            self._login = None

    async def finish_login(self, code: str = "", password: str = "") -> str:
        """Kod (va kerak bo'lsa 2FA parol) bilan kirishni yakunlaydi. Xato matni yoki bo'sh satr."""
        if not self._login:
            return "Kirish jarayoni boshlanmagan."
        st = self._login
        client = st["client"]
        try:
            if st["need_password"]:
                await client.sign_in(password=password)
            else:
                await client.sign_in(st["phone"], code.strip(), phone_code_hash=st["hash"])
        except errors.SessionPasswordNeededError:
            st["need_password"] = True
            return ""
        except (errors.PhoneCodeInvalidError, errors.PhoneCodeEmptyError):
            return "Kod noto'g'ri."
        except errors.PhoneCodeExpiredError:
            await self.cancel_login()
            return "Kod eskirgan. Qaytadan boshlang."
        except errors.PasswordHashInvalidError:
            return "Ikki bosqichli parol noto'g'ri."
        except Exception as e:
            return f"Kirib bo'lmadi: {e}"
        return await self._complete(client)

    async def _complete(self, client: TelegramClient) -> str:
        """Kirish muvaffaqiyatli: sessiyani shifrlab saqlaydi va agentni shu akkauntda ishga tushiradi."""
        me = await client.get_me()
        session = client.session.save()
        await client.disconnect()
        self._login = None
        async with Session() as s:
            await s.execute(update(Account).values(active=False))
            s.add(Account(
                name=" ".join(x for x in (me.first_name, me.last_name) if x),
                phone=me.phone or "", session_enc=encrypt(session), premium=bool(me.premium), active=True,
            ))
            await s.commit()
        await self.start(session)
        return self.status.get("error", "")

    async def logout(self) -> None:
        """Sessiyani Telegram'da ham bekor qiladi va akkauntni uzadi."""
        if self.client:
            try:
                await self.client.log_out()
            except Exception:
                log.exception("log_out")
        await self.stop()
        self._session = None
        async with Session() as s:
            await s.execute(update(Account).values(active=False))
            await s.commit()
        self.status = {"connected": False, "error": "Telegram akkaunt ulanmagan."}
