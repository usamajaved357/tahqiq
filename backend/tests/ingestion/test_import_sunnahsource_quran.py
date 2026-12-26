"""S3 Quran import helpers: corrections, markup, stated ranges."""
import json

import pytest

from scripts.ingestion.build_hadith_h6 import CheckFailed
from scripts.ingestion.import_sunnahsource_quran import (
    CORRECTIONS, corrected, plain, quoted_share, stated_range, transliteration, whole_passages, word_pairs,
)


def rows(**kw):
    return {(1, int(k[1:])): v for k, v in kw.items()}


def test_a_shifted_run_moves_and_keeps_the_source_reference():
    out = corrected(rows(a1="one", a2="three", a3="four", a4="two"), {"moves": [["1:2", "1:3", 1], ["1:4", "1:4", -2]]})
    assert out == {(1, 1): ("one", None), (1, 3): ("three", "1:2"), (1, 4): ("four", "1:3"), (1, 2): ("two", "1:4")}


def test_a_dropped_row_leaves_the_ayah_empty():
    assert corrected(rows(a1="one", a2="one"), {"drop": ["1:2"]}) == {(1, 1): ("one", None)}


def test_split_and_colliding_rows_are_joined_in_order():
    assert corrected(rows(a1="x", a2="y"), {"joins": {"1:1": ["1:1", "1:2"]}}) == {(1, 1): ("x y", "1:1, 1:2")}
    assert corrected(rows(a1="x", a2="y"), {"moves": [["1:2", "1:2", -1]]}, "\n\n") == {(1, 1): ("x\n\ny", "1:1, 1:2")}


def test_a_row_cannot_be_corrected_twice():
    with pytest.raises(CheckFailed):
        corrected(rows(a1="x"), {"moves": [["1:1", "1:1", 1]], "drop": ["1:1"]})


def test_corrections_file_never_uses_a_row_twice_or_leaves_the_surah():
    fixes = json.loads(CORRECTIONS.read_text())
    texts = {(s, n): "x" for s in range(1, 115) for n in range(1, 287)}
    for spec in (*fixes["translations"].values(), *fixes["tafsirs"].values()):
        assert all(n >= 1 for _, n in corrected(texts, spec))


def test_markup_goes_words_and_paragraphs_stay():
    html = '<h2>Title</h2><p lang="ar" class="ar ">قال <span class="blue">الإمام :</span> نص &amp; نص</p><div class="ur page-number">صفحہ نمبر73</div><p>x<br/>y</p>'
    assert plain(html) == "Title\n\nقال الإمام : نص & نص\n\nx\n\ny"
    assert plain("page <quran ref=/44/5-5>445</quran>") == "page 445"  # a page number the source linked by mistake
    assert plain("حججنا على &amp;; 18-322 &amp;; حقيقة") == "حججنا على حقيقة"
    assert plain('<p>قال &amp;; 1-<span class="blue">526 &amp;; يقول:</span></p>') == "قال يقول:"
    assert plain("a < b and 3 > 2") == "a < b and 3 > 2"


def test_transliteration_keeps_the_letters_that_carry_meaning():
    assert transliteration("A<b>l</B>rra<u>h</U>eem<i>x</i>") == "A<b>l</b>rra<u>h</u>eemx"


def test_stated_range():
    assert stated_range("৩৫ হতে ৩৯ নং আয়াতের তাফসীর: ...") == (35, 39)
    assert stated_range("১১ ও ১২ নং আয়াতের তাফসীর:") == (11, 12)
    assert stated_range("২৭নং আয়াতের তাফসীর:") == (27, 27)
    assert stated_range("নামকরণ") is None


def test_quoted_share():
    said = word_pairs("قال في قوله قل هو الله احد يعني".split())
    assert quoted_share("قُلْ هُوَ اللَّهُ أَحَدٌ", said) == 1.0
    assert quoted_share("ٱللَّهُ ٱلصَّمَدُ", said) == 0.0


def test_a_passage_cut_at_ten_ayahs_is_whole_again():
    long = "x" * 61
    out = whole_passages([(long, {(26, n) for n in range(90, 100)}), (long, {(26, 104)})])
    assert out == [(long, (26, 90), {(26, n) for n in range(90, 105)}, (26, 90))]


def test_a_passage_over_a_surah_end_belongs_to_the_later_surah():
    long = "y" * 61
    out = whole_passages([(long, {(57, 29), (58, 1)}), (long, {(58, 1)})])
    assert out == [(long, (58, 1), {(58, 1)}, (57, 29))]


def test_short_stock_notes_are_not_one_passage():
    assert len(whole_passages([("See note to 2:191.", {(3, 195)}), ("See note to 2:191.", {(3, 197)})])) == 2
