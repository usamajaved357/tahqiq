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
from app.services.grades import grade_category, passes_grade_filter
from app.services.reference_parser import ReferenceParser

RRF_K = 60  # reciprocal-rank-fusion constant (standard value)

# canonical display order for a report's versions
COLLECTION_ORDER = [
    "Sahih al-Bukhari", "Sahih Muslim", "Sunan Abu Dawud", "Jami At-Tirmidhi", "Sunan an-Nasa'i",
    "Sunan Ibn Majah", "Musnad Ahmad", "Sunan al-Kubra",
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
    gradings: list[dict]  # [{grader, grade, category}]
    verification_status: str
    direct_hit: bool
    score: float
    matched_by: list[str]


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
    return order, score, via


def pick_translation(translations: dict, language: str) -> tuple[str | None, str | None]:
    for lang in (language, "en"):
        if lang in translations:
            return lang, translations[lang]
    return None, None


_SURAH_NAMES: dict[int, list[str]] = {}  # tiny, never changes — loaded once per process
MAX_REFERENCE_AYAHS = 20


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

    def _semantic(self, qv, source_type: str, limit: int) -> list[int]:
        return [h.source_id for h in self.embedding_repo.search(qv, source_type, limit)
                if self.min_similarity is None or h.similarity >= self.min_similarity]

    def _parser(self) -> ReferenceParser:
        if not _SURAH_NAMES:
            _SURAH_NAMES.update(self.ayah_repo.surah_names())
        return ReferenceParser(_SURAH_NAMES)

    def retrieve(self, query: str, user_language: str = "en", grade_filter: list[str] | None = None,
                 top_k_quran: int = 15, top_k_hadith: int = 25) -> RetrievalResult:
        qv = self.embedder.embed_query(query)
        languages = sorted({user_language, "en"})
        ayah_refs, hadith_refs = self._parser().parse(query)
        result = RetrievalResult(query=query, language=user_language, grade_filter=grade_filter)
        result.quran = self._quran(query, qv, languages, user_language, top_k_quran, ayah_refs)
        result.hadith = self._hadith(query, qv, languages, user_language, grade_filter, top_k_hadith, hadith_refs)
        return result

    # ---- Quran -------------------------------------------------------------
    def _quran(self, query, qv, languages, user_language, top_k, refs=()) -> list[AyahResult]:
        ref_ids = [i for r in refs for i in self.ayah_repo.find_ids(r.surah, r.ayah_from, r.ayah_to, MAX_REFERENCE_AYAHS)]
        semantic = self._semantic(qv, "ayah", top_k * 3)
        keyword = self.ayah_repo.keyword_search(query, top_k * 2)
        order, score, via = fuse({"semantic": semantic, "keyword": keyword})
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
    def _hadith(self, query, qv, languages, user_language, grade_filter, top_k, refs=()) -> list[HadithGroup]:
        # a hadith asked for by citation comes first and is shown whatever the
        # grade filter — the user named it
        ref_ids = [i for r in refs if (i := self.hadith_repo.find_by_number(r.collection, r.number))]
        # over-fetch: the grade filter is applied after fusion
        semantic = self._semantic(qv, "hadith", top_k * 4)
        keyword = self.hadith_repo.keyword_search(query, top_k * 2)
        order, score, via = fuse({"semantic": semantic, "keyword": keyword})
        top = max(score.values(), default=1.0)
        for i in ref_ids:
            score[i] = top + 1.0
            via[i] = ["reference"] + [v for v in via.get(i, []) if v != "reference"]
        order = list(dict.fromkeys(ref_ids)) + [i for i in order if i not in set(ref_ids)]
        recs = self.hadith_repo.get_many(order, languages)

        hits = list(dict.fromkeys(i for i in ref_ids if i in recs))
        for i in order:
            if len(hits) >= top_k + len(ref_ids):
                break
            r = recs.get(i)
            if i not in hits and r and passes_grade_filter([g for _, g in r.gradings], grade_filter):
                hits.append(i)
        hit_set = set(hits)

        # related versions not already fetched
        related_ids = {j for i in hits for j in recs[i].related_ids} - set(recs)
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
            linked = [group_of[j] for j in recs[i].related_ids if j in hit_set and j in group_of]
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
                for j in recs[i].related_ids:
                    r = recs.get(j)
                    if j in placed or r is None:
                        continue
                    if not passes_grade_filter([g for _, g in r.gradings], grade_filter):
                        continue
                    placed.add(j)
                    extra.append(j)
            versions = [self._version(recs[i], user_language, True, score.get(i, 0.0), via.get(i, [])) for i in members]
            versions += [self._version(recs[j], user_language, False, 0.0, []) for j in extra]
            versions.sort(key=lambda v: (not v.direct_hit, _coll_rank(v.collection), -v.score))
            out.append(HadithGroup(versions=versions, score=round(max(score[i] for i in members), 5)))
        out.sort(key=lambda g: -g.score)
        return out

    @staticmethod
    def _version(r, user_language, direct, score, via) -> HadithVersion:
        lang, tr = pick_translation(r.translations, user_language)
        return HadithVersion(
            hadith_id=r.id, collection=r.collection, collection_ar=r.collection_ar, book_number=r.book_number,
            book_name=r.book_name_en or r.book_name_ar, hadith_number=r.hadith_number,
            text_ar=clean_display_artifacts(r.text_ar),
            translation=clean_translation(lang, tr) if tr else None, translation_language=lang,
            gradings=[{"grader": g, "grade": grade, "category": grade_category(grade)} for g, grade in r.gradings],
            verification_status=r.verification_status, direct_hit=direct, score=round(score, 5), matched_by=via,
        )


MIN_SAME_TEXT_WORDS = 10  # shorter texts (stubs, formulae) repeat without being one report


def _same_text_key(r) -> tuple | None:
    norm = normalize_ar(r.text_ar)
    return (r.collection, norm) if len(norm.split()) >= MIN_SAME_TEXT_WORDS else None


def _coll_rank(name: str) -> int:
    return COLLECTION_ORDER.index(name) if name in COLLECTION_ORDER else len(COLLECTION_ORDER)
