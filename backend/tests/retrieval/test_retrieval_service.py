"""RetrievalService logic with fake repositories — no database, no model."""
from app.repositories.ayah_repository import AyahRecord
from app.repositories.embedding_repository import VectorHit
from app.repositories.hadith_repository import GradingRecord, HadithRecord, pick_citation
from app.services.grades import grade_category, passes_grade_filter
from app.services.retrieval_service import RetrievalService, display_gradings, fuse


class FakeEmbedder:
    def embed_query(self, query):
        return [0.0] * 384


class FakeEmbeddings:
    def __init__(self, ayah=(), hadith=(), hadith_ur=()):
        self.hits = {"ayah": list(ayah), "hadith": list(hadith)}
        self.hadith_ur = list(hadith_ur)

    def search(self, vector, source_type, limit, languages):
        assert languages == ("ar", "en")
        return [VectorHit(i, "ar", 0.9 - n / 100) for n, i in enumerate(self.hits[source_type][:limit])]

    def search_preferring(self, vector, source_type, limit, language):
        assert (source_type, language) == ("hadith", "ur")
        return [VectorHit(i, "ur", 0.9) for i in self.hadith_ur[:limit]]


class FakeAyahs:
    def __init__(self, recs, keyword=(), other_english=()):
        self.recs, self.kw, self.other = recs, list(keyword), list(other_english)

    def keyword_search_other_english(self, query, limit):
        return self.other[:limit]

    def get_many(self, ids, languages):
        return {i: self.recs[i] for i in ids if i in self.recs}

    def keyword_search(self, query, limit):
        return self.kw[:limit]

    def surah_names(self):
        return {2: ["Al-Baqara", "سورة البقرة"], 112: ["Al-Ikhlaas", "سورة الإخلاص"]}

    def find_ids(self, surah, ayah_from, ayah_to, max_ayahs):
        return [i for i, r in self.recs.items() if r.surah_number == surah
                and (ayah_from is None or ayah_from <= r.ayah_number <= ayah_to)][:max_ayahs]


class FakeHadith:
    def __init__(self, recs, keyword=()):
        self.recs, self.kw = recs, list(keyword)

    def get_many(self, ids, languages):
        return {i: self.recs[i] for i in ids if i in self.recs}

    def keyword_search(self, query, limit):
        return self.kw[:limit]

    def find_by_number(self, collection, number):
        return [(i, "sunnah") for i, r in self.recs.items() if r.collection_slug == collection and r.hadith_number == number]


SLUG = {"Sahih al-Bukhari": "bukhari", "Sahih Muslim": "muslim", "Sunan Abu Dawud": "abudawud",
        "Jami At-Tirmidhi": "tirmidhi", "Sunan Ibn Majah": "ibnmajah", "Musnad Ahmad": "ahmad",
        "Riyad as-Salihin": "riyadussalihin", "Mishkat al-Masabih": "mishkat"}


def H(i, coll, num, related=(), grades=(), en=None, sources=(), cited_in=()):
    slug = SLUG[coll]
    return HadithRecord(i, coll, None, 1, "Book", None, str(num), f"نص {i}", list(related), "unverified",
                        {"en": en} if en else {}, [G(*g) for g in grades], collection_slug=slug,
                        kind="compilation" if slug in ("riyadussalihin", "mishkat") else "primary",
                        sources=list(sources), cited_in=list(cited_in))


def G(grader, grade, language="en", grader_id=None, grader_ar=None):
    return GradingRecord(grader, grade, language, None, grader_ar, grader_id)


def service(hadith_recs, sem=(), kw=(), ayahs=None, ayah_sem=(), ayah_kw=()):
    return RetrievalService(FakeEmbedder(), FakeEmbeddings(ayah_sem, sem),
                            FakeAyahs(ayahs or {}, ayah_kw), FakeHadith(hadith_recs, kw))


def test_fuse_rewards_agreement_and_keeps_first_rank_only():
    order, score, via = fuse({"semantic": [1, 2, 3, 1], "keyword": [3, 4]})
    assert order[0] == 3  # found by both lists
    assert via[3] == ["semantic", "keyword"]
    assert set(order) == {1, 2, 3, 4}


