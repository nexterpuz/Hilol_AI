from types import SimpleNamespace

from telethon.tl.types import MessageEntityBold, MessageEntityCustomEmoji, MessageEntityTextUrl

from app.pipeline import decide
from app.textops import build_post, cut_from_line, fits, numbered_lines, utf16_len

POST = (
    "🎉 Yangi «Xayola» kitobi nashrdan chiqdi\n"
    "\n"
    "👉 Narxi: 39 000 so'm\n"
    "\n"
    "📍 Manzillarimiz\n"
    "Sotib olish uchun:\n"
    "@hilol_reception"
)
TEMPLATE = 'Buyurtma berish uchun\n🤙 +998-90-939-29-27\n📍 Manzil: <a href="https://maps.example/x">Qoʻqon shahri</a>'


def test_numbered_lines():
    assert numbered_lines("a\nb").split("\n") == ["0: a", "1: b"]


def test_cut_removes_contact_block_and_trims_entities():
    cta_offset = utf16_len(POST.split("📍")[0])
    ents = [
        MessageEntityBold(offset=3, length=10),  # sarlavhada — qoladi
        MessageEntityCustomEmoji(offset=0, length=2, document_id=1),  # premium emoji — qoladi
        MessageEntityBold(offset=cta_offset, length=5),  # aloqa blokida — o'chadi
    ]
    text, out = cut_from_line(POST, ents, 4)
    assert text.endswith("39 000 so'm")
    assert "Manzillarimiz" not in text
    assert len(out) == 2
    assert ents[2].offset == cta_offset  # asl entity o'zgarmagan


def test_cut_truncates_overlapping_entity():
    text, out = cut_from_line("abc\ndef", [MessageEntityBold(offset=1, length=6)], 1)
    assert text == "abc" and out[0].length == 2


def test_no_cta_keeps_text():
    text, _ = cut_from_line(POST, [], None)
    assert text == POST


def test_build_post_appends_template_with_correct_offsets():
    text, ents = build_post(POST, [], 4, TEMPLATE)
    assert text.endswith("Qoʻqon shahri")
    assert "hilol_reception" not in text
    assert "\n\nBuyurtma berish uchun\n🤙 +998" in text
    link = next(e for e in ents if isinstance(e, MessageEntityTextUrl))
    # offset UTF-16 birliklarida: emoji 2 birlik egallaydi
    from telethon.helpers import add_surrogate, del_surrogate

    s = add_surrogate(text)
    assert del_surrogate(s[link.offset : link.offset + link.length]) == "Qoʻqon shahri"
    assert link.url == "https://maps.example/x"


def test_fits_limits():
    assert fits("a" * 1024, has_media=True, premium=False)
    assert not fits("a" * 1025, has_media=True, premium=False)
    assert fits("a" * 2048, has_media=True, premium=True)
    assert fits("a" * 4096, has_media=False, premium=False)


def test_decide():
    yes = SimpleNamespace(send=True, confidence=0.95, reason="umumiy yangilik")
    no = SimpleNamespace(send=False, confidence=0.95, reason="faqat Toshkent")
    unsure = SimpleNamespace(send=True, confidence=0.5, reason="aniq emas")
    assert decide("auto", no, 0.8)[0] == "send"
    assert decide("manual", yes, 0.8)[0] == "ask"
    assert decide("smart", yes, 0.8)[0] == "send"
    assert decide("smart", no, 0.8)[0] == "skip"
    assert decide("smart", unsure, 0.8)[0] == "ask"
    assert decide("smart", None, 0.8)[0] == "ask"


