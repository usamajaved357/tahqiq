"""Retrieval (Phase 3, docs/project-documentation.md Section 4).

Everything relevant, unfiltered by topic: semantic (vector) search and keyword
search over the Quran and all hadith collections, fused by rank; the only
narrowing is the user's own grade filter. Every hadith hit is expanded to its
cross-reference cluster (related_hadith_ids) so each book's version of the
same report comes back together, each with its own citation and every
attributed grading.

No LLM here — testable with fake repositories and a fake embedder.
"""
from dataclasses import dataclass, field
from typing import Protocol

from app.core.arabic import clean_display_artifacts, normalize_ar
from app.core.hadith_text import clean_translation
from app.core.urdu import has_urdu
from app.services.grades import grade_category, passes_category_filter
from app.services.reference_parser import ReferenceParser
from app.services.roman_urdu import rewrite as rewrite_roman_urdu

RRF_K = 60  # reciprocal-rank-fusion constant (standard value)
BASE_LANGUAGES = ("ar", "en")  # what a question is matched against, unless it is in Urdu script

# canonical display order for a report's versions (hadith_collections.slug);
# compilations (which quote the books above) always come after the books
COLLECTION_ORDER = [
    "bukhari", "muslim", "abudawud", "tirmidhi", "nasai", "ibnmajah", "malik", "ahmad", "nasai_kubra",
    "adab", "shamail", "riyadussalihin", "mishkat", "bulugh", "forty", "hisn", "virtues",
]


class Embedder(Protocol):
    def embed_query(self, query: str) -> list[float]: ...


@dataclass
class AyahResult:
    ayah_id: int
    surah: int
    ayah: int
    surah_name_ar: str
    surah_name_en: str
    text_ar: str
    translation: str | None
    translation_language: str | None
    translator: str | None
    score: float
    matched_by: list[str]


@dataclass
class HadithVersion:
    hadith_id: int
    collection: str
    collection_ar: str | None
    book_number: int | None
    book_name: str | None
    hadith_number: str
    text_ar: str
    translation: str | None
    translation_language: str | None
    gradings: list[dict]  # [{grader, grade, category, language}]
    verification_status: str
    direct_hit: bool
    score: float
    matched_by: list[str]
    collection_slug: str = ""
    kind: str = "primary"
    book_label: str | None = None


@dataclass
class HadithGroup:
    """One report: the versions found directly plus their cross-referenced
    versions in other books."""
    versions: list[HadithVersion]
    score: float


@dataclass
class RetrievalResult:
    query: str
    language: str
    grade_filter: list[str] | None
    quran: list[AyahResult] = field(default_factory=list)
    hadith: list[HadithGroup] = field(default_factory=list)
    # what was actually searched when the query was rewritten (Roman Urdu); empty = as typed
    searched_as: list[str] = field(default_factory=list)


def fuse(ranked_lists: dict[str, list[int]]) -> tuple[list[int], dict[int, float], dict[int, list[str]]]:
    """Reciprocal rank fusion. Returns ids best first, their scores, and which
    lists found each id."""
    score: dict[int, float] = {}
    via: dict[int, list[str]] = {}
    for name, ids in ranked_lists.items():
        seen = set()
        rank = 0
        for i in ids:
            if i in seen:
                continue
            seen.add(i)
            score[i] = score.get(i, 0.0) + 1.0 / (RRF_K + rank + 1)
            via.setdefault(i, []).append(name)
            rank += 1
    order = sorted(score, key=lambda i: -score[i])
    # "semantic#2" (the same kind of search for another phrasing) reports as "semantic"
    via = {i: list(dict.fromkeys(n.split("#")[0] for n in names)) for i, names in via.items()}
    return order, score, via


def _lists(kind: str, lists: list[list[int]]) -> dict[str, list[int]]:
    return {(kind if n == 0 else f"{kind}#{n + 1}"): ids for n, ids in enumerate(lists)}


def pick_translation(translations: dict, language: str) -> tuple[str | None, str | None]:
    for lang in (language, "en"):
        if lang in translations:
            return lang, translations[lang]
    return None, None


