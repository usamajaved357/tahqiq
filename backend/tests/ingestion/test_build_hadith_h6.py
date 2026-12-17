"""H6 build helpers: printed-label parts and the text used to find a compilation's source."""
from scripts.ingestion.build_hadith_h6 import PairIndex, label_parts, match_tokens


def test_label_parts():
    assert label_parts("3722, 3723") == ["3722", "3723"]
    assert label_parts("9775/ 9776") == ["9775", "9776"]
    assert label_parts("8 a") == ["8 a"]
    assert label_parts("2855b") == ["2855b"]


def test_match_tokens_drops_salutations_everywhere():
    a = match_tokens("قال رسول الله صلى الله عليه وسلم: إنما الأعمال بالنيات")
    b = match_tokens("قال رسول الله ﷺ: إنما الأعمال بالنيات")
    assert a == b
    assert "وسلم" not in a
    assert match_tokens("عن أبي هريرة رضي الله عنه قال") == match_tokens("عن أبي هريرة قال")


def test_match_tokens_cuts_the_compilers_attribution_only_in_quotations():
    text = "وعن أبي سعيد قال: قال رسول الله: لا يقطع الصلاة شيء وادرءوا ما استطعتم فإنما هو شيطان. رواه أبو داود"
    quoted = match_tokens(text, quoted=True)
    assert quoted[0] == "عن"
    assert "رواه" not in quoted and "داود" not in quoted
    assert "رواه" in match_tokens(text)


def test_match_tokens_keeps_an_early_rawahu():
    # «رواه» in the first 60% is part of the report, not the compiler's attribution
    text = "رواه فلان عن فلان أنه قال كلاما طويلا في الصلاة والزكاة والصيام والحج"
    assert match_tokens(text, quoted=True)[0] == "رواه"


def test_pair_index_finds_the_quoted_hadith():
    idx = PairIndex()
    idx.add(1, 10, "حدثنا محمد حدثنا أبو أسامة عن مجالد عن أبي الوداك عن أبي سعيد قال قال رسول الله "
                   "صلى الله عليه وسلم لا يقطع الصلاة شيء وادرءوا ما استطعتم فإنما هو شيطان")
    idx.add(2, 10, "حدثنا قتيبة حدثنا الليث عن نافع عن ابن عمر أن رسول الله ﷺ نهى عن بيع الثمر حتى يبدو صلاحه")
    n, scored = idx.find("وعن أبي سعيد قال: قال رسول الله صلى الله عليه وسلم: لا يقطع الصلاة شيء "
                         "وادرءوا ما استطعتم فإنما هو شيطان. رواه أبو داود", quoted=True)
    assert scored[0][1] == 1 and scored[0][0] >= 0.9
    assert all(c < 0.3 for c, h in scored if h == 2)  # shares only «رسول الله»