def test_message_link_and_premium_emoji_template():
    from telethon.helpers import add_surrogate

    from app.textops import message_to_template, parse_message_link

    assert parse_message_link("https://t.me/Hilol_qoqon_test/15") == ("Hilol_qoqon_test", 15)
    assert parse_message_link("https://t.me/c/1234567890/42") == (-1001234567890, 42)
    assert parse_message_link("t.me/Hilol_qoqon_test/15?single") == ("Hilol_qoqon_test", 15)
    assert parse_message_link("https://t.me/Hilol_qoqon_test") is None

    text = "🤙 +998-90\n📍 Manzil"
    ents = [
        MessageEntityCustomEmoji(offset=0, length=2, document_id=111),
        MessageEntityCustomEmoji(offset=len(add_surrogate("🤙 +998-90\n")), length=2, document_id=222),
        MessageEntityTextUrl(offset=len(add_surrogate("🤙 +998-90\n📍 ")), length=6, url="https://maps.example/x"),
    ]
    tpl = message_to_template(text, ents)
    assert 'emoji-id="111"' in tpl and 'emoji-id="222"' in tpl and "maps.example" in tpl
    # shablon postga qo'shilganda premium emoji entity sifatida qaytadi, offseti to'g'ri
    out, out_ents = build_post("Kitob 📚", [], None, tpl)
    custom = [e for e in out_ents if isinstance(e, MessageEntityCustomEmoji)]
    assert [e.document_id for e in custom] == [111, 222]
    s = add_surrogate(out)
    assert s[custom[0].offset : custom[0].offset + custom[0].length] == add_surrogate("🤙")
    assert s[custom[1].offset : custom[1].offset + custom[1].length] == add_surrogate("📍")
    assert out.startswith("Kitob 📚\n\n🤙 +998-90\n📍 Manzil")


EDITED = (
    "✨ Шайх ҳазратлари вақтни қандай тақсимлаганлар?\n\n"
    "📚 Тўпламни «Hilol-Nashr» нашриётининг дўконларидан сотиб олишингиз ёки hilol.uz сайтимиздан буюртма беришингиз мумкин. 😊 \n\n"
    "👉 Нархи: 798 000 сўм\n\n📍 Манзилларимиз\n\n✅ Сайт орқали буюртма бериш\n\nСотиб олиш учун:\n✍️ @hilol_reception\n📞 +998712175999\n\n"
    "🎉 17 ноябрь куни фақат бир кун «Тафсири Ҳилол» тўпламини 10% чегирма билан сотиб олишингиз мумкин.\n\n@hilolnashr"
)


def test_note_after_contact_block_is_kept():
    """Haqiqiy tahrirlangan post: aloqa blokidan keyin qo'shilgan chegirma qatori saqlanadi, bosh kanal bloki kesiladi."""
    from telethon.helpers import add_surrogate

    from app.rules import find_block

    kind, start = find_block(EDITED)
    assert (kind, EDITED.split("\n")[start]) == ("contact", "📍 Манзилларимиз")
    note = "🎉 17 ноябрь куни фақат бир кун «Тафсири Ҳилол» тўпламини 10% чегирма билан сотиб олишингиз мумкин."
    off = len(add_surrogate(EDITED[: EDITED.index(note)]))
    ents = [MessageEntityBold(offset=off + 2, length=10), MessageEntityBold(offset=0, length=4)]
    out, oe = build_post(EDITED, ents, start, "Buyurtma berish uchun")
    assert "Манзилларимиз" not in out and "@hilol_reception" not in out and "+998712175999" not in out and "@hilolnashr" not in out
    assert out.endswith("👉 Нархи: 798 000 сўм\n\n" + note + "\n\nBuyurtma berish uchun")
    s = add_surrogate(out)
    bold = sorted(oe, key=lambda e: e.offset)
    assert s[bold[1].offset: bold[1].offset + bold[1].length] == add_surrogate(note)[2:12]  # formatlash siljimadi
    assert bold[0].offset == 0


def test_remove_lines_entities():
    from app.textops import remove_lines

    text, ents = remove_lines("aa\nbb\ncc\ndd", [MessageEntityBold(offset=0, length=2), MessageEntityBold(offset=3, length=2),
                                                   MessageEntityBold(offset=6, length=5), MessageEntityBold(offset=9, length=2)], 1, 3)
    assert text == "aa\ndd"
    spans = sorted((e.offset, e.length) for e in ents)
    assert spans == [(0, 2), (3, 2), (3, 2)]  # bb o'chdi; "cc\ndd" ning faqat "dd" qismi qoldi