_SURAH_NAMES: dict[int, list[str]] = {}  # tiny, never changes — loaded once per process
MAX_REFERENCE_AYAHS = 20
MAX_EXACT_HITS = 100  # per wording, and in all past top_k: a cap, not a target


class RetrievalService:
    def __init__(self, embedder: Embedder, embedding_repo, ayah_repo, hadith_repo, min_similarity: float | None = None):
        """min_similarity: a semantic hit below it is not a result (keyword and
        reference hits always are). Model-specific — calibrated per model on
        the probe set; None = no cutoff."""
        self.embedder = embedder
        self.embedding_repo = embedding_repo
        self.ayah_repo = ayah_repo
        self.hadith_repo = hadith_repo
        self.min_similarity = min_similarity

    def _semantic(self, qv, source_type: str, limit: int, prefer: str | None = None) -> list[int]:
        found = (self.embedding_repo.search_preferring(qv, source_type, limit, prefer) if prefer
                 else self.embedding_repo.search(qv, source_type, limit, BASE_LANGUAGES))
        return [h.source_id for h in found
                if self.min_similarity is None or h.similarity >= self.min_similarity]

    def _parser(self) -> ReferenceParser:
        if not _SURAH_NAMES:
            _SURAH_NAMES.update(self.ayah_repo.surah_names())
        return ReferenceParser(_SURAH_NAMES)

    def retrieve(self, query: str, user_language: str = "en", grade_filter: list[str] | None = None,
                 top_k_quran: int = 15, top_k_hadith: int = 25) -> RetrievalResult:
        # Roman Urdu ("namaz mein haath bandhna") is searched as English + Arabic
        # phrases from a fixed glossary; anything else is searched as typed
        rw = rewrite_roman_urdu(query)
        texts = rw.queries if rw else [query]
        wordings = rw.wordings if rw else []
        later = rw.later if rw else []
        qvs = [self.embedder.embed_query(t) for t in texts]
        languages = sorted({user_language, "en"})
        ayah_refs, hadith_refs = self._parser().parse(query)
        result = RetrievalResult(query=query, language=user_language, grade_filter=grade_filter,
                                 searched_as=texts + wordings if rw else [])
        result.quran = self._quran(texts, qvs, languages, user_language, top_k_quran, ayah_refs)
        result.hadith = self._hadith(texts, qvs, languages, user_language, grade_filter, top_k_hadith, hadith_refs,
                                    wordings, later)
        return result

    # ---- Quran -------------------------------------------------------------
    def _quran(self, texts, qvs, languages, user_language, top_k, refs=()) -> list[AyahResult]:
        ref_ids = [i for r in refs for i in self.ayah_repo.find_ids(r.surah, r.ayah_from, r.ayah_to, MAX_REFERENCE_AYAHS)]
        semantic = [self._semantic(qv, "ayah", top_k * 3) for qv in qvs]
        keyword = [self.ayah_repo.keyword_search(t, top_k * 2) for t in texts]
        keyword += [self.ayah_repo.keyword_search_other_english(t, top_k * 2) for t in texts]
        order, score, via = fuse(_lists("semantic", semantic) | _lists("keyword", keyword))
        for i in ref_ids:
            score.setdefault(i, 0.0)
            via[i] = ["reference"] + [v for v in via.get(i, []) if v != "reference"]
        order = list(dict.fromkeys(ref_ids)) + [i for i in order if i not in set(ref_ids)][:top_k]
        recs = self.ayah_repo.get_many(order, languages)
        out = []
        for i in order:
            r = recs.get(i)
            if r is None:
                continue
            lang, tr = pick_translation(r.translations, user_language)
            out.append(AyahResult(
                ayah_id=r.id, surah=r.surah_number, ayah=r.ayah_number, surah_name_ar=r.surah_name_ar,
                surah_name_en=r.surah_name_en, text_ar=r.text_ar,
                translation=tr[1] if tr else None, translation_language=lang, translator=tr[0] if tr else None,
                score=round(score[i], 5), matched_by=via[i],
            ))
        return out

    # ---- Hadith ------------------------------------------------------------
    def _hadith(self, texts, qvs, languages, user_language, grade_filter, top_k, refs=(), wordings=(), later=()) -> list[HadithGroup]:
        # a hadith asked for by citation comes first and is shown whatever the
        # grade filter — the user named it
        ref_via: dict[int, str] = {}
        for r in refs:
            for i, scheme in self.hadith_repo.find_by_number(r.collection, r.number):
                ref_via.setdefault(i, _reference_label(scheme))
        ref_ids = list(ref_via)
        # over-fetch: the grade filter is applied after fusion
        # A question in Urdu script is matched to each hadith's Urdu translation, or to its
        # Arabic/English where there is none (Musnad Ahmad, al-Kubra). No keyword list for it:
        # the keyword index is Arabic, and Urdu words that happen to occur there mean little.
        # On 65 questions (docs/SEARCH.md) this found 54, against 36 with Arabic/English only.
        semantic = [self._semantic(qv, "hadith", top_k * 4, "ur" if has_urdu(t) else None) for t, qv in zip(texts, qvs)]
        keyword = [self.hadith_repo.keyword_search(t, top_k * 2) for t in texts if not has_urdu(t)]
        # exact wordings the reports use (from the Roman Urdu glossary): each is its own
        # ranked list, and every text that has one is returned, even past top_k
        exact = [self.hadith_repo.phrase_search(w, MAX_EXACT_HITS) for w in wordings]
        exact_ids = {i for lst in exact for i in lst}
        order, score, via = fuse(_lists("semantic", semantic) | _lists("keyword", keyword + exact))
        top = max(score.values(), default=1.0)
        for i in ref_ids:
            score[i] = top + 1.0
            via[i] = [ref_via[i]] + [v for v in via.get(i, []) if v != ref_via[i]]
        order = list(dict.fromkeys(ref_ids)) + [i for i in order if i not in set(ref_ids)]
        recs = self.hadith_repo.get_many(order, languages)

        hits = list(dict.fromkeys(i for i in ref_ids if i in recs))
        for i in order:
            if len(hits) >= top_k + len(ref_ids):
                break
            r = recs.get(i)
            if i not in hits and r and _passes(r, grade_filter):
                hits.append(i)
        extra_exact = [i for i in order if i in exact_ids and i not in hits]
        for i in extra_exact[:MAX_EXACT_HITS]:
            r = recs.get(i)
            if r and _passes(r, grade_filter):
                hits.append(i)
        # a nearby topic (e.g. the hands in tashahhud): its reports are listed after the rest, never removed
        nearby = {i for i in hits if later and i not in exact_ids and i not in ref_via
                  and any(w in normalize_ar(recs[i].text_ar or "") for w in later)}
        hit_set = set(hits)

        # related versions not already fetched
        related_ids = {j for i in hits for j in _links(recs[i])} - set(recs)
        recs.update(self.hadith_repo.get_many(sorted(related_ids), languages))

        # group direct hits that are cross-referenced to each other, or that are
        # the same text in the same book (one report under two numbers, e.g.
        # Bukhari 5323/5324 — ~330 such pairs carry no link); a related
        # (non-hit) version joins the first (best-ranked) group that names it.
        # Groups are NOT merged through a shared related version — that would
        # chain distinct reports together through one composite hadith.
        group_of: dict[int, int] = {}
        groups: list[list[int]] = []
        first_with_text: dict[tuple, int] = {}
        for i in hits:
            linked = [group_of[j] for j in _links(recs[i]) if j in hit_set and j in group_of]
            key = _same_text_key(recs[i])
            if key in first_with_text:
                linked.append(group_of[first_with_text[key]])
            elif key:
                first_with_text[key] = i
            if linked:
                g = min(linked)
                for other in sorted(set(linked) - {g}, reverse=True):  # merge linked hit groups
                    for m in groups[other]:
                        group_of[m] = g
                    groups[g].extend(groups[other])
                    groups[other] = []
            else:
                g = len(groups)
                groups.append([])
            groups[g].append(i)
            group_of[i] = g
        placed = set(hits)
        out = []
        for members in groups:
            if not members:
                continue
            extra = []
            for i in members:
                for j in _links(recs[i]):
                    r = recs.get(j)
                    if j in placed or r is None:
                        continue
                    if not _passes(r, grade_filter):
                        continue
                    placed.add(j)
                    extra.append(j)
            versions = [self._version(recs[i], user_language, True, score.get(i, 0.0), via.get(i, [])) for i in members]
            versions += [self._version(recs[j], user_language, False, 0.0, []) for j in extra]
            # a compilation entry sits inside the report it quotes, after the books
            versions.sort(key=lambda v: (v.kind == "compilation", not v.direct_hit, _coll_rank(v.collection_slug), -v.score))
            out.append(HadithGroup(versions=versions, score=round(max(score[i] for i in members), 5)))
        out.sort(key=lambda g: (all(v.hadith_id in nearby for v in g.versions if v.direct_hit), -g.score))
        return out

    @staticmethod
    def _version(r, user_language, direct, score, via) -> HadithVersion:
        lang, tr = pick_translation(r.translations, user_language)
        return HadithVersion(
            hadith_id=r.id, collection=r.collection, collection_ar=r.collection_ar, book_number=r.book_number,
            book_name=r.book_name_en or r.book_name_ar, hadith_number=r.hadith_number,
            text_ar=clean_display_artifacts(r.text_ar),
            translation=clean_translation(lang, tr) if tr else None, translation_language=lang,
            gradings=display_gradings(r.gradings, user_language),
            verification_status=r.verification_status, direct_hit=direct, score=round(score, 5), matched_by=via,
            collection_slug=r.collection_slug, kind=r.kind, book_label=r.book_label,
        )


