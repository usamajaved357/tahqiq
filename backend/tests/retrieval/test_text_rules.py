"""Search text rules on real strings from the corpus."""
from app.core.arabic import normalize_ar
from app.core.hadith_text import is_reference_stub
from app.repositories.sql_text import arabic_terms
from scripts.ingestion.ingest_quran_search_text import strip_basmala


def test_normalize_matches_typed_arabic():
    assert normalize_ar("وَأَقِيمُوا الصَّلاَةَ") == "واقيموا الصلاه"
    assert normalize_ar("قَالَ رَسُولُ اللَّهِ ﷺ") == "قال رسول الله صلي الله عليه وسلم"
    assert normalize_ar("عَنْ أَبِي هُرَيْرَةَ (١) . . . . .") == "عن ابي هريره"


def test_ali_is_not_a_stopword():
    assert arabic_terms("علي بن أبي طالب") == ["علي", "بن", "ابي", "طالب"]
    assert arabic_terms("في الصلاة") == ["الصلاه"]


def test_reference_stubs():
    # Sahih Muslim 6086 / Bukhari 690.2 / Tirmidhi 226: chain + "like it"
    assert is_reference_stub("وحدثنا ابن نمير، حدثنا عبيد الله بن موسى، أخبرنا حسن بن صالح، عن سماك، بهذا الإسناد مثله")
    assert is_reference_stub("حَدَّثَنَا أَبُو نُعَيْمٍ، عَنْ سُفْيَانَ، عَنْ أَبِي إِسْحَاقَ، نَحْوَهُ بِهَذَا")
    assert is_reference_stub("وحدثنا قتيبة، عن مالك، نحوه")
    # a real hadith that happens to say "مثله" is not a stub
    assert not is_reference_stub('حدثنا مسدد، حدثنا يحيى، عن شعبة، عن قتادة، عن أنس، عن النبي صلى الله عليه وسلم قال "لا يؤمن أحدكم حتى يحب لأخيه ما يحب لنفسه"')
    assert not is_reference_stub("قال رسول الله صلى الله عليه وسلم من صام رمضان إيمانا واحتسابا غفر له ما تقدم من ذنبه ومن قام ليلة القدر مثله في الأجر وزيادة كثيرة لا يعلمها إلا الله تعالى وحده وهذا نص طويل يتجاوز الحد المعتبر للإحالة")


def test_strip_basmala_only_as_prefix():
    assert strip_basmala("بِسْمِ ٱللَّهِ ٱلرَّحْمَٰنِ ٱلرَّحِيمِ الٓمٓ") == "الٓمٓ"
    assert strip_basmala("﻿بسم الله الرحمن الرحيم قل هو الله أحد") == "قل هو الله أحد"
    # 27:30 — the basmala inside the ayah stays
    t = "إِنَّهُۥ مِن سُلَيْمَٰنَ وَإِنَّهُۥ بِسْمِ ٱللَّهِ ٱلرَّحْمَٰنِ ٱلرَّحِيمِ"
    assert strip_basmala(t) == t


def test_turkish_commentary_is_cut_after_the_translation():
    from app.core.hadith_text import clean_translation
    # Bukhari: Fath al-Bari commentary appended
    assert clean_translation("tr", 'Abdullah r.a. dedi ki: "Ay yarıldı." Fethu\'l-Bari Açıklaması: "Ayın" Nebi döneminde') == 'Abdullah r.a. dedi ki: "Ay yarıldı."'
    # Muslim: Davudoğlu commentary / Ibn Majah "AÇIKLAMA :"
    assert clean_translation("tr", "Suyu dökünmek demektir diye rivayet edildi. DAVUDOĞLU AÇIKLAMA: İfada") == "Suyu dökünmek demektir diye rivayet edildi."
    assert clean_translation("tr", "Bu hadisi Ebu Davud da rivayet etmiştir. AÇIKLAMA : Hadiste geçen") == "Bu hadisi Ebu Davud da rivayet etmiştir."
    # web "click here" link text
    assert clean_translation("tr", "Bu hadis birinci hadisten daha sahihtir. BU HADİS’İN EBU DAVUD RİVAYETİ VE AÇIKLAMA İÇİN BURAYA TIKLAYIN") == "Bu hadis birinci hadisten daha sahihtir."
    # a header before any translation: keep the text whole
    t = "BU SAYFA AHMED DAVUDOĞLU ŞERHLİ TÜRK NÜSHASINDA ATLANMIŞ."
    assert clean_translation("tr", t) == t
    # other languages are not cut; scraped markup is removed
    assert clean_translation("en", "He said: AÇIKLAMA : x") == "He said: AÇIKLAMA : x"
    assert clean_translation("ur", "کفر ہے ۔ <ہیڈنگ 2> </ہیڈنگ 2>") == "کفر ہے ۔"
    assert clean_translation("ur", "الْكَوْثَرَ ﴿<http : //tanzil.net/>﴾ فَصَلِّ") == "الْكَوْثَرَ ﴿ ﴾ فَصَلِّ"


