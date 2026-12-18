"""Butun oqim soxta Telegram va soxta AI bilan: albom, istisno, tahrir, media almashtirish, o'chirish."""
import asyncio
import json
from types import SimpleNamespace as NS

from sqlalchemy import select

from app import ai, pipeline, rules as fallback
from app.db import Delivery, Session, SourcePost, Target, init_db

CHAT = -100777


def mk(i, text, grouped=None, photo_id=None):
    photo = NS(id=photo_id) if photo_id else None
    return NS(id=i, chat_id=CHAT, message=text, entities=[], grouped_id=grouped, photo=photo,
              document=None, media=f"media-{photo_id}" if photo_id else None)


class Client:
    def __init__(self, store):
        self.store, self.sent, self.edits, self.deleted, self.n = store, [], [], [], 500

    async def get_messages(self, src, ids=None, limit=None, min_id=0):
        if ids is not None:
            return [self.store.get(i) for i in ids]
        found = sorted((m for m in self.store.values() if m.id > min_id), key=lambda m: -m.id)
        return found[: limit or 100]

    async def send_message(self, target, text, **k):
        self.n += 1
        self.sent.append((target, text, None))
        return NS(id=self.n)

    async def send_file(self, target, file, caption=None, **k):
        out = []
        for _ in file if isinstance(file, list) else [file]:
            self.n += 1
            out.append(NS(id=self.n))
        self.sent.append((target, caption, file))
        return out if isinstance(file, list) else out[0]

    async def edit_message(self, target, msg_id, text, file=None, **k):
        self.edits.append((target, msg_id, text, file))

    async def delete_messages(self, target, ids):
        self.deleted.append((target, ids))


class Bot:
    def __init__(self):
        self.msgs = []

    async def say(self, text, buttons=None):
        self.msgs.append(text)

    async def ask(self, delivery_id, target, text, reason, skipped):
        self.msgs.append(("ask", delivery_id, skipped))

    async def ask_branch(self, delivery_id, target, text, local=False):
        self.msgs.append(("branch", delivery_id, target.username))
        if local:
            self.msgs.append(("local", delivery_id, target.username))


async def fake_analyze(text, targets, rules, examples=None):
    if "Manzillarimiz" in text:
        kind, line = "contact", 2
    elif "@hilolnashr" in text:
        kind, line = "signature", text.split("\n").index("@hilolnashr")
    else:
        kind, line = "none", None
    return ai.Analysis(
        block_type=kind, cta_start_line=line,
        decisions=[ai.TargetDecision(target_id=t.id, send="Toshkent" not in text, confidence=0.95, reason="sinov") for t in targets],
    )


async def scenario(monkeypatch):
    monkeypatch.setattr(ai, "analyze", fake_analyze)
    await init_db()
    seed = json.load(open("seed.json", encoding="utf-8"))
    async with Session() as s:
        from sqlalchemy import delete

        from app.db import Setting

        await s.execute(delete(Setting))  # boshqa testlar qoldirgan sozlamalar ta'sir qilmasin
        for t in seed["targets"]:
            s.add(Target(**{**t, "username": "p_" + t["username"]}))
        await s.commit()
        mine = {t.id for t in (await s.execute(select(Target).where(Target.username.like("p_%")))).scalars()}
    store = {}
    c, b = Client(store), Bot()
    p = pipeline.Pipeline(c, "manba", b, premium=False)
    only = lambda rows: [r for r in rows if r[0].startswith("p_")]

    # albom: ikkala filialga, aloqa bloki almashgan holda
    album = [mk(1, "Yangi kitob\nNarxi 39 000\nManzillarimiz\n@hilol", grouped=7, photo_id=11), mk(2, "", grouped=7, photo_id=12)]
    store.update({m.id: m for m in album})
    await p.on_new(album)
    sent = only(c.sent)
    assert len(sent) == 2 and len(sent[0][2]) == 2
    assert "@hilol\n" not in sent[0][1][0] and "Manzillarimiz" not in sent[0][1][0] and "Buyurtma berish uchun" in sent[0][1][0]
    await p.on_new(album)
    assert len(only(c.sent)) == 2  # takror kelgan xabar qayta yuborilmaydi

    # faqat bitta filialga tegishli yangilik: yuborilmaydi, adminga xabar boradi
    store[3] = mk(3, "Toshkent filiali bugun ishlamaydi")
    await p.on_new([store[3]])
    assert len(only(c.sent)) == 2  # boshqa (Toshkent) filialga tegishli: Qo'qon/Marg'ilon kanallariga chiqmaydi
    async with Session() as s:
        skipped = (await s.execute(select(Delivery).where(Delivery.status == "skipped", Delivery.target_id.in_(mine)))).scalars().first()
    assert await p.publish(skipped.id) and len(only(c.sent)) == 3  # admin "baribir yuborish"

    # matn tahriri
    store[1] = mk(1, "Yangi kitob\nNarxi 35 000\nManzillarimiz\n@hilol", grouped=7, photo_id=11)
    await p.on_edit(store[1])
    edits = only(c.edits)
    assert len(edits) == 2 and "35 000" in edits[0][2] and edits[0][3] is None
    await p.on_edit(store[1])
    assert len(only(c.edits)) == 2  # o'zgarishsiz hodisa e'tiborsiz

    # media almashtirish: albomning izohsiz ikkinchi rasmi
    store[2] = mk(2, "", grouped=7, photo_id=99)
    await p.on_edit(store[2])
    edits = only(c.edits)
    assert len(edits) == 4 and edits[2][3] == "media-99" and edits[2][2] == ""
    # izohli rasm almashganda matn saqlanadi
    store[1] = mk(1, "Yangi kitob\nNarxi 35 000\nManzillarimiz\n@hilol", grouped=7, photo_id=55)
    await p.on_edit(store[1])
    edits = only(c.edits)
    assert len(edits) == 6 and edits[4][3] == "media-55" and "35 000" in edits[4][2] and "Buyurtma" in edits[4][2]

    # tabrik posti: faqat imzo almashadi, to'liq aloqa bloki qo'shilmaydi
    store[4] = mk(4, "Juma muborak!\n\n@hilolnashr", photo_id=40)
    n = len(only(c.sent))
    await p.on_new([store[4]])
    greet = only(c.sent)[n:]
    assert len(greet) == 2
    assert greet[0][1] == "Juma muborak!\n\n@p_Hilol_qoqon_test"  # imzo berilmagan: kanal username'i
    assert "Buyurtma" not in greet[1][1] and "+998" not in greet[1][1] and "@hilolnashr" not in greet[1][1]
    # filialning o'z imzosi berilgan bo'lsa, o'sha qo'yiladi; tahrirda ham saqlanadi
    async with Session() as s:
        t = (await s.execute(select(Target).where(Target.username == "p_Hilol_qoqon_test"))).scalars().first()
        t.signature_html = "@Hilolnashr_qoqon"
        await s.commit()
        qoqon_id_early = t.id
    store[4] = mk(4, "Juma ayyomi muborak!\n\n@hilolnashr", photo_id=40)
    k = len(only(c.edits))
    await p.on_edit(store[4])
    assert only(c.edits)[k][2] == "Juma ayyomi muborak!\n\n@Hilolnashr_qoqon"
    # imzosiz post: oxiriga filial imzosi qo'shiladi
    store[5] = mk(5, "Ilm olish har bir musulmonga farzdir.")
    n = len(only(c.sent))
    await p.on_new([store[5]])
    assert only(c.sent)[n][1] == "Ilm olish har bir musulmonga farzdir.\n\n@Hilolnashr_qoqon"

    # xotira: admin "baribir yuborish" degan postga o'xshashi qayta so'ralmaydi
    async with Session() as s:
        from app.db import Decision

        before = len(list((await s.execute(select(Decision))).scalars()))
    store[7] = mk(7, "Toshkent kitob ko'rgazmasi ertaga boshlanadi")
    await p.on_new([store[7]])
    async with Session() as s:
        asked = (await s.execute(select(Delivery).where(Delivery.target_id.in_(mine), Delivery.status == "skipped").order_by(Delivery.id.desc()))).scalars().first()
    n, q = len(only(c.sent)), len(b.msgs)
    assert await p.approve(asked.id) and len(only(c.sent)) == n + 1
    store[8] = mk(8, "Toshkent kitob ko'rgazmasi ertaga boshlanadi!")  # deyarli bir xil matn
    await p.on_new([store[8]])
    async with Session() as s:
        last = list((await s.execute(select(Delivery).where(Delivery.target_id == asked.target_id).order_by(Delivery.id.desc()).limit(1))).scalars())[0]
        assert len(list((await s.execute(select(Decision))).scalars())) == before + 1
    assert last.status == "sent" and last.reason == "Avvalgi qaroringiz bo'yicha"
    # rad etilgan qaror ham eslab qolinadi: o'xshash post jim o'tkazib yuboriladi
    other = next(i for i in mine if i != asked.target_id)
    async with Session() as s:
        d8 = (await s.execute(select(Delivery).where(Delivery.target_id == other).order_by(Delivery.id.desc()))).scalars().first()
    await p.reject(d8.id)
    q = len(b.msgs)
    store[9] = mk(9, "Toshkent kitob ko'rgazmasi ertaga boshlanadi")
    await p.on_new([store[9]])
    async with Session() as s:
        d9 = (await s.execute(select(Delivery).where(Delivery.target_id == other).order_by(Delivery.id.desc()))).scalars().first()
    assert d9.status == "skipped" and d9.reason == "Avvalgi qaroringiz bo'yicha"
    assert ("ask", d9.id, True) not in b.msgs  # bu kanal uchun so'ralmadi

    # AI ishlamasa: zaxira qoidalar ishlaydi, qolipga mos post avtomatik chiqadi
    async def broken(text, targets, rules, examples=None):
        ai.last_error = "Anthropic hisobida mablag' tugagan."
        return None

    monkeypatch.setattr(ai, "analyze", broken)
    store[6] = mk(6, "Yangi «Sabr» kitobi\nNarxi: 45 000 so'm\n\n📍 Манзилларимиз\nСотиб олиш учун:\n+998712175999\n@hilolnashr", photo_id=60)
    n = len(only(c.sent))
    await p.on_new([store[6]])
    out = only(c.sent)[n:]
    assert len(out) == 2 and out[0][1].startswith("Yangi «Sabr» kitobi\nNarxi: 45 000 so'm\n\nBuyurtma berish uchun")
    assert "Манзилларимиз" not in out[0][1] and "@hilolnashr" not in out[0][1]
    async with Session() as s:
        from app.db import Event

        d = (await s.execute(select(Delivery).where(Delivery.target_id.in_(mine)).order_by(Delivery.id.desc()))).scalars().first()
        assert d.status == "sent" and d.reason.startswith("AI'siz qoidalar")
        ev = (await s.execute(select(Event).where(Event.kind == "ai_failed"))).scalars().first()
        assert ev is not None and "mablag' tugagan" in ev.detail  # tafsilot faqat jurnalda
    # filialga xos e'lon: o'sha filial kanaliga o'zi chiqadi, boshqalarga chiqmaydi va so'ralmaydi
    store[20] = mk(20, "Марғилондаги дўконимиз бугун ва эртага ишламайди\n\n@hilolnashr")
    n, q = len(only(c.sent)), len(b.msgs)
    await p.on_new([store[20]])
    async with Session() as s:
        ds = {d.target_id: d for d in (await s.execute(select(Delivery).where(Delivery.target_id.in_(mine)).order_by(Delivery.id.desc()).limit(2))).scalars()}
        names = {t.id: t.username for t in (await s.execute(select(Target).where(Target.id.in_(mine)))).scalars()}
    marg = next(d for tid, d in ds.items() if "margilon" in names[tid])
    qoq = next(d for tid, d in ds.items() if "qoqon" in names[tid])
    out = only(c.sent)[n:]
    assert len(out) == 1 and out[0][0] == "p_Hilol_margilon_test" and marg.status == "sent"
    assert qoq.status == "skipped" and qoq.reason == "Post boshqa filialga tegishli"
    assert not any(isinstance(m, tuple) and m[1] in (qoq.id, marg.id) for m in b.msgs[q:])  # hech kimdan so'ralmadi

    # AI'siz, qolipga mos kelmagan uzun post: so'raladi
    store[10] = mk(10, "Bugun nashriyotimizda katta yangilik. " * 12)
    n = len(only(c.sent))
    await p.on_new([store[10]])
    assert len(only(c.sent)) == n
    monkeypatch.setattr(ai, "analyze", fake_analyze)

    # navbatda qo'lda tuzatish: admin kesish joyi va yakun turini o'zgartiradi
    store[17] = mk(17, "Diqqat, e'lon\nTafsilot birinchi\nTafsilot ikkinchi\nЖонли эфир\n\n@hilolnashr")
    await p.on_new([store[17]])
    async with Session() as s:
        d17 = (await s.execute(select(Delivery).where(Delivery.target_id == qoqon_id_early).order_by(Delivery.id.desc()))).scalars().first()
        post17, t17 = await s.get(SourcePost, d17.post_id), await s.get(Target, d17.target_id)
    assert d17.status == "pending"
    assert pipeline.preview_text(post17, t17, d17) == "Diqqat, e'lon\nTafsilot birinchi\nTafsilot ikkinchi\nЖонли эфир\n\n@Hilolnashr_qoqon"
    await p.adjust(d17.id, 2, "none")
    async with Session() as s:
        d17 = await s.get(Delivery, d17.id)
    assert pipeline.preview_text(post17, t17, d17) == "Diqqat, e'lon\nTafsilot birinchi"
    n = len(only(c.sent))
    assert await p.publish(d17.id)
    assert only(c.sent)[n][1] == "Diqqat, e'lon\nTafsilot birinchi"
    await p.adjust(d17.id, -1, "contact")  # yuborilgan postga ta'sir qilmaydi
    async with Session() as s:
        assert (await s.get(Delivery, d17.id)).cut_line == 2

    # bitta post ikki marta bir vaqtda kelsa (ikki ulanish, qayta yetkazish) — faqat bir marta ko'chiriladi
    store[30] = mk(30, "Poyga sinovi\n\n@hilolnashr", photo_id=300)
    n = len(only(c.sent))
    await asyncio.gather(p.on_new([store[30]]), p.on_new([store[30]]), p.on_new([store[30]]))
    assert len(only(c.sent)) == n + 2  # ikki filialga bittadan, takrorsiz
    async with Session() as s:
        same = [x for x in (await s.execute(select(SourcePost).where(SourcePost.chat_id == CHAT))).scalars() if 30 in x.msg_ids]
    assert len(same) == 1
    # bitta nusxa uchun "Yuborish" ikki marta bir vaqtda bosilsa — bitta xabar chiqadi
    store[31] = mk(31, "Tanlov e'loni\nЖонли эфирда ғолиблар\n\n@hilolnashr")
    await p.on_new([store[31]])
    async with Session() as s:
        d31 = (await s.execute(select(Delivery).where(Delivery.target_id.in_(mine), Delivery.status == "pending").order_by(Delivery.id.desc()))).scalars().first()
    n = len(only(c.sent))
    async with Session() as s:  # shu post shu kanal uchun eski, kutib qolgan nusxa
        stale = Delivery(post_id=d31.post_id, target_id=d31.target_id, status="pending", reason="eski so'rov")
        s.add(stale)
        await s.commit()
        stale_id = stale.id
    results = await asyncio.gather(p.publish(d31.id), p.publish(d31.id))
    async with Session() as s:
        assert (await s.get(Delivery, stale_id)).status == "rejected"  # yuborilgach eski so'rov navbatdan chiqadi
    assert sorted(results) == [False, True] and len(only(c.sent)) == n + 1

    # vakansiya: faqat bosh kanal uchun — filiallarga chiqmaydi va hech kimdan so'ralmaydi
    store[11] = mk(11, "🟢 Қадоқловчи аёл-қизларни ишга қабул қиламиз!\n📩 Ариза юбориш учун профилга ёзинг\n\n@hilolnashr")
    n, q = len(only(c.sent)), len(b.msgs)
    await p.on_new([store[11]])
    assert len(only(c.sent)) == n
    async with Session() as s:
        d11 = list((await s.execute(select(Delivery).where(Delivery.target_id.in_(mine)).order_by(Delivery.id.desc()).limit(2))).scalars())
    assert all(d.status == "skipped" and d.reason.startswith("Faqat bosh kanal uchun") for d in d11)
    assert not any(isinstance(m, tuple) and m[1] in {d.id for d in d11} for m in b.msgs[q:])  # adminga ham kelmadi

    # filial tasdig'i: faqat yangi nashr / "tez kunda" posti menejerga boradi
    async with Session() as s:
        t = (await s.execute(select(Target).where(Target.username == "p_Hilol_qoqon_test"))).scalars().first()
        t.branch_approval = True
        await s.commit()
        qoqon_id = t.id
    # oddiy sotuv posti filial tasdig'i yoqilgan kanalga ham kutmasdan chiqadi
    store[16] = mk(16, "«Odob» kitobi sotuvda\nNarxi 30 000\nManzillarimiz\n@hilol", photo_id=71)
    n = len(only(c.sent))
    await p.on_new([store[16]])
    assert len(only(c.sent)) == n + 2
    store[12] = mk(12, "Yangi «Ilm» kitobi nashrdan chiqdi\nNarxi 50 000\nManzillarimiz\n@hilol", photo_id=70)
    n = len(only(c.sent))
    await p.on_new([store[12]])
    assert len(only(c.sent)) == n + 1  # faqat Marg'ilon; Qo'qon menejer tasdig'ini kutadi
    async with Session() as s:
        d12 = (await s.execute(select(Delivery).where(Delivery.target_id == qoqon_id).order_by(Delivery.id.desc()))).scalars().first()
    assert d12.status == "pending" and d12.reason == "Filial tasdig'i kutilmoqda"
    assert ("branch", d12.id, "p_Hilol_qoqon_test") in b.msgs
    assert await p.publish(d12.id) and len(only(c.sent)) == n + 2  # menejer "Kanalga joylash" ni bosdi
    store[13] = mk(13, "Ramazon muborak!\n\n@hilolnashr")
    n = len(only(c.sent))
    await p.on_new([store[13]])
    assert len(only(c.sent)) == n + 2  # tabrik posti tasdiqsiz ikkala filialga

    # qo'lda qayta yuborish: "yuborilgan" yoki o'tkazib yuborilgan nusxa ham tanlangan kanalga chiqadi
    async with Session() as s:
        skipped_any = (await s.execute(select(Delivery).where(Delivery.target_id.in_(mine), Delivery.status == "skipped"))).scalars().first()
    n = len(only(c.sent))
    assert await p.resend(skipped_any.post_id, skipped_any.target_id) and len(only(c.sent)) == n + 1
    assert await p.resend(skipped_any.post_id, skipped_any.target_id) and len(only(c.sent)) == n + 2  # ataylab ikkinchi marta

    # postni qaytarib olish: filiallardan o'chadi
    async with Session() as s:
        post12 = d12.post_id
    k = len(only(c.deleted))
    assert await p.recall(post12) >= 2 and len(only(c.deleted)) == k + 2
    async with Session() as s:
        left = list((await s.execute(select(Delivery).where(Delivery.post_id == post12, Delivery.status == "sent"))).scalars())
    assert not left and await p.recall(post12) == 0

    # favqulodda to'xtatish: yangi post chiqmaydi, navbatga tushadi, so'ralmaydi
    await pipeline.set_paused(True)
    store[14] = mk(14, "Shanba muborak!\n\n@hilolnashr")
    n, q = len(only(c.sent)), len(b.msgs)
    await p.on_new([store[14]])
    async with Session() as s:
        d14 = (await s.execute(select(Delivery).where(Delivery.target_id == qoqon_id).order_by(Delivery.id.desc()))).scalars().first()
    assert len(only(c.sent)) == n and d14.status == "pending" and d14.reason == "Favqulodda to'xtatish yoqilgan"
    assert not any(isinstance(m, tuple) and m[1] == d14.id for m in b.msgs[q:])
    await pipeline.set_paused(False)
    assert not await pipeline.is_paused()
    store[15] = mk(15, "Yakshanba muborak!\n\n@hilolnashr")
    await p.on_new([store[15]])
    assert len(only(c.sent)) == n + 2

    # o'chirish
    k = len(only(c.deleted))
    # bosh kanalda post hali bor: noto'g'ri "o'chirildi" signali nusxalarga tegmaydi
    await p.on_delete(CHAT, [1, 2])
    assert len(only(c.deleted)) == k
    del store[1], store[2]  # endi haqiqatan o'chirildi
    await p.on_delete(CHAT, [1, 2])
    deleted = only(c.deleted)[k:]
    assert len(deleted) == 2 and len(deleted[0][1]) == 2
    async with Session() as s:
        post = (await s.execute(select(SourcePost).where(SourcePost.chat_id == CHAT))).scalars().first()
        assert post.deleted