def test_to_latin_uzbek():
    from app.textops import to_latin

    cases = {
        "Шайх ҳазратлари вақтни қандай тақсимлаганлар?": "Shayx hazratlari vaqtni qanday taqsimlaganlar?",
        "Нархи: 798 000 сўм": "Narxi: 798 000 soʻm",
        "Ёзилган китоб": "Yozilgan kitob",
        "Ер юзи, мевалар, ҳаёт": "Yer yuzi, mevalar, hayot",
        "Қўқондаги дўконимиз": "Qoʻqondagi doʻkonimiz",
        "Ўзбекистон бўйлаб етказиб берилади": "Oʻzbekiston boʻylab yetkazib beriladi",
        "маълумот, Ғайрат": "maʼlumot, Gʻayrat",
        "ДЎКОН ВА ШАЙХ": "DOʻKON VA SHAYX",
        "Цирк ва федерация": "Sirk va federatsiya",
        "Already latin: Qoʻqon @hilol_reception": "Already latin: Qoʻqon @hilol_reception",
    }
    for cyr, lat in cases.items():
        assert to_latin(cyr, [], "old")[0] == lat, (cyr, to_latin(cyr, [], "old")[0])


def test_to_latin_new_alphabet():
    """Takomillashtirilgan alifbo: oʻ→ö, gʻ→ğ, sh→ş, ch→ç."""
    from app.textops import to_latin

    cases = {
        "Шайх ҳазратлари": "Şayx hazratlari",
        "Қўқондаги дўконимиз": "Qöqondagi dökonimiz",
        "Ўзбекистон бўйлаб": "Özbekiston böylab",
        "жамғармаси, Ғайрат": "jamğarmasi, Ğayrat",
        "кўрсатиш, чегирма, Чиқди": "körsatiş, çegirma, Çiqdi",
        "ДЎКОН ВА ШАЙХ": "DÖKON VA ŞAYX",
        "Ер юзи, маълумот": "Yer yuzi, maʼlumot",
    }
    for cyr, lat in cases.items():
        assert to_latin(cyr, [])[0] == lat, (cyr, to_latin(cyr, [])[0])


def test_to_latin_keeps_entities():
    from telethon.helpers import add_surrogate

    from app.textops import to_latin

    text = "👉 Нархи: 78 000 сўм\nСайт: https://hilol.uz/шоп"
    s = add_surrogate(text)
    bold = MessageEntityBold(offset=s.index("Нархи"), length=5)
    from telethon.tl.types import MessageEntityUrl

    url = MessageEntityUrl(offset=s.index("https"), length=len(s) - s.index("https"))
    out, ents = to_latin(text, [bold, url], "old")
    o = add_surrogate(out)
    b, u = sorted(ents, key=lambda e: e.offset)
    assert out.startswith("👉 Narxi: 78 000 soʻm\nSayt: ")
    assert to_latin(text, [bold, url])[0].startswith("👉 Narxi: 78 000 söm\nSayt: ")
    assert o[b.offset:b.offset + b.length] == "Narxi"
    assert o[u.offset:u.offset + u.length] == "https://hilol.uz/шоп"  # havolaga tegilmaydi


def test_mixed_script_words_are_fixed():
    """Haqiqiy post: "Ҳуcнихат" ichida lotin "c" — kirill deb o'giriladi; sof lotin so'zlarga tegilmaydi."""
    from telethon.helpers import add_surrogate

    from app.textops import fix_mixed_script, to_latin

    assert to_latin("«Муаллими соний» (Ҳуcнихат дафтари билан)", [])[0] == "«Muallimi soniy» (Husnixat daftari bilan)"
    assert to_latin("КИТOБ ВА ДAФТАР", [])[0] == "KITOB VA DAFTAR"  # lotin O va A aralashgan
    assert fix_mixed_script("Hilol-Nashr cafe, @hilol_reception, hilol.uz") == "Hilol-Nashr cafe, @hilol_reception, hilol.uz"
    assert to_latin("«Hilol-Nashr» нашриёти, hilol.uz", [])[0] == "«Hilol-Nashr» naşriyoti, hilol.uz"
    s = add_surrogate("👉 Ҳуcнихат")
    assert len(fix_mixed_script(s)) == len(s)  # uzunlik o'zgarmaydi: formatlash siljimaydi