def test_grade_categories():
    assert grade_category("Hasan Sahih") == "sahih"
    assert grade_category("Daif Isnaad") == "da_if"
    assert grade_category("Sahih Isnaad Mursal") == "da_if"
    assert grade_category("Isnaad Hasan") == "hasan"
    assert grade_category("Batil") == "mawdu"
    assert grade_category("Maqtu") is None
    assert grade_category("-") is None


def test_grade_categories_sunnah_com_spellings():
    # spellings found in the sunnah.com data (2026-12-02)
    assert grade_category("Ṣaḥīḥ") == "sahih"
    assert grade_category("Sahīh") == "sahih"
    assert grade_category("Ḥasan") == "hasan"
    assert grade_category("Da’if") == "da_if"
    assert grade_category("Ḍaʿīf") == "da_if"
    assert grade_category("Da if") == "da_if"
    assert grade_category("Dai'f (Darussalam) [ because it is interrupted]") == "da_if"
    assert grade_category("Isnād Da'īf Jiddan") == "da_if"
    assert grade_category("Muttafaqun 'alayh") == "sahih"
    assert grade_category("Agreed upon") == "sahih"
    assert grade_category("صحیح") == "sahih"          # Persian yeh
    assert grade_category("إسنادہ ضعيف") == "da_if"
    assert grade_category("لم تتمّ دراسته") is None    # "not yet studied"
    # qawi / jayyid = accepted, between hasan and sahih -> filtered as hasan
    assert grade_category("Qawi (Darussalam)") == "hasan"
    assert grade_category("lts isnad is Qawi") == "hasan"
    assert grade_category("Its isnad is Jayyid") == "hasan"
    assert grade_category("إسناده قوي") == "hasan"
    assert grade_category("إِسْنَاده جيد") == "hasan"
    assert grade_category("إسناده قوي على شرط مسلم، رجاله ثقات") == "hasan"
    assert grade_category("صحيح، وهذا إسناد قوي") == "sahih"
    assert grade_category("إسناده ليس بالقوي") == "da_if"       # "not strong"
    assert grade_category("ليس بذاك القوي") == "da_if"
    assert grade_category("Da'of (Darussalam) [ because 'Abdur- Rahman al-Musli is unknown") == "da_if"
    assert grade_category("D’eef because it is interrupted") == "da_if"
    assert grade_category("مقطوع") is None                       # describes the report, not its strength
    assert grade_category("1819") is None
    assert grade_category("صَحِيحٌ") == "sahih"         # harakat
    assert grade_category("صـحـيـح") == "sahih"         # tatweel
    assert grade_category("مُتَّفَقٌ عَلَيْهِ") == "sahih"
    assert grade_category("ضَعِيف جدا") == "da_if"
    assert grade_category("حـسـن") == "hasan"


def test_grade_filter_any_grading_and_ungraded():
    assert passes_grade_filter([], None)  # no filter: everything, even ungraded
    assert not passes_grade_filter([], ["sahih"])
    assert passes_grade_filter([], ["sahih", "ungraded"])
    # two scholars disagree: passes if ANY grading is in the selected set
    assert passes_grade_filter(["Daif", "Hasan"], ["hasan"])
    assert not passes_grade_filter(["Daif"], ["sahih", "hasan"])


def test_hit_expands_to_its_cross_referenced_versions():
    recs = {
        1: H(1, "Sunan Abu Dawud", 10, related=[2, 3], grades=[("Al-Albani", "Sahih")]),
        2: H(2, "Sahih al-Bukhari", 5, related=[1, 3]),
        3: H(3, "Musnad Ahmad", "٧", related=[1, 2]),
    }
    res = service(recs, sem=[1]).retrieve("q")
    assert len(res.hadith) == 1
    versions = res.hadith[0].versions
    assert [v.hadith_id for v in versions] == [1, 2, 3]  # direct hit first, then book order
    assert versions[0].direct_hit and not versions[1].direct_hit
    assert versions[0].gradings == [{"grader": "Al-Albani", "grade": "Sahih", "category": "sahih", "language": "en"}]