def test_full_flow(monkeypatch):
    asyncio.run(scenario(monkeypatch))


def test_migration_adds_missing_column():
    from sqlalchemy import create_engine, inspect, text

    from app.db import _migrate

    eng = create_engine("sqlite://")
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE source_posts (id INTEGER PRIMARY KEY)"))
        conn.execute(text("CREATE TABLE targets (id INTEGER PRIMARY KEY)"))
        conn.execute(text("INSERT INTO targets (id) VALUES (1)"))
        _migrate(conn)
        _migrate(conn)  # ikkinchi marta xatosiz o'tadi
        assert conn.execute(text("SELECT signature_html FROM targets")).scalar() == ""
        assert "block_type" in {c["name"] for c in inspect(conn).get_columns("source_posts")}
        assert "media_ids" in {c["name"] for c in inspect(conn).get_columns("source_posts")}


def test_rules_find_block():
    assert fallback.find_block("✨ Жума муборак!\n\n@hilolnashr") == ("signature", 2)
    sale = "📕 Yangi kitob\n\n👉 Нархи: 39 000 сўм\n\n📍 Манзилларимиз\n\n✅ Сайт орқали буюртма бериш\n\nСотиб олиш учун:\n@hilol_reception\n+998712175999\n\n✅ «Hilol» иловаси орқали сотиб олсангиз, ҳар сафар 1% бонусга эга бўласиз.\n\n@hilolnashr"
    assert fallback.find_block(sale) == ("contact", 4)
    assert fallback.find_block("Ilm olish farzdir.") == ("none", None)
    assert fallback.find_block("@hilolnashr") == ("none", None)  # birinchi qator har doim mazmun
    # mazmun ichidagi "manzil" so'zi blok boshlanishi emas
    assert fallback.find_block("Kitobning manzili — qalb.\nDavomi bor.\n\n@hilolnashr") == ("signature", 3)


def test_rules_relevance():
    from types import SimpleNamespace as T

    targets = [T(id=1, keywords="Qo'qon"), T(id=2, keywords="Marg'ilon, Margilon")]
    general = fallback.analyze("Yangi kitob chiqdi\n\n@hilolnashr", targets)
    assert all(d.send and d.confidence >= 0.8 for d in general.decisions)
    local = fallback.analyze("Qo'qon filialimiz bugun ishlamaydi\n\n@hilolnashr", targets)
    assert local.for_target(1).send and local.for_target(1).scope == "own"
    assert not local.for_target(2).send and local.for_target(2).scope == "other"


def test_rules_real_post_shapes():
    """Haqiqiy kanaldagi post qoliplari: filialga xos e'lon va bosh do'kon tadbiri."""
    from types import SimpleNamespace as T

    targets = [T(id=1, name="Qo'qon filiali", keywords="Qo'qon"), T(id=2, name="Marg'ilon", keywords=""), T(id=3, name="Namangan do'koni", keywords="")]
    closed = "✨ Бугун ва эртага Намангандаги дўконимиз ишламайди\n\n⏺ Бошқа дўконларимиз одатдаги тартибда ишлайди.\n\n📍 Манзилларимиз\n\n@hilolnashr"
    a = fallback.analyze(closed, targets)
    assert a.for_target(3).send and a.for_target(3).scope == "own"  # Namangan menejeridan so'raladi
    assert not a.for_target(1).send and a.for_target(1).scope == "other"  # qolganlariga chiqmaydi, so'ralmaydi
    assert not a.for_target(2).send and a.for_target(2).scope == "other"
    # do'kon so'zisiz, ish tartibi so'zi bilan ham taniydi
    w = fallback.analyze("Марғилонда бугун ва эртага ишламаймиз\n\n@hilolnashr", targets)
    assert w.for_target(2).scope == "own" and w.for_target(1).scope == "other"
    # kirillcha yozilgan shahar lotincha nomlangan kanalga mos keladi
    b = fallback.analyze("Қўқондаги дўконимиз янги манзилга кўчди\n\n@hilolnashr", targets)
    assert b.for_target(1).scope == "own" and b.for_target(2).scope == "other"
    # bosh do'kondagi tadbir: hech bir filialga avtomatik chiqmaydi
    event = "Марҳамат, навбатдаги илм мажлисига ташриф буюринг! 😊\n\n📆 17 ноябрь 14:00\n\n📍 «Hilol-Nashr» бош дўкони\n\n@hilolnashr"
    c = fallback.analyze(event, targets)
    assert all(not d.send and d.confidence < 0.8 and d.scope == "head" for d in c.decisions)
    # kitob tavsifidagi shahar nomi va umumiy "do'konlarimizdan" so'zi — oddiy sotuv posti
    sale = "🔥 Имом Бухорий ҳазратларининг ҳаёти ҳақидаги асар. Муаллиф Тошкентда яшаган.\n📚 Китобни дўконларимиздан сотиб олинг.\n👉 Нархи: 43 000 сўм\n\n📍 Манзилларимиз\n📞 +998712175999\n@hilolnashr"
    d = fallback.analyze(sale, targets)
    assert d.block_type == "contact" and all(x.send and x.confidence >= 0.8 and x.scope == "general" for x in d.decisions)