def test_tricky_letters_official_rules():
    from app.textops import to_latin

    cases = {"тайёр": "tayyor", "қаердан": "qayerdan", "навое": "navoye", "тобеъинлардан": "tobeʼinlardan",
             "ноябрь": "noyabr", "фильмни": "filmni", "Айюбхон": "Ayyubxon", "истиъоза": "istiʼoza"}
    for cyr, lat in cases.items():
        assert to_latin(cyr, [])[0] == lat, (cyr, to_latin(cyr, [])[0])


def test_replace_handle():
    from telethon.helpers import add_surrogate
    from telethon.tl.types import MessageEntityMention

    from app.textops import replace_handle

    text = "✨ Hazrat\n✍️ @hilol_reception\n@hilolnashr_qoqon\n\n@hilolnashr"
    s = add_surrogate(text)
    m = MessageEntityMention(offset=s.rindex("@hilolnashr"), length=len("@hilolnashr"))
    bold = MessageEntityBold(offset=0, length=len(add_surrogate("✨ Hazrat")))
    out, ents = replace_handle(text, [bold, m], "hilolnashr", "@hilolnashr_uz")
    assert out == "✨ Hazrat\n✍️ @hilol_reception\n@hilolnashr_qoqon\n\n@hilolnashr_uz"
    o = add_surrogate(out)
    b, mm = sorted(ents, key=lambda e: e.offset)
    assert o[b.offset:b.offset + b.length] == add_surrogate("✨ Hazrat")
    assert o[mm.offset:mm.offset + mm.length] == "@hilolnashr_uz"
    assert replace_handle("Matn @HilolNashr.", [], "hilolnashr", "hilolnashr_uz")[0] == "Matn @hilolnashr_uz."


def test_store_name_routes_only_to_that_store():
    from types import SimpleNamespace as T

    from app.rules import analyze, store_names

    post = "✨ Бугун ва эртага Чорсудаги дўконимиз ишламайди\n\n⏺ Бошқа дўконларимиз одатдаги тартибда ишлайди."
    assert store_names(post) == {"chorsu"}
    assert store_names("журнал тез кунда барча дўконларимизда сотувга чиқади") == set()
    assert store_names("«Hilol-Nashr»нинг барча дўконларида нархлар бир хил") == set()
    assert store_names("ушбу китобни дўконларимиздан сотиб олинг") == set()
    qoqon = T(id=1, name="Hilol Nashr | Qo'qon", keywords="Qo'qon, Қўқон")
    chorsu = T(id=2, name="Hilol Nashr | Chorsu", keywords="Chorsu, Чорсу")
    got = {d.target_id: (d.send, d.scope) for d in analyze(post, [qoqon, chorsu]).decisions}
    assert got == {1: (False, "other"), 2: (True, "own")}
    # Chorsu kanali hali qo'shilmagan: hech qayerga chiqmaydi va hech kim so'ralmaydi
    got = {d.target_id: (d.send, d.scope) for d in analyze(post, [qoqon]).decisions}
    assert got == {1: (False, "other")}


def test_city_event_goes_only_to_that_city():
    from types import SimpleNamespace as T

    from app.rules import analyze

    post = ("📣 24-ноябрь куни Бухородаги Мир Араб олий мадрасасида китоб сайли ўтказилади\n\n"
            "Бухоролик китобхонларимизни китоб сайлида кутиб қоламиз! 😊\n \n📍 Манзил\n\n@hilolnashr")
    tg = [T(id=1, name="Hilol Nashr | Buxoro", keywords="Buxoro, Бухоро"), T(id=2, name="Hilol Nashr | Qo'qon", keywords="Qo'qon")]
    assert {d.target_id: (d.send, d.scope) for d in analyze(post, tg).decisions} == {1: (True, "own"), 2: (False, "other")}
    # kitob tavsifidagi shahar nomi postni mahalliy qilmaydi
    book = "Бухорода туғилган алломанинг ҳаёти ҳақида янги китоб"
    assert {d.scope for d in analyze(book, tg).decisions} == {"general"}