MIN_SAME_TEXT_WORDS = 10  # shorter texts (stubs, formulae) repeat without being one report


def _same_text_key(r) -> tuple | None:
    norm = normalize_ar(r.text_ar)
    return (r.collection, norm) if len(norm.split()) >= MIN_SAME_TEXT_WORDS else None


def _coll_rank(slug: str) -> int:
    return COLLECTION_ORDER.index(slug) if slug in COLLECTION_ORDER else len(COLLECTION_ORDER)


def _links(r) -> list[int]:
    """Versions of the same report: cross-references, plus a compilation
    entry's source hadith / the compilation entries quoting a hadith."""
    return list(dict.fromkeys([*r.related_ids, *r.sources, *r.cited_in]))


def _category(g) -> str | None:
    return g.category if g.category is not None else grade_category(g.grade)


def _passes(r, grade_filter) -> bool:
    """Any grading in any language counts (two scholars may disagree)."""
    return passes_category_filter([_category(g) for g in r.gradings], grade_filter)


def _reference_label(scheme: str) -> str:
    return "reference" if scheme in ("sunnah", "sunnah_original", "risala", "thulathiyyat") else f"reference ({scheme})"


def display_gradings(gradings, user_language: str) -> list[dict]:
    """The gradings as written in the reader's language (else English, else
    what there is), plus any grader who appears only in the other language
    (Mishkat: al-Albani in English, Zubair ʿAli Zaʾi in Arabic) — nothing is
    dropped, nothing is machine-translated. Grader names in Arabic for an
    Arabic reader when the graders table has one."""
    if not gradings:
        return []
    langs = {g.language for g in gradings}
    first = user_language if user_language in langs else ("en" if "en" in langs else sorted(langs)[0])
    chosen = [g for g in gradings if g.language == first]
    seen = {g.grader_id or g.grader for g in chosen}
    for g in gradings:
        key = g.grader_id or g.grader
        if g.language != first and key not in seen:
            chosen.append(g)
            seen.add(key)
    return [{"grader": g.grader_ar if user_language == "ar" and g.grader_ar else g.grader,
             "grade": g.grade, "category": _category(g), "language": g.language} for g in chosen]