def test_chain_closed_by_bare_reference_word_is_a_stub():
    # Bukhari 402.2 ("Narrated Anas: as above"), Bukhari 127
    assert is_reference_stub("حَدَّثَنَا ابْنُ أَبِي مَرْيَمَ، قَالَ أَخْبَرَنَا يَحْيَى بْنُ أَيُّوبَ، قَالَ حَدَّثَنِي حُمَيْدٌ، قَالَ سَمِعْتُ أَنَسًا، بِهَذَا‏.‏")
    assert is_reference_stub("حَدَّثَنَا عُبَيْدُ اللَّهِ بْنُ مُوسَى عَنْ مَعْرُوفِ بْنِ خَرَّبُوذَ عَنْ أَبِي الطُّفَيْلِ عَنْ عَلِيٍّ بِذَلِكَ‏.‏")
    # "بهذا" inside a report is not a reference
    assert not is_reference_stub("قال رسول الله صلى الله عليه وسلم بهذا امرت فاعملوا به")


def test_turkish_edition_markers_removed():
    from app.core.hadith_text import clean_translation
    assert clean_translation("tr", "{…} Bize yine Muhammed b. El-Müsennâ rivayet etti.") == "Bize yine Muhammed b. El-Müsennâ rivayet etti."
    assert clean_translation("tr", "{m-137} Bize Yahya b. Habib rivayet etti.") == "Bize Yahya b. Habib rivayet etti."
    assert clean_translation("tr", "Allah {Rabbiniz} dedi") == "Allah {Rabbiniz} dedi"


def test_urdu_footnote_signs_are_hidden():
    from app.core.hadith_text import clean_translation

    assert clean_translation("ur", "وضو نہیں کرتے تھے ۱؎۔") == "وضو نہیں کرتے تھے۔"
    assert clean_translation("ur", "بارہ رکعتیں ۱۲ پڑھیں") == "بارہ رکعتیں ۱۲ پڑھیں"


def test_urdu_keeps_its_letters_and_arabic_is_still_unified():
    from app.core.embedding_client import prepare_text
    assert prepare_text("آپ ﷺ نے فرمایا") == "آپ صلی اللہ علیہ وسلم نے فرمایا"
    assert prepare_text("سورۂ فاتحہ پڑھی گئی") == "سورۂ فاتحہ پڑھی گئی"
    assert prepare_text("الْأَعْمَالُ بِالنِّيَّةِ") == "الاعمال بالنيه"
    assert prepare_text("الأعمال", "ur") == "الأعمال"     # a stored Urdu text, known to be Urdu
    assert prepare_text("  two   words ") == "two words"


def test_urdu_narrator_chain_is_left_out_of_the_embedding():
    from app.core.urdu import without_chain
    chain = "ہم سے سلیمان بن حرب نے بیان کیا ، کہا ہم سے حماد نے بیان کیا ، ان سے ثابت نے اور ان سے انس بن مالک "
    report = "رضی اللہ عنہ نے بیان کیا کہ نبی کریم صلی اللہ علیہ وسلم نے فرمایا سحری کھاؤ کہ سحری میں برکت ہوتی ہے"
    assert without_chain(chain + report) == "سے انس بن مالک " + report
    # no chain, or nothing left after it: unchanged
    short = "انس رضی اللہ عنہ کہتے ہیں کہ رسول اللہ صلی اللہ علیہ وسلم نے فرمایا سحری کھاؤ"
    assert without_chain(short) == short
    assert without_chain(chain + "رضی اللہ عنہ نے یہی بیان کیا") == chain + "رضی اللہ عنہ نے یہی بیان کیا"