def test_store_list_matches_channel_names_without_keywords():
    """Haqiqiy kanal nomlari (kalit so'zlarsiz): "Кўкча, Абу Саҳий ва Хадрадаги" → uchta kanal; "Чорсу" faqat Chorsu."""
    from types import SimpleNamespace as T

    from app.rules import analyze

    names = ["Qo'qon", "Abu Saxiy", "Chorsu Xadra", "Ko'kcha", "Chorsu", "Yunusobod"]
    tg = [T(id=i, name="Hilol Nashr | " + n, keywords="") for i, n in enumerate(names)]

    def to(text):
        return sorted(names[d.target_id] for d in analyze(text, tg).decisions if d.send)

    assert to("✨ Бугун Кўкча, Абу Саҳий ва Хадрадаги дўконимиз ишламайди\n\n⏺ Бошқа дўконларимиз одатдаги тартибда ишлайди.") == [
        "Abu Saxiy", "Chorsu Xadra", "Ko'kcha"]
    assert to("✨ Бугун ва эртага Чорсудаги дўконимиз ишламайди") == ["Chorsu"]
    assert to("Хадрадаги дўконимиз ёпиқ") == ["Chorsu Xadra"]
    assert len(to("Сиз, азизлар учун дўконимиз очиқ")) == len(names)  # oddiy jumla — umumiy post


def test_short_event_started_post_goes_only_to_that_city():
    from types import SimpleNamespace as T

    from app.rules import analyze

    tg = [T(id=1, name="Hilol Nashr | Buxoro", keywords=""), T(id=2, name="Hilol Nashr | Jizzax", keywords="")]
    post = "📣 Бухорода «Китобхонлик мактаби» лойиҳасининг 4-сони бошланди\n\n@hilolnashr"
    assert {d.target_id: d.send for d in analyze(post, tg).decisions} == {1: True, 2: False}


def test_instance_lock_is_noop_on_sqlite():
    import asyncio

    from app.db import hold_instance_lock

    assert asyncio.run(hold_instance_lock(timeout=1)) is True


def test_bio_is_always_new_latin_but_keeps_brand_and_usernames():
    from app.pipeline import bio_new_latin

    old = "«Hilol nashr» nashriyotining Qo'qon filiali\n\n👥 Guruh: @Hilolnashr_qoqon\n\n📩 Murojaat uchun: @Hilol_Shahar\n\n📞 Telefon: +998 90 939 29 27"
    assert bio_new_latin(old) == ("«Hilol nashr» naşriyotining Qöqon filiali\n\n👥 Guruh: @Hilolnashr_qoqon\n\n"
                                  "📩 Murojaat uçun: @Hilol_Shahar\n\n📞 Telefon: +998 90 939 29 27")
    assert bio_new_latin("«Hilol nashr» нашриётининг Марғилон филиали") == "«Hilol nashr» naşriyotining Marğilon filiali"
    assert bio_new_latin("Çirçiq filiali") == "Çirçiq filiali"  # allaqachon yangi lotin — o'zgarmaydi


def test_flood_wait_message_is_friendly():
    from app.pipeline import _tg_problem

    msg = _tg_problem(RuntimeError("A wait of 661 seconds is required (caused by EditPhotoRequest)"))
    assert "12 daqiqa" in msg and "qayta urinib" in msg


def test_video_cover_is_kept_when_copying():
    from types import SimpleNamespace as NS

    from telethon.tl import types

    from app.pipeline import input_media

    doc = types.Document(id=1, access_hash=2, file_reference=b"r", date=None, mime_type="video/mp4", size=10, dc_id=2, attributes=[])
    cover = types.Photo(id=5, access_hash=6, file_reference=b"c", date=None, sizes=[], dc_id=2)
    with_cover = NS(media=types.MessageMediaDocument(document=doc, video=True, video_cover=cover, video_timestamp=3))
    out = input_media(with_cover)
    assert isinstance(out, types.InputMediaDocument) and out.video_cover.id == 5 and out.video_timestamp == 3 and out.id.id == 1
    plain = NS(media=types.MessageMediaDocument(document=doc, video=True))
    assert input_media(plain) is plain.media  # muqovasiz video avvalgidek
    assert input_media(NS(media="media-1")) == "media-1"


def test_premium_caption_limit_is_4096():
    # Haqiqiy post (34366): 31 ta kitob ro'yxati, izoh 2 394 belgi — Premium bilan sig'adi
    assert fits("a" * 2394, has_media=True, premium=True)
    assert fits("a" * 4096, has_media=True, premium=True) and not fits("a" * 4097, has_media=True, premium=True)
    assert not fits("a" * 2394, has_media=True, premium=False)