def test_ask_words():
    from app.pipeline import DEFAULT_SKIP_WORDS, ask_word_in

    assert ask_word_in("📩Ариза юбориш учун:\n@hilolnashrhr", DEFAULT_SKIP_WORDS) == "ариза юбориш"
    assert ask_word_in("Жума муборак!", DEFAULT_SKIP_WORDS) == ""
    assert ask_word_in("Вакансия", "") == ""


def test_phone_keys():
    from app.pipeline import phone_key, phone_keys

    assert phone_key("+998 90 939-29-27") == phone_key("998909392927") == phone_key("909392927") == "909392927"
    assert phone_key("12345") == ""
    assert phone_keys("+998 90 939 29 27, 91-765-43-21\n") == {"909392927"} | ({"917654321"} if phone_key("91-765-43-21") else set())


def test_bot_manager_binding_and_permissions():
    """Menejer faqat o'z raqamini ulashib bog'lanadi va faqat o'z filiali postini tasdiqlay oladi."""
    from types import SimpleNamespace as NS2

    from app.adminbot import AdminBot

    class Ev:
        def __init__(self, sender, contact=None, text="", data=b""):
            self.sender_id, self.raw_text, self.data = sender, text, data
            self.message = NS2(contact=contact, message="Yangi post")
            self.out, self.answers = [], []

        async def respond(self, text, buttons=None):
            self.out.append(text)

        async def answer(self, text, alert=False):
            self.answers.append(text)

        async def get_message(self):
            return self.message

        async def edit(self, text, **k):
            self.out.append(text)

    class Pipe:
        def __init__(self):
            self.calls = []

        async def publish(self, i):
            self.calls.append(("publish", i))
            return True

        async def approve(self, i):
            self.calls.append(("approve", i))
            return True

        async def approve_spaced(self, i):  # menejer: «Navbat bilan joylash»
            self.calls.append(("spaced", i))
            return True, None

        async def reject(self, i, remember=True):
            self.calls.append(("reject", i, remember))

    async def run():
        await init_db()
        async with Session() as s:
            a = Target(name="Bog' A", username="bind_a", manager_phones="+998 90 111 22 33")
            b = Target(name="Bog' B", username="bind_b", manager_phones="+998 91 444 55 66")
            s.add_all([a, b])
            post = SourcePost(chat_id=-9, msg_ids=[1], text="Yangi kitob")
            s.add(post)
            await s.flush()
            da = Delivery(post_id=post.id, target_id=a.id, status="pending")
            dbb = Delivery(post_id=post.id, target_id=b.id, status="pending")
            s.add_all([da, dbb])
            await s.commit()
            ids = (a.id, da.id, dbb.id)
        bot = AdminBot()
        sent = []

        async def fake_send(user_ids, text, buttons=None):
            sent.append((list(user_ids), text))
            return len(list(user_ids))

        bot.send = fake_send
        bot.pipeline = Pipe()
        # begona odamning raqamini ulashish rad etiladi
        e1 = Ev(500, contact=NS2(user_id=999, phone_number="+998901112233"))
        await bot._bind(e1)
        # ro'yxatda yo'q raqam
        e2 = Ev(501, contact=NS2(user_id=501, phone_number="+998930000000"))
        await bot._bind(e2)
        # to'g'ri raqam: A filialiga bog'lanadi va kutayotgan posti keladi
        e3 = Ev(502, contact=NS2(user_id=502, phone_number="998901112233"))
        await bot._bind(e3)
        async with Session() as s:
            bound = (await s.get(Target, ids[0])).manager_ids
        # o'z filiali postini joylaydi (xotirasiz), begona filialnikini — yo'q
        ok = Ev(502, data=f"ok:{ids[1]}".encode())
        await bot._on_click(ok)
        await bot._on_click(Ev(502, data=f"q:{ids[1]}".encode()))  # navbat bilan joylash
        foreign = Ev(502, data=f"ok:{ids[2]}".encode())
        await bot._on_click(foreign)
        admin = Ev(777, data=f"no:{ids[2]}".encode())
        await bot._on_click(admin)
        return e1.out, e2.out, e3.out, bound, bot.pipeline.calls, foreign.answers, sent, ids

    e1, e2, e3, bound, calls, foreign, sent, ids = asyncio.run(run())
    assert "o'z raqamingizni" in e1[0] and "biriktirilmagan" in e2[0] and "Bog' A" in e3[0]
    assert bound == {"502": "901112233"}
    assert calls == [("publish", ids[1]), ("spaced", ids[1]), ("reject", ids[2], True)]
    assert foreign == ["Ruxsat yo'q"]
    assert any(u == [502] and "Kutmoqda" in t for u, t in sent)  # bog'langach kutayotgan post yuborildi


def test_branch_words_default():
    from app.pipeline import DEFAULT_BRANCH_WORDS, ask_word_in

    assert ask_word_in("🎉 «Таъвилот ал-Қуръон» китобининг 17–18-жузи нашр қилинди", DEFAULT_BRANCH_WORDS)
    assert ask_word_in("Тез кунда барча филиалларимизда сотувда бўлади", DEFAULT_BRANCH_WORDS)
    assert not ask_word_in("✨ «Кифоя» – фиқҳ илмини ўрганмоқчи бўлганлар учун\n👉 Нархи: 345 000 сўм", DEFAULT_BRANCH_WORDS)


def test_reset_stuck_deliveries():
    async def run():
        await init_db()
        async with Session() as s:
            t = Target(name="Stuck", username="stuck_1")
            post = SourcePost(chat_id=-55, msg_ids=[1], text="x")
            s.add_all([t, post])
            await s.flush()
            d = Delivery(post_id=post.id, target_id=t.id, status="sending")
            s.add(d)
            await s.commit()
            did = d.id
        await pipeline.reset_stuck()
        async with Session() as s:
            return await s.get(Delivery, did)

    d = asyncio.run(run())
    assert d.status == "failed" and "uzildi" in d.reason


def test_agent_start_is_serialized(monkeypatch):
    """Parallel ikki start() chaqiruvi navbat bilan bajariladi (bir vaqtda ikkita mijoz ochilmaydi)."""
    from app.agent import Agent

    a = Agent("manba")
    running, peak, order = 0, 0, []

    async def fake_start(session):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.01)
        order.append(session)
        running -= 1

    monkeypatch.setattr(a, "_start", fake_start)

    async def run():
        await asyncio.gather(a.start("s1"), a.start("s2"), a.start("s3"))

    asyncio.run(run())
    assert peak == 1 and sorted(order) == ["s1", "s2", "s3"]


def test_branch_post_overrides_ai(monkeypatch):
    """AI hammaga yuborsin desa ham, filialga xos e'lon faqat o'sha filialga chiqadi (haqiqiy post matni)."""
    from types import SimpleNamespace as T

    from app.pipeline import Pipeline

    real = "✨ Бугун ва эртага Қўқондаги дўконимиз ишламайди\n\n⏺ Бошқа дўконларимиз одатдаги тартибда ишлайди.\n\n📍 Манзилларимиз\n\n@hilolnashr"

    async def ai_says_everyone(text, targets, rules, examples=None):
        return ai.Analysis(block_type="contact", cta_start_line=4,
                           decisions=[ai.TargetDecision(target_id=t.id, send=True, confidence=0.95, reason="umumiy") for t in targets])

    monkeypatch.setattr(ai, "analyze", ai_says_everyone)
    store = {}
    c = Client(store)

    async def run():
        from sqlalchemy import update

        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            # nom o'zbekcha ʻ belgisi bilan, kalit so'zsiz
            s.add_all([Target(name="Qoʻqon filiali", username="ov_qoqon"), Target(name="Margʻilon filiali", username="ov_marg"),
                       Target(name="Farg'ona", username="ov_farg")])
            await s.commit()
        store[901] = mk(901, real)
        await Pipeline(c, "manba", Bot(), premium=False).on_new([store[901]])

    asyncio.run(run())
    sent = [x for x in c.sent if x[0].startswith("ov_")]
    assert [x[0] for x in sent] == ["ov_qoqon"]
    assert "Қўқондаги дўконимиз ишламайди" in sent[0][1] and "Манзилларимиз" not in sent[0][1]


def test_catch_up_after_downtime(monkeypatch):
    """Agent o'chiq paytida tushgan postlar qayta ishga tushganda ko'chiriladi — bir martadan, eskilari emas."""
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import update

    from app.pipeline import Pipeline

    monkeypatch.setattr(ai, "analyze", fake_analyze)
    chat, store = -100888, {}

    def post(i, text, hours_ago=0.1, grouped=None):
        m = mk(i, text, grouped=grouped, photo_id=i)
        m.chat_id, m.date = chat, datetime.now(timezone.utc) - timedelta(hours=hours_ago)
        store[i] = m
        return m

    c, bot = Client(store), Bot()

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            s.add(Target(name="CU", username="cu_1"))
            s.add(Target(name="CU-M", username="cu_m", manager_ids={"7909": "1"}))
            await s.commit()
        p = Pipeline(c, "manba", bot, premium=False)
        p.source_chat_id = chat
        post(9, "Agent ulanishidan oldingi eski post\n\n@hilolnashr")
        first = await p.catch_up()  # yangi manba: boshlang'ich nuqta belgilanadi, eski post ko'chirilmaydi
        # Telegram xabar bermagan (akkaunt obuna emas) post ham keyingi tekshiruvda ko'chiriladi
        post(10, "Birinchi post\n\n@hilolnashr")
        polled = await p.catch_up()
        assert polled == 1
        post(11, "O'chiq paytda tushgan post\n\n@hilolnashr")
        post(12, "Albom boshi\n\n@hilolnashr", grouped=5)
        post(13, "", grouped=5)
        post(14, "Juda eski post\n\n@hilolnashr", hours_ago=40)
        live = post(15, "")  # "Live stream started" — tizim xabari, eng oxirgi bo'lsa ham hisobga olinmaydi
        live.action, live.photo, live.media = NS(), None, None
        second = await p.catch_up()
        third = await p.catch_up()  # takror chaqiruv hech narsa yubormaydi
        return first, second, third

    first, second, third = asyncio.run(run())
    sent = [x for x in c.sent if x[0] == "cu_1"]
    assert (first, second, third) == (0, 2, 0)
    # birinchi post + uzilishdan keyingi eng oxirgi post (albom); undan oldingisi avtomatik chiqmaydi
    assert len(sent) == 2
    assert any(isinstance(x[2], list) and len(x[2]) == 2 for x in sent)  # albom butunligicha
    assert not any("O'chiq paytda" in str(x[1]) for x in c.sent)
    asks = [m for m in bot.msgs if isinstance(m, tuple)]
    assert ("local", asks[0][1], "cu_m") in asks or any(m[0] == "local" and m[2] == "cu_m" for m in asks)  # menejerdan so'raldi
    assert any(m[0] == "ask" for m in asks)  # menejersiz kanal — admindan
    assert not any(w in (x[1] if isinstance(x[1], str) else x[1][0]) for x in sent for w in ("Juda eski", "oldingi eski"))