def test_linked_hits_share_one_group_but_a_shared_related_version_does_not_merge():
    recs = {
        1: H(1, "Sahih Muslim", 1, related=[2, 9]),
        2: H(2, "Sahih al-Bukhari", 2, related=[1]),
        5: H(5, "Sunan Ibn Majah", 5, related=[9]),
        9: H(9, "Musnad Ahmad", "٩", related=[1, 5]),  # composite hub linked to both reports
    }
    res = service(recs, sem=[1, 5, 2]).retrieve("q")
    groups = [[v.hadith_id for v in g.versions] for g in res.hadith]
    assert groups[0][:2] == [2, 1] or set(groups[0][:2]) == {1, 2}  # hits 1 and 2 linked -> one report
    assert any(5 in g for g in groups[1:])  # 5 stays its own report
    assert sum(g.count(9) for g in groups) == 1  # the shared version appears once


def test_grade_filter_drops_hits_and_related_versions():
    recs = {
        1: H(1, "Sunan Abu Dawud", 1, related=[2], grades=[("Al-Albani", "Daif")]),
        3: H(3, "Sunan Abu Dawud", 3, related=[4], grades=[("Al-Albani", "Sahih")]),
        4: H(4, "Jami At-Tirmidhi", 4, related=[3], grades=[("Al-Albani", "Daif")]),
    }
    res = service(recs, sem=[1, 3]).retrieve("q", grade_filter=["sahih"])
    assert [[v.hadith_id for v in g.versions] for g in res.hadith] == [[3]]


def test_translation_falls_back_to_english():
    recs = {1: H(1, "Sahih al-Bukhari", 1, en="Actions are by intentions")}
    v = service(recs, sem=[1]).retrieve("q", user_language="ur").hadith[0].versions[0]
    assert (v.translation_language, v.translation) == ("en", "Actions are by intentions")


def test_quran_hits_carry_translation_and_match_source():
    ayahs = {7: AyahRecord(7, 2, "البقرة", "Al-Baqara", 255, "الله لا اله الا هو", {"en": ("Saheeh International", "Allah - there is no deity")})}
    res = service({}, ayahs=ayahs, ayah_sem=[7], ayah_kw=[7]).retrieve("kursi")
    a = res.quran[0]
    assert (a.surah, a.ayah, a.translator) == (2, 255, "Saheeh International")
    assert a.matched_by == ["semantic", "keyword"]


def test_reference_parser():
    from app.services.reference_parser import AyahRef, HadithRef, ReferenceParser
    p = ReferenceParser({2: ["Al-Baqara", "سُورَةُ البَقَرَةِ"], 112: ["Al-Ikhlaas", "سُورَةُ الإِخۡلَاصِ"], 36: ["Yaseen", "سُورَةُ يسٓ"]})
    assert p.parse("Ayat al-Kursi") == ([AyahRef(2, 255, 255)], [])
    assert p.parse("what does 2:285-286 say") == ([AyahRef(2, 285, 286)], [])
    assert p.parse("Surah al-Ikhlas equals a third") == ([AyahRef(112)], [])
    assert p.parse("سورة الإخلاص") == ([AyahRef(112)], [])
    assert p.parse("surah yasin") == ([AyahRef(36)], [])
    assert p.parse("Bukhari 1") == ([], [HadithRef("bukhari", "1")])
    assert p.parse("Musnad Ahmad 4863") == ([], [HadithRef("ahmad", "4863")])
    assert p.parse("مسند أحمد ٤٨٦٣") == ([], [HadithRef("ahmad", "4863")])
    assert p.parse("Sahih Muslim 8 a") == ([], [HadithRef("muslim", "8a")])
    assert p.parse("Muslim 8a") == ([], [HadithRef("muslim", "8a")])
    assert p.parse("Hisn al-Muslim 5") == ([], [HadithRef("hisn", "5")])  # not "Muslim 5"
    assert p.parse("Muwatta Malik 963") == ([], [HadithRef("malik", "963")])
    assert p.parse("موطأ مالك 963") == ([], [HadithRef("malik", "963")])
    assert p.parse("Anas ibn Malik 5 things") == ([], [])  # a name, not the Muwatta
    assert p.parse("Riyad as-Salihin 1234") == ([], [HadithRef("riyadussalihin", "1234")])
    assert p.parse("bukhari 1 and muslim 2699") == ([], [HadithRef("bukhari", "1"), HadithRef("muslim", "2699")])
    assert p.parse("Muslim and Christian relations") == ([], [])
    assert p.parse("fasting is prescribed for you") == ([], [])


