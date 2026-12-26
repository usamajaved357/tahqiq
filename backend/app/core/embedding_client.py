"""Embedding client: BAAI/bge-m3 (1024 dims), stored as sign bits.

Model choice (2026-09-30, docs/SEARCH.md section 5): on 38 paraphrase probes
over the Quran + Bukhari, bge-m3 found 27/38 (Arabic 10/16, non-Arabic query
-> Arabic-only text 10/22) against multilingual-e5-small's 13/38 (1/16, 2/22).
The cross-lingual score matters here: Musnad Ahmad and Sunan al-Kubra have no
translation, so an English/Urdu/Turkish query reaches them only this way.

Storage: each vector is kept as its 1024 sign bits (bit(1024), 128 bytes)
and searched by Hamming distance — 25/38 on the same probes, where reducing
the dimensions instead (PCA to 384) fell to 21/38. 128 bytes per row vs 768
for e5-small's halfvec(384).

No query/passage prefixes (bge-m3 uses none). Arabic is normalized (no
tashkeel) on both sides so a typed query and vocalized text meet in one form;
Urdu keeps its own letters (app/core/urdu.py).
"""
from functools import lru_cache

from app.core.arabic import has_arabic, normalize_ar
from app.core.urdu import has_urdu, normalize_ur

MODEL_NAME = "BAAI/bge-m3"
# pinned: the weights the stored embeddings were made with (2026-12-17). A
# different revision could shift every vector, so changing it means re-embedding.
MODEL_REVISION = "5617a9f61b028005a4858fdac845db406aefb181"
EMBEDDING_DIM = 1024
MAX_SEQ_LENGTH = 512  # tokens; longer hadith texts are embedded by their opening (chain + start of the report)


def prepare_text(text: str, language: str | None = None) -> str:
    """`language` is known for stored texts; a typed query (None) is Urdu when
    it has a letter Arabic lacks."""
    if language == "ur" or (language is None and has_urdu(text)):
        return normalize_ur(text)
    return normalize_ar(text) if has_arabic(text) else " ".join((text or "").split())


def to_bits(vector) -> str:
    """Sign bits as a Postgres bit-string literal ('0110...')."""
    return "".join("1" if x > 0 else "0" for x in vector)


class Embedder:
    def __init__(self, model_name: str = MODEL_NAME, device: str | None = None):
        from sentence_transformers import SentenceTransformer  # heavy import, only when used

        # use_safetensors=False: the repo ships pytorch_model.bin only, and without
        # this transformers fetches a converted copy from a community pull-request
        # revision in the background (2.3 GB, not the pinned weights)
        self.model = SentenceTransformer(model_name, device=device, revision=MODEL_REVISION,
                                         model_kwargs={"use_safetensors": False})
        self.model.max_seq_length = MAX_SEQ_LENGTH

    def embed_query(self, query: str) -> list[float]:
        return self.model.encode(prepare_text(query), normalize_embeddings=True).tolist()

    def embed_passages(self, texts: list[str], batch_size: int = 32, languages: list[str] | None = None) -> list[list[float]]:
        """`languages`: each text's language (default: Arabic/Latin rules)."""
        langs = languages or [""] * len(texts)
        vecs = self.model.encode(
            [prepare_text(t, lang) for t, lang in zip(texts, langs, strict=True)],
            batch_size=batch_size,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        return vecs.tolist()


@lru_cache(maxsize=1)
def get_embedder() -> Embedder:
    return Embedder()