def test_head_store_post_goes_to_managers_and_discounts_publish(monkeypatch):
    """Bosh do'kon posti: menejeri bor filialda menejerdan, yo'q filialda admindan so'raladi.
    Chegirma e'loni bitta do'konga tegishli bo'lmasa — so'ramasdan hammaga."""
    from sqlalchemy import update

    from app.pipeline import Pipeline

    async def no_ai(text, targets, rules, examples=None):
        return None

    monkeypatch.setattr(ai, "analyze", no_ai)
    event = ("#устозлар_билан_мутолаа\n\n✨ «Тафсири Ҳилол» китоби ҳақидаги суҳбатга ташриф буюринг!\n\n"
             "📆 Тадбир эртага 14:00 да бошланади.\n\n📍 «Hilol-Nashr» бош дўкони\n\n@hilolnashr")
    sale = ("🔥 Барча китобларга 20% чегирма! " + "Ажойиб имконият, улгуриб қолинг. " * 12 + "\n\n@hilolnashr")
    local_sale = "🔥 Қўқондаги дўконимизда 20% чегирма\n\n@hilolnashr"
    store, bot = {}, Bot()
    c = Client(store)

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            s.add_all([Target(name="Qo'qon H", username="hd_qoqon", manager_ids={"7101": "1"}),
                       Target(name="Andijon H", username="hd_andijon")])
            await s.commit()
        p = Pipeline(c, "manba", bot, premium=False)
        for i, text in ((951, event), (952, sale), (953, local_sale)):
            store[i] = mk(i, text)
            await p.on_new([store[i]])
        async with Session() as s:
            rows = list((await s.execute(select(Delivery).order_by(Delivery.id.desc()).limit(6))).scalars())
            names = {t.id: t.username for t in (await s.execute(select(Target))).scalars()}
        return {(names[d.target_id], d.post_id): d for d in rows}

    ds = asyncio.run(run())
    by = {}
    for (name, pid), d in ds.items():
        by.setdefault(pid, {})[name] = d
    ev, sl, ls = (by[k] for k in sorted(by))
    # tadbir: Qo'qon menejeridan so'raldi (admin navbatida ko'rinmaydi), Andijon (menejersiz) — admindan
    assert ev["hd_qoqon"].status == "pending" and ev["hd_qoqon"].reason == "Filial tasdig'i kutilmoqda"
    assert ("branch", ev["hd_qoqon"].id, "hd_qoqon") in bot.msgs
    assert ev["hd_andijon"].status == "pending" and ("ask", ev["hd_andijon"].id, False) in bot.msgs
    # umumiy chegirma: ikkalasiga so'ramasdan
    assert sl["hd_qoqon"].status == "sent" and sl["hd_andijon"].status == "sent"
    # bitta do'kondagi chegirma: faqat o'sha filialga
    assert ls["hd_qoqon"].status == "sent" and ls["hd_andijon"].status == "skipped"
    assert [x[0] for x in c.sent].count("hd_andijon") == 1


def test_link_preview_post_is_sent_as_text(monkeypatch):
    """Havola ko'rinishi (rasmli link preview) bor post fayl sifatida emas, matn sifatida yuboriladi."""
    from sqlalchemy import update
    from telethon.tl.types import MessageMediaWebPage, WebPageEmpty

    from app.pipeline import Pipeline, is_file, media_id

    monkeypatch.setattr(ai, "analyze", fake_analyze)
    m = mk(961, "Yangi kitob\nhilol.uz saytida\n\n@hilolnashr", photo_id=777)
    m.media = MessageMediaWebPage(webpage=WebPageEmpty(id=1))  # Telethon bunda ham m.photo ni qaytaradi
    assert not is_file(m) and media_id(m) is None
    store = {961: m}
    c = Client(store)

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            s.add(Target(name="LP", username="lp_1"))
            await s.commit()
        p = Pipeline(c, "manba", Bot(), premium=False)
        await p.on_new([m])
        # avval xato bergan nusxani qayta yuborish
        async with Session() as s:
            d = (await s.execute(select(Delivery).order_by(Delivery.id.desc()))).scalars().first()
            d.status, d.reason = "failed", "Telegram: Cannot use MessageMediaWebPage as file"
            await s.commit()
            pid = d.post_id
        return await p.retry_failed(pid)

    retried = asyncio.run(run())
    sent = [x for x in c.sent if x[0] == "lp_1"]
    assert len(sent) == 2 and all(x[2] is None for x in sent)  # send_message, fayl emas
    assert retried == (1, 1)


def test_event_and_live_posts_go_to_managers(monkeypatch):
    """Suhbat / jonli efir posti: menejeri bor filialda menejerdan, menejersiz filialda admindan so'raladi."""
    from sqlalchemy import update

    from app.pipeline import Pipeline

    monkeypatch.setattr(ai, "analyze", fake_analyze)
    live = "🔴 Ҳозир жонли эфирда устозлар билан суҳбат. Томоша қилинг!\n\n@hilolnashr"
    store, bot = {971: mk(971, live)}, Bot()
    c = Client(store)

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            s.add_all([Target(name="EV-M", username="ev_m", manager_ids={"7201": "1"}), Target(name="EV-N", username="ev_n")])
            await s.commit()
        await Pipeline(c, "manba", bot, premium=False).on_new([store[971]])
        async with Session() as s:
            rows = list((await s.execute(select(Delivery).order_by(Delivery.id.desc()).limit(2))).scalars())
            names = {t.id: t.username for t in (await s.execute(select(Target))).scalars()}
        return {names[d.target_id]: d for d in rows}

    ds = asyncio.run(run())
    assert not [x for x in c.sent if x[0].startswith("ev_")]  # hech qayerga o'zi chiqmadi
    assert ds["ev_m"].reason == "Filial tasdig'i kutilmoqda" and ("branch", ds["ev_m"].id, "ev_m") in bot.msgs
    assert ds["ev_n"].status == "pending" and ("ask", ds["ev_n"].id, False) in bot.msgs


def test_admin_asks_all_managers(monkeypatch):
    """Admin postni barcha menejerlarga yuboradi: chiqqan kanal va menejersiz filial o'tkazib yuboriladi."""
    from sqlalchemy import update

    from app.pipeline import Pipeline

    store, bot = {}, Bot()
    c = Client(store)

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            a = Target(name="AM-A", username="am_a", manager_ids={"7301": "1"})
            b = Target(name="AM-B", username="am_b", manager_ids={"7302": "2"})
            n = Target(name="AM-N", username="am_n")
            post = SourcePost(chat_id=-71, msg_ids=[1], text="Yangi kitob\n\n@hilolnashr")
            s.add_all([a, b, n, post])
            await s.flush()
            s.add(Delivery(post_id=post.id, target_id=b.id, status="sent"))  # B ga allaqachon chiqqan
            failed = Delivery(post_id=post.id, target_id=a.id, status="failed", reason="xato")
            s.add(failed)
            await s.commit()
            ids = (post.id, a.id, failed.id)
            b = await s.get(Target, b.id)
        p = Pipeline(c, "manba", bot, premium=False)
        only_b = await p.ask_managers(ids[0], b.id)  # B ga allaqachon chiqqan: so'rov yo'q
        assert only_b == (0, 0) and not bot.msgs
        res = await p.ask_managers(ids[0])
        async with Session() as s:
            d = await s.get(Delivery, ids[2])
        return res, d, ids

    (asked, without), d, ids = asyncio.run(run())
    assert (asked, without) == (1, 1)
    assert d.status == "pending" and d.reason == "Filial tasdig'i kutilmoqda"  # eski xato nusxa qayta ishlatildi
    assert [m for m in bot.msgs if isinstance(m, tuple) and m[0] == "branch"] == [("branch", ids[2], "am_a")]


def test_discount_beats_event_words_and_presentation_is_event(monkeypatch):
    """Haqiqiy postlar: suhbat munosabati bilan umumiy chegirma — hammaga; taqdimot boshlandi — menejerlardan."""
    from sqlalchemy import update

    from app.pipeline import Pipeline

    monkeypatch.setattr(ai, "analyze", fake_analyze)
    sale = ("🎉 «Тафсири Ҳилол» асари 10% чегирмада!\n\n✨ Бугун лойиҳанинг навбатдаги сонида китоб ҳақида суҳбат бўлиб ўтади.\n\n"
            "❗ Чегирма фақат бугун барча дўконларимизда амал қилади.\n\n👉 Нархи: 798 000 – 718 000 сўм\n\n📍 Манзилларимиз\n\n"
            "Сотиб олиш учун:\n✍️ @hilol_reception\n📞 +998712175999\n\n@hilolnashr")
    show = "📣 «Далоилул хойрот» китобининг тақдимоти бошланди\n\n🌐 YouTube орқали томоша қилинг\n\n@hilolnashr"
    store, bot = {981: mk(981, sale), 982: mk(982, show)}, Bot()
    c = Client(store)

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            s.add(Target(name="DS", username="ds_1", manager_ids={"7401": "1"}))
            await s.commit()
        p = Pipeline(c, "manba", bot, premium=False)
        await p.on_new([store[981]])
        await p.on_new([store[982]])

    asyncio.run(run())
    sent = [x for x in c.sent if x[0] == "ds_1"]
    assert len(sent) == 1 and "10% чегирмада" in sent[0][1]
    assert any(m[0] == "branch" and m[2] == "ds_1" for m in bot.msgs if isinstance(m, tuple))


def test_uncertain_posts_go_to_manager_not_admin(monkeypatch):
    """Matnsiz post: menejeri bor filialda menejerdan, menejersiz filialda admindan so'raladi."""
    from sqlalchemy import update

    from app.pipeline import Pipeline

    monkeypatch.setattr(ai, "analyze", fake_analyze)
    store, bot = {991: mk(991, "", photo_id=991)}, Bot()
    c = Client(store)

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            s.add_all([Target(name="UN-M", username="un_m", manager_ids={"7501": "1"}), Target(name="UN-N", username="un_n")])
            await s.commit()
        await Pipeline(c, "manba", bot, premium=False).on_new([store[991]])
        async with Session() as s:
            rows = list((await s.execute(select(Delivery).order_by(Delivery.id.desc()).limit(2))).scalars())
            names = {t.id: t.username for t in (await s.execute(select(Target))).scalars()}
        return {names[d.target_id]: d for d in rows}

    ds = asyncio.run(run())
    m, n = ds["un_m"], ds["un_n"]
    assert m.reason == "Filial tasdig'i kutilmoqda" and ("branch", m.id, "un_m") in bot.msgs
    assert not any(isinstance(x, tuple) and x[0] == "ask" and x[1] == m.id for x in bot.msgs)  # adminga kelmadi
    assert n.status == "pending" and any(isinstance(x, tuple) and x[0] == "ask" and x[1] == n.id for x in bot.msgs)


def test_split_album_is_sent_whole_once(monkeypatch):
    """Telegram albomni bo'laklab bersa ham 6 rasm bitta albom bo'lib, bir marta chiqadi."""
    from sqlalchemy import update

    from app.pipeline import Pipeline

    monkeypatch.setattr(ai, "analyze", fake_analyze)
    cap = "🎉 «Ал-Камил» дарслиги қайта нашр қилинди\n\n👉 Нархи: 55 000 сўм\n\n📍 Манзилларимиз\n\n@hilolnashr"
    album = [mk(1001, cap, grouped=88, photo_id=1001)] + [mk(1001 + k, "", grouped=88, photo_id=1001 + k) for k in range(1, 6)]
    store = {m.id: m for m in album}
    bot = Bot()
    c = Client(store)

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            s.add_all([Target(name="AL-1", username="al_1", manager_ids={"7601": "1"}), Target(name="AL-2", username="al_2")])
            await s.commit()
        p = Pipeline(c, "manba", bot, premium=False)
        await asyncio.gather(p.on_new(album[:1]), p.on_new(album[1:]))  # ikki bo'lak, bir vaqtda

    asyncio.run(run())
    sent = [x for x in c.sent if x[0].startswith("al_")]
    assert sorted(x[0] for x in sent) == ["al_1", "al_2"]
    assert all(isinstance(x[2], list) and len(x[2]) == 6 for x in sent)  # 6 rasm, butun
    assert not [m for m in bot.msgs if isinstance(m, tuple) and m[2] in ("al_1", "al_2")]  # "matnsiz post" so'rovi yo'q