def test_referenced_hadith_comes_first_even_when_filtered_out():
    recs = {1: H(1, "Sunan Abu Dawud", 23, grades=[("Al-Albani", "Daif")]),
            2: H(2, "Sahih al-Bukhari", 5, grades=[("Ijma (Sahihayn)", "Sahih")])}
    res = service(recs, sem=[2]).retrieve("Abu Dawud 23", grade_filter=["sahih"])
    firsts = [g.versions[0] for g in res.hadith]
    assert (firsts[0].hadith_id, firsts[0].matched_by) == (1, ["reference"])
    assert [v.hadith_id for v in firsts] == [1, 2]


def test_named_passage_ayah_comes_first():
    ayahs = {7: AyahRecord(7, 2, "البقرة", "Al-Baqara", 255, "الله لا اله الا هو", {}),
             8: AyahRecord(8, 2, "البقرة", "Al-Baqara", 1, "الم", {})}
    res = service({}, ayahs=ayahs, ayah_sem=[8]).retrieve("Ayat al-Kursi")
    assert [(a.ayah, a.matched_by) for a in res.quran] == [(255, ["reference"]), (1, ["semantic"])]


def test_same_text_in_the_same_book_is_one_group():
    # one report under two numbers (e.g. Bukhari 5323/5324), not linked in the data
    long = "حدثنا عبد الله بن يوسف قال اخبرنا مالك عن نافع عن ابن عمر ان رسول الله صلى الله عليه وسلم قال"
    recs = {1: H(1, "Sahih al-Bukhari", 5323), 2: H(2, "Sahih al-Bukhari", 5324), 3: H(3, "Sahih Muslim", 10),
            4: H(4, "Sahih al-Bukhari", 7), 5: H(5, "Sahih al-Bukhari", 8)}
    recs[1].text_ar = recs[2].text_ar = recs[3].text_ar = long
    recs[4].text_ar = recs[5].text_ar = "وحدثنا قتيبة عن مالك نحوه"  # short: repeats without being one report
    groups = service(recs, sem=[1, 4, 3, 2, 5]).retrieve("q").hadith
    nums = [sorted(v.hadith_number for v in g.versions) for g in groups]
    assert ["5323", "5324"] in nums
    assert ["10"] in nums  # same text in another book is not grouped without a link
    assert ["7"] in nums and ["8"] in nums


def test_semantic_hits_below_min_similarity_are_dropped_but_keyword_hits_stay():
    # fake similarities: 0.90, 0.89, 0.88, ...
    ayahs = {i: AyahRecord(i, 2, "البقرة", "Al-Baqara", i, f"آية {i}") for i in range(1, 6)}
    svc = RetrievalService(FakeEmbedder(), FakeEmbeddings(ayah=[1, 2, 3, 4]), FakeAyahs(ayahs, keyword=[5]),
                           FakeHadith({}), min_similarity=0.885)
    got = {a.ayah for a in svc.retrieve("q").quran}
    assert got == {1, 2, 5}


def test_compilation_entry_sits_inside_the_report_it_quotes():
    recs = {
        1: H(1, "Sahih al-Bukhari", 1, cited_in=[7]),
        7: H(7, "Riyad as-Salihin", 1, sources=[1]),
        8: H(8, "Mishkat al-Masabih", 1, sources=[1]),
    }
    recs[1].cited_in.append(8)
    res = service(recs, sem=[7, 1]).retrieve("q")  # the compilation entry ranks first
    assert len(res.hadith) == 1  # one report, never a duplicate result
    v = res.hadith[0].versions
    assert [x.hadith_id for x in v] == [1, 7, 8]  # the book first, then the compilations
    assert v[1].direct_hit and v[1].kind == "compilation" and not v[2].direct_hit


def test_compilation_entry_without_a_source_is_shown_on_its_own():
    recs = {7: H(7, "Riyad as-Salihin", 1)}
    res = service(recs, sem=[7]).retrieve("q")
    assert [[x.hadith_id for x in g.versions] for g in res.hadith] == [[7]]


