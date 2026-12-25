"""S3 import helpers: footnotes, lost combined numbers, joined text."""
import pytest

from scripts.ingestion.build_hadith_h6 import CheckFailed
from scripts.ingestion.import_sunnahsource_hadith import (
    attributed_grade, english, fill_zero_labels, heading_only, in_book_key, printed_numbers, split_footnotes, urdu,
)


def test_footnotes_are_cut_and_only_their_markers_removed():
    body, notes = split_footnotes("لا نرى 1 بذلك بأسا } رواه النسائي 2 .\n1 - في الأصل.\n2 - صحيح. رواه النسائي ( 3 / 199 ).")
    assert body == "لا نرى بذلك بأسا } رواه النسائي ."
    assert notes.startswith("1 - في الأصل") and "199" in notes


def test_footnotes_that_do_not_start_at_one():
    body, notes = split_footnotes("رواه مسلم (1726) .\n5 - صحيح. رواه مسلم ( 1933 ).")
    assert body == "رواه مسلم ." and notes.startswith("5 -")


def test_real_numbers_in_the_text_stay():
    body, _ = split_footnotes("وقوموا لله قانتين [ البقرة : 238] متفق عليه 1 .\n1 - صحيح.")
    assert "238" in body and body.endswith("متفق عليه .")
    assert split_footnotes("نص بلا حواش 3") == ("نص بلا حواش 3", None)


def test_zero_labels_become_the_missing_pairs():
    assert fill_zero_labels(["6039", "0", "6042"]) == ["6039", "6040, 6041", "6042"]
    assert fill_zero_labels(["6276", "0", "0", "6281"]) == ["6276", "6277, 6278", "6279, 6280", "6281"]
    with pytest.raises(CheckFailed):
        fill_zero_labels(["1", "0", "3"])


def test_text_joining():
    assert english({"book": "malik", "narrator": "He said, \"Three things are:", "english": "a, b and c.\""}) == "He said, \"Three things are: a, b and c.\""
    assert english({"book": "bulugh", "narrator": "Narrated Jabir (RA):", "english": "We used to"}) == "Narrated Jabir (RA):\n\nWe used to"
    assert urdu({"urdu_narrator": "ہم سے بیان کیا کہ", "urdu": "فرمایا\\nاور"}) == "ہم سے بیان کیا کہ فرمایا\nاور"
    assert urdu({"urdu_narrator": None, "urdu": " "}) is None


def test_headings_references_and_grades():
    assert heading_only({"arabic": "باب تَحْرِيمِ الْخَمْرِ", "english": ""})
    assert not heading_only({"arabic": "باب طلب العلم\nحدثني عن مالك", "english": ""})
    assert in_book_key("Book 7, Hadith 14") == ("7", 14)
    assert in_book_key("Introduction, Hadith 1") == ("introduction", 1)
    assert in_book_key("") is None
    assert attributed_grade("ضَعِيف (الألباني)") == ("ضَعِيف", "الألباني")
    assert attributed_grade("Sahih") is None


def test_printed_numbers_inside_bulugh():
    assert printed_numbers("284 ـ وَلِأَبِي دَاوُدَ") == ("وَلِأَبِي دَاوُدَ", [])
    assert printed_numbers("677 678- وَعَنْ عَائِشَةَ") == ("وَعَنْ عَائِشَةَ", [])
    text = "مُتَّفَقٌ عَلَيْهِ . 845 - وَعَنْ سَعْدٍ"
    assert printed_numbers(text) == (text, ["845"])
    assert printed_numbers("[ الأحزاب : 21 ] رواه") == ("[ الأحزاب : 21 ] رواه", [])