def test_republish_fixes_old_partial_album(monkeypatch):
    """Eski xato: albomning 1 rasmi chiqqan, bo'lagi alohida post. Qayta yuborish butun albomni chiqaradi."""
    from sqlalchemy import update

    from app.pipeline import Pipeline

    album = [mk(1101, "Albom matni\n\n@hilolnashr", grouped=99, photo_id=1101)] + [mk(1101 + k, "", grouped=99, photo_id=1101 + k) for k in range(1, 6)]
    store = {m.id: m for m in album}
    c = Client(store)

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            t = Target(name="RP", username="rp_1")
            main = SourcePost(chat_id=CHAT, msg_ids=[1101], grouped_id=99, text="Albom matni\n\n@hilolnashr", block_type="signature", cta_start_line=2)
            part = SourcePost(chat_id=CHAT, msg_ids=[1102, 1103, 1104, 1105, 1106], grouped_id=99, text="")
            s.add_all([t, main, part])
            await s.flush()
            s.add(Delivery(post_id=main.id, target_id=t.id, status="sent", target_msg_ids=[5000]))
            stray = Delivery(post_id=part.id, target_id=t.id, status="pending", reason="Filial tasdig'i kutilmoqda")
            s.add(stray)
            await s.commit()
            ids = (main.id, stray.id)
        p = Pipeline(c, "manba", Bot(), premium=False)
        res = await p.republish(ids[0])
        stray_ok = await p.publish(ids[1])
        async with Session() as s:
            return res, stray_ok, (await s.get(Delivery, ids[1])).status

    (ok, total), stray_ok, stray_status = asyncio.run(run())
    sent = [x for x in c.sent if x[0] == "rp_1"]
    assert (ok, total) == (1, 1) and len(sent) == 1 and len(sent[0][2]) == 6
    assert ("rp_1", [5000]) in c.deleted  # eski 1 rasmli nusxa o'chirildi
    assert stray_ok is False and stray_status == "rejected"  # bo'lak alohida chiqmaydi


def test_city_name_inside_other_words_is_not_branch_post():
    """Haqiqiy post: "Имом ат-Термизий жоме масжиди" — Termiz filialiga tegishli emas; tadbir hisoboti filiallarga chiqmaydi."""
    from types import SimpleNamespace as T

    from app.pipeline import DEFAULT_SKIP_WORDS, ask_word_in

    report = ("✨ «Тафсири Ҳилол» китоби ҳақида суҳбат бўлиб ўтди\n\n"
              "Тадбирга Имом ат-Термизий жоме масжиди имом-хатиби устоз Яҳё домла меҳмон бўлдилар.\n\n"
              "Суҳбат Қуръони Карим тиловати ва дуолар билан якунига етди.\n\n@hilolnashr")
    targets = [T(id=1, name="Hilol Nashr Termiz", keywords="Termiz, Термиз"), T(id=2, name="Qo'qon", keywords="Qo'qon")]
    a = fallback.analyze(report, targets)
    assert all(d.scope == "general" for d in a.decisions)  # Termizga xos emas
    assert ask_word_in(report, DEFAULT_SKIP_WORDS)  # o'tgan tadbir hisoboti — faqat bosh kanal uchun
    closed = fallback.analyze("Термиздаги дўконимиз бугун ишламайди\n\n@hilolnashr", targets)
    assert closed.for_target(1).scope == "own" and closed.for_target(2).scope == "other"


def test_latin_channel_gets_transliterated_post(monkeypatch):
    """Lotin sozlamasi yoqilgan kanalga post lotin yozuvida, boshqasiga kirillda chiqadi."""
    from sqlalchemy import update

    from app.pipeline import Pipeline

    monkeypatch.setattr(ai, "analyze", fake_analyze)
    text = "✨ Кунни Қуръон билан бошланг\n👉 Нархи: 78 000 сўм\nManzillarimiz\n@hilolnashr"
    store = {1201: mk(1201, text, photo_id=1201)}
    c = Client(store)

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            s.add_all([Target(name="LT", username="lt_lat", latin=True, latin_style="old", template_html="Буюртма учун: +998 90 000 00 00"),
                       Target(name="LN", username="lt_new", latin=True, template_html="Буюртма учун: +998 90 000 00 00"),
                       Target(name="CY", username="lt_cyr", template_html="Буюртма учун: +998 90 000 00 00")])
            await s.commit()
        await Pipeline(c, "manba", Bot(), premium=False).on_new([store[1201]])

    asyncio.run(run())
    out = {x[0]: x[1] for x in c.sent if x[0].startswith("lt_")}
    assert out["lt_lat"] == "✨ Kunni Qurʼon bilan boshlang\n👉 Narxi: 78 000 soʻm\n\nBuyurtma uchun: +998 90 000 00 00"
    assert out["lt_cyr"].startswith("✨ Кунни Қуръон") and "Буюртма учун" in out["lt_cyr"]
    assert out["lt_new"] == "✨ Kunni Qurʼon bilan boşlang\n👉 Narxi: 78 000 söm\n\nBuyurtma uçun: +998 90 000 00 00"


def test_soon_word_needs_sale_context():
    """Haqiqiy post: sotuvdagi kitoblar ro'yxati, oxirida "Тез кунда ... нашр қилинади" — menejerni kutmaydi."""
    from app.pipeline import DEFAULT_BRANCH_WORDS, branch_word_in

    real = ("📚 Илмга чанқоқ талабалар учун устоз Ҳасанхон Яҳё Абдулмажид китоблари\n\n1. «Мавлид» – 50 000 сўм\n\n"
            "📍 Манзилларимиз\n\nСотиб олиш учун:\n✍️ @hilol_reception\n📞 +998712175999\n\n"
            "*Янгилик! Тез кунда устознинг иккита китоблари нашр қилинади. Саҳифамиздан узоқлашманг\n\n@hilolnashr")
    assert branch_word_in(real, DEFAULT_BRANCH_WORDS) == ""
    assert branch_word_in("Китоб тез кунда барча филиалларимизда сотувда бўлади", DEFAULT_BRANCH_WORDS) == "тез кунда"
    assert branch_word_in("«10 дақиқалик амаллар» китоби нашр қилинди", DEFAULT_BRANCH_WORDS) == "нашр қилинди"


def test_branch_event_goes_only_to_that_branch_without_asking(monkeypatch):
    """Haqiqiy e'lon: "Бухоро вилояти филиали билан ҳамкорликда ... ярмаркаси", ichida "Тадбир" so'zi.
    Buxoroga so'ramasdan chiqadi, qolganlariga chiqmaydi va hech kimdan so'ralmaydi."""
    from sqlalchemy import update

    from app.pipeline import Pipeline

    async def no_ai(*a, **k):
        return None

    monkeypatch.setattr(ai, "analyze", no_ai)
    text = ("📘 КИТОБ ЯРМАРКАСИ\n\n📅 24 ноябрь куни Мир Араб олий мадрасасида «Hilol Nashr» нашриёт-матбаасининг "
            "Бухоро вилояти филиали билан ҳамкорликда КИТОБЛАР САВДО ЯРМАРКАСИ бўлиб ўтади.\n\n"
            "📍 Манзил: Бухоро шаҳри, Абу Ҳафс Кабир кўчаси, 3-уй.\n\n📋 Тадбир меҳмони Қамариддин Бекмуҳаммад")
    store, bot = {1301: mk(1301, text, photo_id=1301)}, Bot()
    c = Client(store)

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            s.add_all([Target(name="Hilol Nashr | Buxoro", username="bx_b", keywords="Buxoro", manager_ids={"7701": "1"}),
                       Target(name="Hilol Nashr | Qo'qon", username="bx_q", keywords="Qo'qon", manager_ids={"7702": "1"}),
                       Target(name="Hilol Nashr | Jizzax", username="bx_j", keywords="Jizzax")])
            await s.commit()
        await Pipeline(c, "manba", bot, premium=True).on_new([store[1301]])

    asyncio.run(run())
    assert [x[0] for x in c.sent if x[0].startswith("bx_")] == ["bx_b"]
    assert not [m for m in bot.msgs if isinstance(m, tuple) and str(m[2]).startswith("bx_")]  # hech kimdan so'ralmadi


def test_partner_contacts_are_not_cut():
    """Hamkor tashkilot (Mir Arab) e'lonidagi telefon va havolalar kesilmaydi; bosh kanal kontaktlari kesiladi."""
    from app.textops import build_post

    partner = ("📘 КИТОБ ЯРМАРКАСИ\n\nҚўшимча саволлар учун:\n🟢 +99897 307 03-45\nрақами билан боғланишингиз мумкин.\n\n"
               "🍃 Дўстларингизга ҳам улашинг!!!\n✈️ https://t.me/Mirarabuz\n\n🔄 Бизни ижтимоий тармоқларда кузатинг\n🌐 mirarab.uz | 📷 instagram")
    kind, cut = fallback.find_block(partner)
    out = build_post(partner, [], cut, "[BUXORO]")[0]
    assert "+99897 307 03-45" in out and "https://t.me/Mirarabuz" in out and out.endswith("instagram\n\n[BUXORO]")
    own = "Китоб\n\n👉 Нархи: 42 000 сўм\n\n📍 Манзилларимиз\n\nСотиб олиш учун:\n✍️ @hilol_reception\n📞 +998712175999\n\n@hilolnashr"
    assert fallback.find_block(own) == ("contact", 4)  # "📍 Манзилларимиз" qatoridan


def test_mirror_channel_gets_every_post_unchanged_in_latin(monkeypatch):
    """To'liq nusxa kanali: vakansiya, filial e'loni, sotuv — hammasi kesilmasdan, yangi lotin alifbosida; tahrir ham."""
    from sqlalchemy import update

    from app.pipeline import Pipeline

    async def no_ai(*a, **k):
        return None

    monkeypatch.setattr(ai, "analyze", no_ai)
    sale = "✨ Шайх ҳазратлари ҳақида\n\n👉 Нархи: 42 000 сўм\n\n📍 Манзилларимиз\n\nСотиб олиш учун:\n✍️ @hilol_reception\n📞 +998712175999\n\n@hilolnashr"
    vacancy = "🟢 Ходимларни ишга қабул қиламиз!\n📩 Ариза юбориш учун ёзинг\n\n@hilolnashr"
    local = "✨ Бугун Қўқондаги дўконимиз ишламайди\n\n@hilolnashr"
    store = {1401: mk(1401, sale, photo_id=1401), 1402: mk(1402, vacancy), 1403: mk(1403, local)}
    bot = Bot()
    c = Client(store)

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            s.add_all([Target(name="Hilol Nashr (lotin)", username="mr_lat", mirror=True, latin=True, latin_style="new",
                              template_html="BU QO'SHILMASLIGI KERAK", manager_ids={"7801": "1"}),
                       Target(name="Qo'qon", username="mr_q", keywords="Qo'qon", template_html="Qo'qon bloki")])
            await s.commit()
        p = Pipeline(c, "manba", bot, premium=True)
        for i in (1401, 1402, 1403):
            await p.on_new([store[i]])
        store[1401] = mk(1401, sale.replace("42 000", "39 000"), photo_id=1401)
        await p.on_edit(store[1401])

    asyncio.run(run())
    mirror = [x[1] for x in c.sent if x[0] == "mr_lat"]
    assert len(mirror) == 3
    assert mirror[0] == ("✨ Şayx hazratlari haqida\n\n👉 Narxi: 42 000 söm\n\n📍 Manzillarimiz\n\nSotib oliş uçun:\n"
                         "✍️ @hilol_reception\n📞 +998712175999\n\n@hilolnashr")
    assert mirror[1].startswith("🟢 Xodimlarni işga qabul qilamiz!") and mirror[2].startswith("✨ Bugun Qöqondagi dökonimiz")
    assert not any("QO'SHILMASLIGI" in m for m in mirror)
    assert not [m for m in bot.msgs if isinstance(m, tuple) and m[2] == "mr_lat"]  # hech kimdan so'ralmadi
    edit = [e for e in c.edits if e[0] == "mr_lat"]
    assert len(edit) == 1 and "39 000 söm" in edit[0][2] and "@hilol_reception" in edit[0][2]


def test_mirror_channel_replaces_only_main_handle(monkeypatch):
    """Haqiqiy post: to'liq nusxa kanalida faqat @hilolnashr → @hilolnashr_uz, qolgani o'zgarmaydi (lotin)."""
    from sqlalchemy import update

    from app.pipeline import Pipeline

    async def no_ai(*a, **k):
        return None

    monkeypatch.setattr(ai, "analyze", no_ai)
    text = "✨ Ҳазрат илм аҳлига юксак ҳурмат кўрсатганлар\n\nАбдуҳаким домла Матқулов\n\n✅ «Ҳазратни хотирлаб» кўрсатувининг 12 сонидан\n\n@hilolnashr"
    store = {1501: mk(1501, text, photo_id=1501)}
    c = Client(store)

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            s.add(Target(name="Hilol Nashr (lotin)", username="mh_lat", mirror=True, latin=True, latin_style="new", signature_html="@hilolnashr_uz"))
            await s.commit()
        await Pipeline(c, "manba", Bot(), premium=True).on_new([store[1501]])

    asyncio.run(run())
    out = [x[1] for x in c.sent if x[0] == "mh_lat"]
    assert out == ["✨ Hazrat ilm ahliga yuksak hurmat körsatganlar\n\nAbduhakim domla Matqulov\n\n"
                   "✅ «Hazratni xotirlab» körsatuvining 12 sonidan\n\n@hilolnashr_uz"]