def test_gradings_in_the_reader_language_plus_graders_only_in_the_other():
    gs = [G("Al-Albani", "Sahih", "en", 1, "الألباني"), G("Al-Albani", "صحيح", "ar", 1, "الألباني"),
          G("Zubair Ali Zai", "حسن", "ar", 5, "زبير علي زئي")]
    assert [(g["grader"], g["grade"]) for g in display_gradings(gs, "en")] == [("Al-Albani", "Sahih"), ("Zubair Ali Zai", "حسن")]
    assert [(g["grader"], g["grade"]) for g in display_gradings(gs, "ar")] == [("الألباني", "صحيح"), ("زبير علي زئي", "حسن")]
    assert [g["language"] for g in display_gradings(gs, "ur")] == ["en", "ar"]  # no Urdu: English first
    assert display_gradings([], "en") == []


def test_grade_filter_reads_gradings_in_any_language():
    recs = {1: H(1, "Mishkat al-Masabih", 1, grades=[("Al-Albani", "Daif", "en"), ("Zubair Ali Zai", "حسن", "ar")])}
    assert service(recs, sem=[1]).retrieve("q", grade_filter=["hasan"]).hadith


def test_citation_lookup_rules():
    # Muslim "8": no plain label, so every lettered label under it, in order
    rows = [(20285, "sunnah", "8 a"), (20286, "sunnah", "8 b")]
    assert pick_citation(rows, "muslim", ["8"]) == [(20285, "sunnah"), (20286, "sunnah")]
    # the old fawazahmed0 number never beats a sunnah.com label
    rows = [(1, "fawazahmed0", "394"), (2, "sunnah", "394 a")]
    assert pick_citation(rows, "muslim", ["394"]) == [(2, "sunnah")]
    # ...but is used when sunnah.com has no such number
    assert pick_citation([(1, "fawazahmed0", "5000")], "muslim", ["5000"]) == [(1, "fawazahmed0")]
    # a typed letter only finds that letter
    assert pick_citation([(2, "sunnah", "8 b")], "muslim", ["8 a", "8a"]) == []
    # Bukhari 1162: sunnah.com's 1162, then Fath al-Bari's 1162 (= sunnah.com 1166)
    rows = [(10, "sunnah", "1162"), (14, "fath_al_bari", "1162")]
    assert pick_citation(rows, "bukhari", ["1162"]) == [(10, "sunnah"), (14, "fath_al_bari")]
    # Musnad Ahmad: the Risala number first
    rows = [(5, "sunnah", "4863"), (6, "risala", "4863")]
    assert pick_citation(rows, "ahmad", ["4863"]) == [(6, "risala")]


def test_other_english_translations_add_ayahs_without_pushing_the_main_ones_out():
    ayahs = {i: AyahRecord(i, 2, "البقرة", "Al-Baqara", i, "نص", {"en": ("Saheeh International", "text")}) for i in range(1, 6)}
    svc = RetrievalService(FakeEmbedder(), FakeEmbeddings(ayah=[1, 2]), FakeAyahs(ayahs, keyword=[2, 3], other_english=[4, 2]),
                           FakeHadith({}))
    out = svc.retrieve("usury", "en").quran
    assert out[0].ayah_id == 2 and {a.ayah_id for a in out} == {1, 2, 3, 4}
    assert next(a for a in out if a.ayah_id == 4).matched_by == ["keyword"]


def test_urdu_texts_are_searched_only_for_a_question_in_urdu_script():
    recs = {i: H(i, "Sahih al-Bukhari", i) for i in (1, 2, 3)}
    s = RetrievalService(FakeEmbedder(), FakeEmbeddings(hadith=[1, 2], hadith_ur=[3, 2]), FakeAyahs({}), FakeHadith(recs, keyword=[1]))
    found = lambda q: [g.versions[0].hadith_id for g in s.retrieve(q).hadith]
    assert found("روزے میں جھوٹ بولنا") == [3, 2]         # and no keyword list
    assert found("lying while fasting") == [1, 2]
    assert found("قول الزور والصائم") == [1, 2]           # Arabic
