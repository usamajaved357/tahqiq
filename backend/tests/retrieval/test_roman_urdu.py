"""Roman Urdu query rewriting — pure functions plus its use in RetrievalService."""
import pytest

from app.services.roman_urdu import rewrite
from app.services.retrieval_service import RetrievalService
from tests.retrieval.test_retrieval_service import FakeAyahs, FakeEmbeddings, FakeHadith, H


@pytest.mark.parametrize("query", [
    "hadith about anger",                    # English
    "what is the ruling on namaz",           # English with one Urdu loanword
    "namaz kılmanın önemi",                  # Turkish (namaz is Turkish too)
    "keutamaan sedekah",                     # Indonesian
    "Bukhari 1",                             # a citation
    "الغيبة",                                 # Arabic script
    "نماز کی اہمیت",                          # Urdu script — searched as typed
    "kya hai yeh",                           # Urdu, but nothing the glossary knows
])
def test_not_rewritten(query):
    assert rewrite(query) is None


def test_the_users_question_becomes_the_hand_position_reports():
    rw = rewrite("haath choor kar namaz parhny ka tariqa hadess sy sabit hia? jisy asaam ul yadain kahty hian?")
    assert rw is not None
    assert rw.english == "placing the right hand on the left in prayer"
    assert rw.arabic.startswith("يده اليمنى على ظهر كفه اليسرى")
    assert "hath chor" in rw.recognised


@pytest.mark.parametrize("query, english", [
    ("namaaz ka waqt kya hai", "prayer times"),                  # doubled vowels
    ("rozay kis cheez se toot jata hai", "fasting what breaks or invalidates it"),
    ("gheebat ke bare mein hadees", "backbiting"),               # "hadees" is not a search term
    ("ghibat ke bare me kya hukm hai", "backbiting"),
    ("jannath kaise milegi aur kya amal hai", "Paradise"),       # one letter off
])
def test_spelling_variants(query, english):
    assert rewrite(query).english == english


@pytest.mark.parametrize("query, english, arabic", [
    ("namaz mein rafa yadain karna sunnat hai?", "raising the hands in prayer", "رفع اليدين في الصلاة"),
    ("maa baap ke sath husn e sulook", "parents kindness", "الوالدين الإحسان"),
    ("azab e qabar sach hai?", "punishment of the grave", "عذاب القبر"),
    ("imam ke peeche fatiha parhna", "reciting behind the imam al-Fatiha", "القراءة خلف الإمام فاتحة الكتاب"),
])
def test_phrases(query, english, arabic):
    rw = rewrite(query)
    assert rw.english.startswith(english)
    assert rw.arabic.startswith(arabic)


class RecordingEmbedder:
    def __init__(self):
        self.seen = []

    def embed_query(self, query):
        self.seen.append(query)
        return [0.0] * 384


class RecordingHadith(FakeHadith):
    def __init__(self, recs, by_query):
        super().__init__(recs)
        self.by_query, self.asked = by_query, []

    def keyword_search(self, query, limit):
        self.asked.append(query)
        return self.by_query.get(query, [])[:limit]


def test_retrieval_searches_the_rewritten_phrases_and_reports_them():
    rw = rewrite("gheebat ke bare mein hadees")
    recs = {1: H(1, "Sahih Muslim", 2589, en="Do you know what backbiting is?"), 2: H(2, "Sunan Abu Dawud", 4874)}
    emb = RecordingEmbedder()
    hadith = RecordingHadith(recs, {"backbiting": [1], "الغيبة": [2, 1]})
    svc = RetrievalService(emb, FakeEmbeddings(), FakeAyahs({}), hadith)
    res = svc.retrieve("gheebat ke bare mein hadees", "ur")
    assert res.searched_as == ["backbiting", "الغيبة"] == rw.queries
    assert emb.seen == rw.queries and hadith.asked == rw.queries  # the raw text is not searched
    first = res.hadith[0].versions[0]
    assert first.hadith_id == 1  # found by both phrases → ranked first
    assert first.matched_by == ["keyword"]  # one label, however many phrasings found it


def test_other_queries_are_searched_as_typed():
    emb = RecordingEmbedder()
    hadith = RecordingHadith({}, {})
    res = RetrievalService(emb, FakeEmbeddings(), FakeAyahs({}), hadith).retrieve("backbiting", "en")
    assert res.searched_as == [] and emb.seen == ["backbiting"] and hadith.asked == ["backbiting"]


def test_hand_position_carries_every_wording_the_reports_use():
    rw = rewrite("haath bandh kar namaz parhna")
    assert "شماله بيمينه" in rw.wordings and "قبض بيمينه على شماله" in rw.wordings
    assert "عن السدل" in rw.wordings  # the sadl reports, whichever way the term is read
    assert "ركبته" in rw.later  # tashahhud reports: listed after, not removed


class PhraseHadith(RecordingHadith):
    def __init__(self, recs, by_query, by_phrase):
        super().__init__(recs, by_query)
        self.by_phrase = by_phrase

    def phrase_search(self, phrase, limit):
        return self.by_phrase.get(phrase, [])[:limit]


def _rec(i, num, ar):
    r = H(i, "Sunan Abu Dawud", num)
    r.text_ar = ar
    return r


def test_every_exact_wording_hit_is_returned_past_the_limit_and_nearby_topics_go_last():
    rw = rewrite("haath bandh kar namaz parhna")
    recs = {i: _rec(i, 700 + i, "نص") for i in range(1, 9)}
    recs[9] = _rec(9, 987, "ووضع يده اليمنى على ركبته")  # tashahhud: found by meaning only
    sem = [9, 1, 2]  # the semantic list ranks the tashahhud report first
    by_phrase = {"شماله بيمينه": [3, 4, 5], "عن السدل": [6, 7, 8]}
    svc = RetrievalService(RecordingEmbedder(), FakeEmbeddings(hadith=sem), FakeAyahs({}), PhraseHadith(recs, {}, by_phrase))

    def firsts(top_k):
        res = svc._hadith(rw.queries, [[0.0]], ["en"], "ur", None, top_k=top_k, wordings=rw.wordings, later=rw.later)
        return [g.versions[0].hadith_id for g in res]

    assert set(firsts(1)) >= {3, 4, 5, 6, 7, 8}  # a limit of 1, yet all six exact hits are returned
    every = firsts(20)
    assert set(every) == set(range(1, 10))  # nothing is removed
    assert every[-1] == 9  # the nearby topic is listed last, though it ranked first by meaning


def test_searched_as_lists_the_wordings_too():
    rw = rewrite("haath bandh kar namaz parhna")
    svc = RetrievalService(RecordingEmbedder(), FakeEmbeddings(), FakeAyahs({}), PhraseHadith({}, {}, {}))
    res = svc.retrieve("haath bandh kar namaz parhna", "ur")
    assert res.searched_as == rw.queries + rw.wordings