def test_condolence_only_to_mirror_channel(monkeypatch):
    """Haqiqiy ta'ziya posti: faqat to'liq nusxa (lotin) kanaliga; filiallarga chiqmaydi, hech kimdan so'ralmaydi."""
    from sqlalchemy import update

    from app.db import Setting
    from app.pipeline import Pipeline

    async def no_ai(*a, **k):
        return None

    monkeypatch.setattr(ai, "analyze", no_ai)
    text = ("Таъзия\n\nIslom.uz порталининг ривожига кўп йиллар хизмат қилган Абу Муслим (Адҳам Атажанов)нинг вафоти "
            "муносабати билан у кишининг барча оила аъзоларига таъзия изҳор этамиз.\n\nИннаа лиллааҳи ва иннаа илайҳи рожиъуун!")
    store, bot = {1601: mk(1601, text, photo_id=1601)}, Bot()
    c = Client(store)

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            row = await s.get(Setting, "skip_words")
            if row is None:
                s.add(Setting(key="skip_words", value="вакансия"))  # admin ro'yxatni o'zgartirgan holat
            else:
                row.value = "вакансия"
            s.add_all([Target(name="Hilol Nashr (lotin)", username="cd_lat", mirror=True, latin=True, signature_html="@hilolnashr_uz"),
                       Target(name="Qo'qon", username="cd_q", manager_ids={"7901": "1"}), Target(name="Jizzax", username="cd_j")])
            await s.commit()
        await Pipeline(c, "manba", bot, premium=True).on_new([store[1601]])
        async with Session() as s:
            await s.delete(await s.get(Setting, "skip_words"))
            await s.commit()

    asyncio.run(run())
    assert [x[0] for x in c.sent if x[0].startswith("cd_")] == ["cd_lat"]
    assert not [m for m in bot.msgs if isinstance(m, tuple) and str(m[2]).startswith("cd_")]


SUNDAY_POST = """#маълумот

✅ Бугун қуйидаги дўконларимиз ишлайди:
– Бош дўкон;
– Хадра;
– Кўкча;
– Абу Сахий;
– Сергели;
– Самарқанд;
– Қарши;
– Бухоро;
– Наманган;
– Андижон;
– Марғилон;
– Қўқон.

Бошқа дўконларимиз дам олади.

📍 Манзилларимиз

* Навоий, Абу Сахий ва Кўкча дўконларимиз душанба куни дам олади

@hilolnashr"""


def test_store_schedule_post_sends_open_or_closed_text(monkeypatch):
    """Yakshanba ish tartibi: ro'yxatdagi filialga "ochiq", qolganiga "dam olish" matni; kanal yozuvida; edit sinxronlanmaydi."""
    from sqlalchemy import update

    from app.pipeline import Pipeline

    async def no_ai(*a, **k):
        return None

    monkeypatch.setattr(ai, "analyze", no_ai)
    from datetime import datetime, timezone

    store, bot = {1701: mk(1701, SUNDAY_POST, photo_id=1701)}, Bot()
    store[1701].date = datetime(2026, 12, 6, 3, 5, tzinfo=timezone.utc)  # yakshanba, 08:05 Toshkent
    c = Client(store)

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            s.add_all([
                Target(name="Hilol Nashr | Qo'qon", username="sc_q", keywords="Qo'qon, Қўқон", manager_ids={"7902": "1"}),
                Target(name="Hilol Nashr | Sergili", username="sc_s", latin=True, latin_style="new", signature_html="@sc_s"),
                Target(name="Hilol Nashr | Chorsu Xadra", username="sc_x", latin=True, latin_style="old"),
                Target(name="Hilol Nashr | Jizzax", username="sc_j", keywords="Jizzax"),
                Target(name="Hilol Nashr | Navoiy", username="sc_n", keywords="Navoiy"),
                Target(name="Hilol Nashr (lotin)", username="sc_lat", mirror=True, latin=True, signature_html="@hilolnashr_uz"),
            ])
            await s.commit()
        p = Pipeline(c, "manba", bot, premium=True)
        await p.on_new([store[1701]])
        store[1701] = mk(1701, SUNDAY_POST.replace("Қўқон.", "Қўқон;\n– Жиззах."), photo_id=1701)
        await p.on_edit(store[1701])

    asyncio.run(run())
    sent = {t: (text, f) for t, text, f in c.sent if t.startswith("sc_")}
    assert set(sent) == {"sc_q", "sc_s", "sc_x", "sc_j", "sc_n", "sc_lat"}
    assert sent["sc_q"][0].startswith("📚 Бугун якшанба бўлишига қарамай, дўконимиз очиқ!") and sent["sc_q"][0].endswith("@sc_q")
    assert "09:00–17:00" in sent["sc_q"][0]  # Vodiy (Qo'qon) — 17:00 gacha
    assert "09:00" not in sent["sc_s"][0] and "09:00" not in sent["sc_x"][0]  # umumiy matnda vaqt yo'q
    assert sent["sc_q"][1] is None  # rasm emas, oddiy matnli xabar
    assert sent["sc_s"][0] == "📚 Bugun yakşanba bölişiga qaramay, dökonimiz oçiq!\n\nSiz azizlar uçun xizmatdamiz.\n\n@sc_s"
    assert "Bugun yakshanba boʻlishiga qaramay, doʻkonimiz ochiq!" in sent["sc_x"][0]
    for closed in ("sc_j", "sc_n"):
        assert sent[closed][0].startswith("📚 Бугун якшанба — дўконимизда дам олиш куни.")
        assert "мутолаасига" in sent[closed][0]
    assert "Хадра" not in sent["sc_q"][0]
    assert "– Xadra;" in sent["sc_lat"][0] and "@hilolnashr_uz" in sent["sc_lat"][0]  # to'liq nusxa — asl post
    assert not [m for m in bot.msgs if isinstance(m, tuple) and str(m[2]).startswith("sc_")]  # hech kim so'ralmadi
    assert not [e for e in c.edits if e[0] in ("sc_q", "sc_s", "sc_x", "sc_j", "sc_n")]  # tayyor matn tahrirlanmaydi



# Tesseract'ning haqiqiy ish tartibi rasmidan o'qigan matni (xarita yozuvlari va shovqin bilan)
OCR_SCHEDULE = 'Бугун қуйидаги\n\nдўконларимиз ишлайди\n\n(2 ) Нукус\n\n© Бош дўкон\n\nка\n\n© Кўкча\n@ Самарқанд\n\nB Бухоро\n\n© Андижон\n\nи“\nТошкент { 14 }\n\nБухоро (7) (5) самарқанд\n\nҚарши (в)\n\nQB хадра\nO Абу Сахий\nО қарши\nО наманган\n\n© Нукус\n\nНаманган\n\nиа\n9 } Андижон\n\nҚўқон\n\n'


def test_schedule_image_is_read_and_confirmed_by_admin(monkeypatch):
    """Ro'yxat rasmda: bot rasmni o'qiydi, adminga bitta xabar; "Yuborish" dan keyin har kanalga o'z matni."""
    from sqlalchemy import update

    from app import ocr
    from app.pipeline import Pipeline

    async def no_ai(*a, **k):
        return None

    async def fake_ocr(data, timeout=30):
        assert data == b"rasm"
        return OCR_SCHEDULE

    monkeypatch.setattr(ai, "analyze", no_ai)
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "image_text", fake_ocr)

    class PhotoClient(Client):
        async def download_media(self, msg, file=None):
            return b"rasm"

    class ScheduleBot(Bot):
        async def ask_schedule(self, post_id, opened, closed):
            self.msgs.append(("schedule", post_id, sorted(opened), sorted(closed)))

    from datetime import datetime, timezone

    store, bot = {1801: mk(1801, "#маълумот\n\n@hilolnashr", photo_id=1801)}, ScheduleBot()
    store[1801].date = datetime(2026, 12, 6, 3, 5, tzinfo=timezone.utc)  # yakshanba
    c = PhotoClient(store)
    result = {}

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            s.add_all([
                Target(name="Hilol Nashr | Nukus", username="oc_n"), Target(name="Hilol Nashr | Marg'ilon", username="oc_m"),
                Target(name="Hilol Nashr | Qo'qon", username="oc_q", manager_ids={"7903": "1"}),
                Target(name="Hilol Nashr | Chorsu Xadra", username="oc_x", latin=True, latin_style="old"),
                Target(name="Hilol Nashr (lotin)", username="oc_lat", mirror=True, latin=True, signature_html="@hilolnashr_uz"),
            ])
            await s.commit()
        p = Pipeline(c, "manba", bot, premium=True)
        await p.on_new([store[1801]])
        result["before"] = [t for t, _, _ in c.sent if t.startswith("oc_")]
        post_id = next(m for m in bot.msgs if m[0] == "schedule")[1]
        result["approved"] = await p.decide_schedule(post_id, True)

    asyncio.run(run())
    assert result["before"] == ["oc_lat"]  # tasdiqgacha faqat to'liq nusxa kanaliga (asl rasm)
    sch = next(m for m in bot.msgs if m[0] == "schedule")
    assert sch[2] == ["Hilol Nashr | Chorsu Xadra", "Hilol Nashr | Nukus", "Hilol Nashr | Qo'qon"]
    assert sch[3] == ["Hilol Nashr | Marg'ilon"]  # rasmda yo'q — dam oladi
    assert not [m for m in bot.msgs if m[0] in ("ask", "branch")]  # 20 ta alohida so'rov emas, bitta xabar
    assert result["approved"] == 4
    sent = {t: (x, f) for t, x, f in c.sent if t.startswith("oc_")}
    assert "дўконимиз очиқ" in sent["oc_n"][0] and "09:00" not in sent["oc_n"][0] and sent["oc_n"][1] is None
    assert "09:00–17:00" in sent["oc_q"][0]
    assert "dam olish kuni" not in sent["oc_x"][0] and "doʻkonimiz ochiq" in sent["oc_x"][0]
    assert "дам олиш куни" in sent["oc_m"][0]
    assert sent["oc_lat"][1] == "media-1801"


def test_image_schedule_parser():
    from app import rules

    assert rules.image_schedule("Янги китоб ҳақида\nмуаллиф ва нашр") is None
    assert rules.image_schedule(OCR_SCHEDULE)[0] is True


def test_round_video_and_audio_go_to_managers_with_preview(monkeypatch):
    """Dumaloq video / ovozli xabar: menejerga faylning o'zi va tugmalar; menejersiz filial — admin; to'liq nusxa — darhol."""
    from sqlalchemy import update

    from app.pipeline import Pipeline

    async def no_ai(*a, **k):
        return None

    monkeypatch.setattr(ai, "analyze", no_ai)

    def av(i, kind, text=""):
        m = mk(i, text)
        m.document, m.media = NS(id=i), f"media-{i}"
        setattr(m, kind, NS(id=i))
        m.file = NS(size=1000, name=None)
        return m

    class AvClient(Client):
        async def download_media(self, msg, file=None):
            return b"fayl"

    class AvBot(Bot):
        async def ask_branch(self, delivery_id, target, text, local=False, attachment=None):
            self.msgs.append(("branch", delivery_id, target.username, local, attachment and attachment["kind"], attachment and attachment["data"]))

        async def ask(self, delivery_id, target, text, reason, skipped, attachment=None):
            self.msgs.append(("ask", delivery_id, target.username, attachment and attachment["link"]))

    store, bot = {1901: av(1901, "video_note"), 1902: av(1902, "voice")}, AvBot()
    c = AvClient(store)
    res = {}

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            s.add_all([Target(name="AV-M", username="av_m", manager_ids={"7904": "1"}, template_html="Буюртма: +998"),
                       Target(name="AV-N", username="av_n"),
                       Target(name="Hilol Nashr (lotin)", username="av_lat", mirror=True, latin=True)])
            await s.commit()
        p = Pipeline(c, "manba", bot, premium=True)
        await p.on_new([store[1901]])
        await p.on_new([store[1902]])
        res["before"] = [(t, cap) for t, cap, _ in c.sent if t.startswith("av_")]
        branch = next(m for m in bot.msgs if m[0] == "branch" and m[2] == "av_m")
        res["published"] = await p.publish(branch[1])

    asyncio.run(run())
    assert [t for t, _ in res["before"]] == ["av_lat", "av_lat"]  # filiallarga tasdiqsiz chiqmadi
    branches = [m for m in bot.msgs if m[0] == "branch"]
    assert [(m[2], m[3], m[4], m[5]) for m in branches] == [("av_m", "media", "video_note", b"fayl"), ("av_m", "media", "voice", b"fayl")]
    asks = [m for m in bot.msgs if m[0] == "ask"]
    assert [m[2] for m in asks] == ["av_n", "av_n"] and asks[0][3].endswith("/1901")  # menejersiz — admindan, havola bilan
    assert res["published"]
    t, caption, media = c.sent[-1]
    assert (t, caption, media) == ("av_m", "", "media-1901")  # dumaloq video izohsiz, aloqa bloki qo'shilmadi



