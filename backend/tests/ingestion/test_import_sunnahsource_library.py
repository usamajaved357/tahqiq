"""S3 library import helpers: article blocks, citations, duas."""
import pytest

from scripts.ingestion.build_hadith_h6 import CheckFailed
from scripts.ingestion.import_sunnahsource_library import (
    AYAH_REF, HADITH_REF, Surahs, book_of, clean, companion_blocks, dua_letters, dua_parts, find_in_quran, judge, prophet_blocks,
    sirah_blocks, wife_blocks,
)


def test_clean_drops_bold_marks_and_keeps_the_words():
    assert clean("born in **613 AD**.\u200b  Then") == "born in 613 AD. Then"


def test_the_unnumbered_section_is_the_chapter_title():
    title, blocks = sirah_blocks({"chapter_id": "Chapter Six", "sections": [
        {"section_title": "First Year of Hijrah", "paragraphs": ["p1"]},
        {"section_number": 1, "section_title": "Quba", "paragraphs": ["p2"], "points": ["x"], "post_points_paragraphs": ["after"],
         "sub_sections": [{"sub_section_title": "Sub", "paragraphs": ["p3"]}]}]})
    assert title == "First Year of Hijrah"
    assert [(b.kind, b.level, b.text) for b in blocks] == [
        ("paragraph", 0, "p1"), ("heading", 1, "Quba"), ("paragraph", 0, "p2"), ("point", 0, "x"), ("paragraph", 0, "after"),
        ("heading", 2, "Sub"), ("paragraph", 0, "p3")]


def test_an_unknown_field_stops_the_import():
    with pytest.raises(CheckFailed):
        sirah_blocks({"chapter_id": "c", "sections": [{"section_title": "t", "section_number": 1, "footnotes": ["lost"]}]})


def test_companion_and_wife_blocks_keep_order():
    _, c = companion_blocks({"title": "t", "sections": [{"heading": "H", "content": [
        {"paragraph": "a"}, {"subheading": "S", "content": [{"paragraph": "b"}, {"list": ["l1", "l2"]}]}]}]})
    assert [b.text for b in c] == ["H", "a", "S", "b", "l1", "l2"] and c[2].level == 2
    _, w = wife_blocks({"title": "t", "sections": [{"heading": "H", "content": "x", "points": [{"title": "T", "detail": "d"}]}]})
    assert (w[-1].label, w[-1].text) == ("T", "d")


def test_prophet_citations_carry_their_place_and_type():
    _, blocks = prophet_blocks({"title": "t", "sections": [{"heading": "H", "subtitle": "s", "sub_headings": [
        {"sub_heading": "h", "detail": "d", "references": [{"reference_type": "Quranic Narrative", "items": [
            {"full_text": '"q" Surah Hud, Verse 61', "translation": "q"}, {"translation": "only this"}]}]}]}]})
    cites = [b for b in blocks if b.kind == "citation"]
    assert [(b.path, b.text) for b in cites] == [((0, 0, 0, 0), '"q" Surah Hud, Verse 61'), ((0, 0, 0, 1), "only this")]


def test_surah_names_in_their_many_spellings():
    s = Surahs({2: "Al-Baqara", 7: "Al-A'raaf", 26: "Ash-Shu'araa", 20: "Taa-Haa", 36: "Yaseen", 3: "Aal-i-Imraan", 51: "Adh-Dhaariyat",
                4: "An-Nisaa", 114: "An-Naas", 21: "Al-Anbiyaa", 78: "An-Naba"})
    assert [s.number(x) for x in ("Al-Baqarah", "al-A'raf", "al-Shu'ara", "Taha", "Ya-Sin", "Al Imran", "Az-Zariyat")] == [2, 7, 26, 20, 36, 3, 51]
    assert [s.number(x) for x in ("An-Nisa", "An-Nas", "Al-Anbiya", "An-Naba")] == [4, 114, 21, 78]  # near twins
    assert s.number("Nowhere") is None


def test_references_are_read():
    m = AYAH_REF.search("... (Surat al-A'raf, Verse 115-116)")
    assert (m[1], m[2], m[3]) == ("al-A'raf", "115", "116")
    m = HADITH_REF.search("(Sahih al-Bukhari, Hadith No. 3364)")
    assert (book_of(m[1]), m[2]) == ("bukhari", "3364")
    assert book_of("Sunan at-Tirmidhi 5/291") == "tirmidhi" and book_of("Kanzul Ummal") is None


def test_a_dua_is_found_where_it_really_is():
    quran = {(29, 30): dua_letters("قال رب انصرني على القوم المفسدين"), (37, 100): dua_letters("رب هب لي من الصالحين"),
             (37, 101): dua_letters("فبشرناه بغلام حليم")}
    victory = dua_parts("رَبِّ انْصُرْنِیْ عَلَی الْقَوْمِ الْمُفْسِدِیْنَ")
    assert find_in_quran(victory, quran, (37, 100, 100)) == ("corrected", [(29, 30)])
    assert find_in_quran(dua_parts("رب هب لی من الصلحین"), quran, (37, 100, 100)) == ("confirmed", [(37, 100)])
    assert find_in_quran(dua_parts("اللهم انت حسنت خلقي فحسن خلقي"), quran, None) is None


def test_a_dua_reference_is_judged_by_where_the_words_are():
    there = (1, "bukhari", "142", 1.0)
    assert judge([there], {"bukhari"}, {("bukhari", "142")})[0] == "confirmed"
    assert judge([there], {"bukhari"}, set())[0] == "confirmed"  # "Vol. 2, Pg. 899" can only be tested by book
    assert judge([there], {"bukhari"}, {("bukhari", "5640")}) == ("corrected", [there])
    assert judge([(1, "bukhari", "142", 0.8)], {"bukhari"}, {("bukhari", "142")})[0] == "similar"
    assert judge([(2, "tirmidhi", "3431", 1.0)], {"bukhari"}, {("bukhari", "5640")})[0] == "found_elsewhere"
    assert judge([(2, "tirmidhi", "3431", 0.8)], {"bukhari"}, {("bukhari", "5640")}) == ("not_found", [])