VACANCY_POST = '🟢 «Hilol Nashr» босмахонаси жамоасига SMM-менежер керак!\n\n📚 «Hilol-Nashr» босмахонаси 2011 йилдан буён турли мавзулардаги кўплаб машҳур китобларни чоп этиб келяпти.\n\nВазифалар:\n✅ Reels ва TikTok учун сценарий ёзиш\n✅ Контент-режа тузиш\n✅ Изоҳ ва хабарларга жавоб бериш\n✅ Блогерлар билан ҳамкорлик қилиш ва съёмкаларда қатнашиш\n✅ Видеолар натижасини таҳлил қилиш ва контент сифатини ошириш\n\nТалаблар:\n• SMM ёки контент яратиш соҳасида камида 1 йиллик тажриба\n• Ёзган сценарийларидан намуналар тақдим эта олиш\n• Ўзбек тилида саводли ва жонли ёза олиш\n• Сунъий интеллект (AI) воситаларидан фойдалана олиш\n• Рус ва инглиз тилларини билиш устунлик беради\n\nШароитлар:\n✅ Тажриба ва натижага муносиб ойлик маош\n✅ Олмазор метроси яқинидаги қулай ва шинам офис\n✅ Ҳар куни бепул тушлик\n✅ Тажрибали мутахассислардан ўрганиш ва касбий ривожланиш имконияти\n✅ Янги ғояларни қўллаб-қувватлайдиган аҳил жамоа\n\n❗️ Иш вақтимиз кечки ёки сиртқи таълимда ўқийдиган талабалар учун ҳам мос келади.\n\n💸 Ойлик маош: суҳбат давомида келишилади\n\n👉 Ариза қолдириш учун сўровномани тўлдиринг\n\n«Hilol-Nashr» жамоасига қўшилинг. 😊\n\n@hilolnashr'


def test_vacancy_without_keyword_goes_nowhere_and_asks_nobody(monkeypatch):
    """Haqiqiy e'lon (34053): "вакансия" so'zi yo'q, "суҳбат" bor — filiallarga chiqmaydi, menejerlardan so'ralmaydi."""
    from sqlalchemy import update

    from app.db import Setting
    from app.pipeline import Pipeline

    async def no_ai(*a, **k):
        return None

    monkeypatch.setattr(ai, "analyze", no_ai)
    store, bot = {2001: mk(2001, VACANCY_POST, photo_id=2001)}, Bot()
    c = Client(store)

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            row = await s.get(Setting, "skip_words")
            if row is None:
                s.add(Setting(key="skip_words", value="вакансия"))  # admin ro'yxatni qisqartirgan holat ham
            else:
                row.value = "вакансия"
            s.add_all([Target(name="VC-Q", username="vc_q", manager_ids={"7905": "1"}), Target(name="VC-J", username="vc_j"),
                       Target(name="Hilol Nashr (lotin)", username="vc_lat", mirror=True, latin=True)])
            await s.commit()
        await Pipeline(c, "manba", bot, premium=True).on_new([store[2001]])
        async with Session() as s:
            await s.delete(await s.get(Setting, "skip_words"))
            await s.commit()

    asyncio.run(run())
    assert [t for t, _, _ in c.sent if t.startswith("vc_")] == ["vc_lat"]
    assert not [m for m in bot.msgs if isinstance(m, tuple) and str(m[2]).startswith("vc_")]


def test_service_messages_are_ignored_and_old_ones_cleaned(monkeypatch):
    """"Live stream started/finished" — tizim xabari: hech qayerga yuborilmaydi va so'ralmaydi; oldingilari tozalanadi."""
    from sqlalchemy import update

    from app.pipeline import Pipeline, reset_stuck

    async def no_ai(*a, **k):
        return None

    monkeypatch.setattr(ai, "analyze", no_ai)
    live = mk(2101, "")
    live.action = NS(kind="group_call")
    store, bot = {2101: live}, Bot()
    c = Client(store)
    res = {}

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            q = Target(name="SV-Q", username="sv_q", manager_ids={"7906": "1"})
            lat = Target(name="Hilol Nashr (lotin)", username="sv_lat", mirror=True, latin=True)
            s.add_all([q, lat])
            # oldingi versiya post deb saqlagan tizim xabari va oddiy matnsiz rasm
            old_live = SourcePost(chat_id=CHAT, msg_ids=[2102], text="", media_ids={"2102": None})
            photo = SourcePost(chat_id=CHAT, msg_ids=[2103], text="", media_ids={"2103": 55})
            s.add_all([old_live, photo])
            await s.flush()
            d1 = Delivery(post_id=old_live.id, target_id=q.id, status="pending")
            d2 = Delivery(post_id=old_live.id, target_id=lat.id, status="failed")
            d3 = Delivery(post_id=photo.id, target_id=q.id, status="pending")
            s.add_all([d1, d2, d3])
            await s.commit()
            ids = (d1.id, d2.id, d3.id)
        await Pipeline(c, "manba", bot, premium=True).on_new([live])
        await reset_stuck()
        async with Session() as s:
            res["st"] = [(await s.get(Delivery, i)).status for i in ids]
            res["posts"] = len(list((await s.execute(select(SourcePost).where(SourcePost.chat_id == CHAT, SourcePost.msg_ids == [2101]))).scalars()))

    asyncio.run(run())
    assert not [t for t, _, _ in c.sent if t.startswith("sv_")] and not bot.msgs
    assert res["st"] == ["rejected", "rejected", "pending"]  # matnsiz rasm tegilmaydi


def test_empty_posts_already_sent_are_recalled_and_never_sent_again(monkeypatch):
    """Jonli efir xabaridan Andijon kanaliga faqat aloqa bloki chiqib qolgan: ishga tushganda o'chiriladi; qayta yuborilmaydi."""
    from sqlalchemy import update

    from app.pipeline import Pipeline

    store = {2201: mk(2201, "")}
    c, bot = Client(store), Bot()
    res = {}

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            t = Target(name="EM-A", username="em_a", mode="auto", template_html="Буюртма: +998")
            s.add(t)
            live = SourcePost(chat_id=CHAT, msg_ids=[2201], text="", media_ids={"2201": None})
            s.add(live)
            await s.flush()
            sent = Delivery(post_id=live.id, target_id=t.id, status="sent", target_msg_ids=[777])
            s.add(sent)
            await s.commit()
            sid = sent.id
        p = Pipeline(c, "manba", bot, premium=True)
        res["removed"] = await p.cleanup_empty_posts()
        res["again"] = await p.cleanup_empty_posts()
        res["publish"] = await p.resend(live.id, t.id)  # qo'lda qayta yuborish ham bo'sh postni chiqarmaydi
        async with Session() as s:
            res["st"] = (await s.get(Delivery, sid)).status

    asyncio.run(run())
    assert ("em_a", [777]) in c.deleted and res["removed"] == 1 and res["again"] == 0
    assert res["publish"] is False and not [x for x in c.sent if x[0] == "em_a"] and res["st"] == "rejected"
    assert any("bo'sh xabar" in m for m in bot.msgs if isinstance(m, str))


def test_manager_approvals_are_spaced_rescheduled_and_resolved(monkeypatch):
    """Menejer 5 ta postni ketma-ket tasdiqlaydi: har biri oldingisidan 2 soat keyin, tunda emas; kanalga yangi post
    chiqsa navbat suriladi; vaqti kelganda chiqqan post haqiqiy id bilan belgilanadi; qaytarib olinsa rejadan o'chadi."""
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import update
    from telethon.tl import functions

    from app import pipeline as pl

    TZ = pl.TASHKENT
    clock = {"t": datetime(2026, 12, 5, 12, 0, tzinfo=TZ).astimezone(timezone.utc)}
    monkeypatch.setattr(pl, "now", lambda: clock["t"])
    local = lambda h, m=0, day=5: datetime(2026, 12, day, h, m, tzinfo=TZ).astimezone(timezone.utc)  # noqa: E731

    class SpClient(Client):
        def __init__(self, store):
            super().__init__(store)
            self.posted = [NS(id=40, message="eski post", date=local(11, 30), grouped_id=None)]
            self.sched, self.calls, self.sid = {}, [], 900

        async def get_input_entity(self, name):
            return name

        async def get_messages(self, src, ids=None, limit=None, min_id=0):
            if src == "sp_a":
                return sorted(self.posted, key=lambda m: -m.id)[: limit or 100]
            return await super().get_messages(src, ids=ids, limit=limit, min_id=min_id)

        async def send_message(self, target, text, schedule=None, **k):
            if schedule is None:
                return await super().send_message(target, text, **k)
            self.sid += 1
            self.sched[self.sid] = NS(id=self.sid, message=text, date=schedule, grouped_id=None)
            return NS(id=self.sid)

        async def __call__(self, req):
            self.calls.append(type(req).__name__)
            if isinstance(req, functions.messages.GetScheduledHistoryRequest):
                return NS(messages=list(self.sched.values()))
            if isinstance(req, functions.messages.EditMessageRequest):
                self.sched[req.id].date = req.schedule_date
            if isinstance(req, functions.messages.DeleteScheduledMessagesRequest):
                for i in req.id:
                    self.sched.pop(i, None)
            return NS()

    texts = [f"Китоб {i} ҳақида\nНархи {i}0 000" for i in range(5)]
    store = {2300 + i: mk(2300 + i, texts[i]) for i in range(5)}
    store[2399] = mk(2399, "Янги умумий пост")
    c = SpClient(store)
    res = {}

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            t = Target(name="SP-A", username="sp_a", manager_ids={"7907": "1"})
            s.add(t)
            await s.flush()
            dids = []
            for i in list(range(5)) + [99]:
                post = SourcePost(chat_id=CHAT, msg_ids=[2300 + i], text=store[2300 + i].message, media_ids={str(2300 + i): None})
                s.add(post)
                await s.flush()
                d = Delivery(post_id=post.id, target_id=t.id, status="pending", reason="Filial tasdig'i kutilmoqda")
                s.add(d)
                await s.flush()
                dids.append(d.id)
            await s.commit()
        p = pl.Pipeline(c, "manba", None, premium=True)
        res["when"] = [(await p.approve_spaced(i))[1] for i in dids[:5]]
        # bosh kanaldan yangi post shu kanalga darhol chiqdi (soat 12:00): navbat undan 2 soat keyinga suriladi
        assert await p.publish(dids[5])
        c.posted.append(NS(id=41, message="Янги умумий пост", date=clock["t"], grouped_id=None))
        async with Session() as s:
            rows = [await s.get(Delivery, i) for i in dids[:5]]
            res["after"] = [pl.aware(r.scheduled_at) for r in rows]
            res["status"] = [r.status for r in rows]
            first_sid = rows[0].scheduled["ids"][0]
        # vaqt keldi: Telegram birinchi rejadagi postni chiqardi (yangi id bilan)
        clock["t"] = local(14, 5)
        sent = c.sched.pop(first_sid)
        c.posted.append(NS(id=55, message=sent.message, date=sent.date, grouped_id=None))
        res["resolved"] = await p.resolve_scheduled()
        async with Session() as s:
            r0 = await s.get(Delivery, dids[0])
            res["r0"] = (r0.status, r0.target_msg_ids)
        # ikkinchi postni admin qaytarib oldi: rejadan o'chadi
        async with Session() as s:
            post2 = (await s.get(Delivery, dids[1])).post_id
        await p.recall(post2)
        async with Session() as s:
            res["r1"] = (await s.get(Delivery, dids[1])).status

    asyncio.run(run())
    assert res["when"] == [local(13, 30), local(15, 30), local(17, 30), local(19, 30), local(21, 30)]
    assert res["status"] == ["scheduled"] * 5
    # 12:00 dagi yangi postdan keyin: 14, 16, 18, 20; beshinchisi 22:00 ga tushadi — tun, ertalab 08:00 ga o'tadi
    assert res["after"][:4] == [local(14, 0), local(16, 0), local(18, 0), local(20, 0)] and res["after"][4] == local(8, 0, day=6)
    assert "EditMessageRequest" in c.calls
    assert res["resolved"] == 1 and res["r0"] == ("sent", [55])
    assert res["r1"] == "deleted" and "DeleteScheduledMessagesRequest" in c.calls


def test_main_channel_project_stays_on_main_unless_tied_to_a_city(monkeypatch):
    """«Китобхонлик мактаби»: umumiy e'lon (34243) faqat bosh kanal + lotin; Buxoroga bog'langan e'lon (34073) — Buxoroga."""
    from sqlalchemy import update

    from app.pipeline import Pipeline

    async def no_ai(*a, **k):
        return None

    monkeypatch.setattr(ai, "analyze", no_ai)
    general = ("❗ Эртага дам олиш куни бўлгани учун «Китобхонлик мактаби» лойиҳаси ўтказилмайди.\n\n"
               "🎉 Конституциянинг 34 йиллиги муборак бўлсин!\n\n@hilolnashr")
    local = "📣 Бухорода «Китобхонлик мактаби» лойиҳасининг 4-сони бошланди\n\n@hilolnashr"
    sale = ("🎉 «Тафсири Ҳилол» асари 10% чегирмада!\n\n✨ Бугун «Китобхонлик мактаби» лойиҳасининг навбатдаги сонида суҳбат бўлиб ўтади.\n\n"
            "❗ Чегирма фақат бугун барча дўконларимизда амал қилади.\n\n@hilolnashr")
    store, bot = {2401: mk(2401, general), 2402: mk(2402, local), 2403: mk(2403, sale)}, Bot()
    c = Client(store)

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            s.add_all([Target(name="Hilol Nashr | Buxoro", username="mo_b", mode="auto"),
                       Target(name="Hilol Nashr | Jizzax", username="mo_j", manager_ids={"7908": "1"}),
                       Target(name="Hilol Nashr (lotin)", username="mo_lat", mirror=True, latin=True)])
            await s.commit()
        p = Pipeline(c, "manba", bot, premium=True)
        await p.on_new([store[2401]])
        first = [t for t, _, _ in c.sent if t.startswith("mo_")]
        await p.on_new([store[2402]])
        second = [t for t, _, _ in c.sent if t.startswith("mo_")][len(first):]
        await p.on_new([store[2403]])
        third = [t for t, _, _ in c.sent if t.startswith("mo_")][len(first) + len(second):]
        return first, second, third

    first, second, third = asyncio.run(run())
    assert "mo_b" in third  # barcha do'konlardagi chegirma — loyiha nomi bo'lsa ham filiallarga chiqadi
    assert first == ["mo_lat"]
    assert sorted(second) == ["mo_b", "mo_lat"]
    assert not [m for m in bot.msgs if isinstance(m, tuple) and str(m[2]).startswith("mo_")]



def test_schedule_post_on_holiday_uses_holiday_texts(monkeypatch):
    """Haqiqiy post (8-dekabr, seshanba — Konstitutsiya kuni): "якшанба" so'zi bo'lmagan matnlar chiqadi."""
    from datetime import datetime, timezone

    from sqlalchemy import update

    from app.pipeline import Pipeline

    async def no_ai(*a, **k):
        return None

    monkeypatch.setattr(ai, "analyze", no_ai)
    post = ("#маълумот \n\n✔️ Бугун қуйидаги дўконларимиз ишлайди:\n\n– Чорсу;\n– Навоий;\n– Нукус;\n– Наманган; \n"
            "– Термиз;\n– Қарши;\n– Чирчиқ.\n\nБошқа дўконларимиз дам олади.\n\n📍 Манзилларимиз\n\n@hilolnashr")
    store, bot = {2501: mk(2501, post)}, Bot()
    store[2501].date = datetime(2026, 12, 8, 3, 5, tzinfo=timezone.utc)
    c = Client(store)

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            s.add_all([Target(name="Hilol Nashr | Nukus", username="hd_n"), Target(name="Hilol Nashr | Namangan", username="hd_v"),
                       Target(name="Hilol Nashr | Jizzax", username="hd_j")])
            await s.commit()
        await Pipeline(c, "manba", bot, premium=True).on_new([store[2501]])

    asyncio.run(run())
    sent = {t: x for t, x, _ in c.sent if t.startswith("hd_")}
    assert all("якшанба" not in x for x in sent.values())
    assert sent["hd_n"].startswith("📚 Бугун дам олиш куни бўлишига қарамай, дўконимиз очиқ!") and "17:00" not in sent["hd_n"]
    assert "09:00–18:00" in sent["hd_v"]  # Namangan — Vodiy: yakshanbadan boshqa kunlarda 18:00 gacha
    assert sent["hd_j"].startswith("📚 Бугун дўконимизда дам олиш куни.")


def test_sunday_texts_sent_on_holiday_are_edited_to_holiday_texts(monkeypatch):
    """8-dekabr (seshanba) xato chiqqan "Бугун якшанба…" xabarlari kanalda bayram matniga tahrirlanadi, lotin kanalda lotinda."""
    from datetime import datetime, timezone

    from sqlalchemy import update

    from app import pipeline as pl

    tue = datetime(2026, 12, 8, 3, 5, tzinfo=timezone.utc)
    monkeypatch.setattr(pl, "now", lambda: tue)
    c, bot = Client({}), Bot()
    res = {}

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            n = Target(name="HF-N", username="hf_n", signature_html="@hf_n")
            v = Target(name="Hilol Nashr | Namangan", username="hf_v", latin=True, latin_style="old")
            j = Target(name="HF-J", username="hf_j")
            s.add_all([n, v, j])
            post = SourcePost(chat_id=CHAT, msg_ids=[2601], text="Бугун қуйидаги дўконларимиз ишлайди:", created_at=tue)
            s.add(post)
            await s.flush()
            s.add_all([
                Delivery(post_id=post.id, target_id=n.id, status="sent", target_msg_ids=[71], override_text=pl.DEFAULT_OPEN_TEXT),
                Delivery(post_id=post.id, target_id=v.id, status="sent", target_msg_ids=[72], override_text=pl.DEFAULT_OPEN_TEXT_VODIY),
                Delivery(post_id=post.id, target_id=j.id, status="sent", target_msg_ids=[73], override_text=pl.DEFAULT_CLOSED_TEXT),
            ])
            await s.commit()
        p = pl.Pipeline(c, "manba", bot, premium=True)
        await p.fix_holiday_texts()
        res["first"] = len([e for e in c.edits if e[0].startswith("hf_")])
        await p.fix_holiday_texts()  # qayta ishga tushganda takror tahrirlanmaydi
        res["again"] = len([e for e in c.edits if e[0].startswith("hf_")]) - res["first"]

    asyncio.run(run())
    edits = {t: text for t, mid, text, _ in c.edits if t.startswith("hf_")}
    assert res["first"] == 3 and res["again"] == 0
    assert edits["hf_n"] == "📚 Бугун дам олиш куни бўлишига қарамай, дўконимиз очиқ!\n\nСиз азизлар учун хизматдамиз.\n\n@hf_n"
    assert "dam olish kuni boʻlishiga qaramay" in edits["hf_v"] and "09:00–18:00" in edits["hf_v"]
    assert edits["hf_j"].startswith("📚 Бугун дўконимизда дам олиш куни.")
    assert all("якшанба" not in t and "yakshanba" not in t for t in edits.values())


def test_photo_to_channel_and_linked_group():
    """Kanal rasmi: faqat kanalga, faqat biriktirilgan guruhga yoki ikkalasiga; huquq yo'q bo'lsa tushunarli xato."""
    from telethon.tl import functions

    from app.pipeline import Pipeline

    class PhClient(Client):
        def __init__(self):
            super().__init__({})
            self.photos = []

        async def get_input_entity(self, peer):
            return peer

        async def upload_file(self, f):
            return NS(name=f.name, data=f.read())

        async def __call__(self, req):
            if isinstance(req, functions.channels.GetFullChannelRequest):
                gid = 900 if req.channel == "ph_a" else None
                return NS(full_chat=NS(linked_chat_id=gid), chats=[NS(id=900, username="ph_a_chat")])
            if isinstance(req, functions.channels.EditPhotoRequest):
                ch = req.channel if isinstance(req.channel, str) else "group:" + req.channel.username
                if ch == "ph_b":
                    raise RuntimeError("CHAT_ADMIN_REQUIRED")
                self.photos.append((ch, req.photo.file.data))
            return NS()

    c = PhClient()
    p = Pipeline(c, "manba", None, premium=True)
    a, b = NS(name="PH-A", username="ph_a"), NS(name="PH-B", username="ph_b")

    async def run():
        both = await p.apply_photo([a], b"LOGO")
        only_group = await p.apply_photo([a, b], b"G", channels=False)
        only_channel = await p.apply_photo([b], b"C", groups=False)
        return both, only_group, only_channel

    both, only_group, only_channel = asyncio.run(run())
    assert c.photos == [("ph_a", b"LOGO"), ("group:ph_a_chat", b"LOGO"), ("group:ph_a_chat", b"G")]
    assert both[0]["ok"] and both[0]["group"] == "guruh ✓"
    assert only_group[0]["ok"] and not only_group[1]["ok"] and only_group[1]["problem"] == "biriktirilgan guruh yo'q"
    assert not only_channel[0]["ok"] and "huquqi yo" in only_channel[0]["problem"]



def test_head_store_closure_goes_only_to_mirror(monkeypatch):
    """"Бугун ва эртага бош дўконимиз ишламайди" — filiallarga chiqmaydi, menejer ham admin ham so'ralmaydi; lotin kanaliga chiqadi.
    Bosh do'kondagi tadbir esa avvalgidek menejerdan so'raladi."""
    from sqlalchemy import update

    from app.pipeline import Pipeline

    async def no_ai(*a, **k):
        return None

    monkeypatch.setattr(ai, "analyze", no_ai)
    closure = "✨ Бугун ва эртага бош дўконимиз ишламайди\n\n⏺ Бошқа дўконларимиз одатдаги тартибда ишлайди.\n\n📍 Манзилларимиз\n\n@hilolnashr"
    event = "📣 Эртага бош дўконимизда муаллиф билан учрашув бўлади\n\n@hilolnashr"
    store, bot = {2701: mk(2701, closure), 2702: mk(2702, event)}, Bot()
    c = Client(store)

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            s.add_all([Target(name="HS-M", username="hs_m", manager_ids={"7910": "1"}), Target(name="HS-N", username="hs_n"),
                       Target(name="Hilol Nashr (lotin)", username="hs_lat", mirror=True, latin=True)])
            await s.commit()
        p = Pipeline(c, "manba", bot, premium=True)
        await p.on_new([store[2701]])
        first = (list(c.sent), [m for m in bot.msgs if isinstance(m, tuple)])
        await p.on_new([store[2702]])
        return first, [m for m in bot.msgs if isinstance(m, tuple)][len(first[1]):]

    (sent, asks), later = asyncio.run(run())
    assert [t for t, _, _ in sent if t.startswith("hs_")] == ["hs_lat"]
    assert not [m for m in asks if str(m[-1]).startswith("hs_") or m[0] == "ask"]
    assert any(m[0] == "branch" and m[2] == "hs_m" for m in later)  # bosh do'kon tadbiri — menejerdan


def test_long_caption_album_goes_out_when_agent_has_premium(monkeypatch):
    """Post 34366: 2 394 belgili izohli albom. Agent Premium'ni ulangandan keyin olgan: bot holatni qayta tekshiradi va yuboradi."""
    from sqlalchemy import update

    from app.pipeline import Pipeline

    monkeypatch.setattr(ai, "analyze", fake_analyze)
    long = "📣 18 декабрь – халқаро араб тили куни!\n\n" + "\n".join(f"{i}. «Араб тили дарслиги» – {i}0 000 сўм" for i in range(1, 70)) + "\n\n@hilolnashr"
    assert 2048 < len(long) < 4000
    store = {2801: mk(2801, long, grouped=77, photo_id=2801), 2802: mk(2802, "", grouped=77, photo_id=2802)}

    class PremiumClient(Client):
        async def get_me(self):
            return NS(premium=True)

    c, bot = PremiumClient(store), Bot()

    async def run():
        await init_db()
        async with Session() as s:
            await s.execute(update(Target).values(active=False))
            s.add(Target(name="LC", username="lc_1", mode="auto"))
            await s.commit()
        p = Pipeline(c, "manba", bot, premium=False)
        await p.on_new([store[2801], store[2802]])
        return p.premium

    premium = asyncio.run(run())
    assert premium is True
    sent = [x for x in c.sent if x[0] == "lc_1"]
    assert len(sent) == 1 and isinstance(sent[0][2], list) and len(sent[0][2]) == 2
    assert not [m for m in bot.msgs if isinstance(m, str) and "limit" in m]
