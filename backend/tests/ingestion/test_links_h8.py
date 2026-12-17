"""H8 link audit: the reviewed change list and the helpers the audit relies on."""
import json

from scripts.ingestion.apply_links_h8 import CHANGES, norm
from scripts.ingestion.audit_links_h8 import base, edition_of
from scripts.ingestion.extract_citations import _extract_note_citations


def load():
    return json.load(open(CHANGES, encoding="utf-8"))


def test_every_change_is_explained_and_names_two_hadith():
    d = load()
    for key in ("remove", "add"):
        for item in d[key]:
            assert item["evidence"].strip()
            assert item["a"]["starts"].strip() and item["b"]["starts"].strip()
            assert (item["a"]["collection"], item["a"]["number"]) != (item["b"]["collection"], item["b"]["number"])
    pairs = [frozenset(((i["a"]["collection"], i["a"]["number"]), (i["b"]["collection"], i["b"]["number"])))
             for k in ("remove", "add") for i in d[k]]
    assert len(pairs) == len(set(pairs)), "a pair is listed twice"


def test_fath_aliases_are_a_reordering_of_the_same_block():
    al = load()["number_aliases"]
    block = {str(n) for n in range(1162, 1172)}
    assert set(al["sunnah_to_alias"]) == block
    assert set(al["sunnah_to_alias"].values()) == block
    # Istikhara: Fath al-Bari 1162 is sunnah.com 1166
    assert al["sunnah_to_alias"]["1166"] == "1162"


def test_norm_ignores_diacritics_and_hamza_forms():
    assert norm("حَدَّثَنَا أَحْمَدُ بْنُ حَنْبَلٍ،") == norm("حدثنا احمد بن حنبل")
    assert norm("حدَّثنا إسماعيل")[:2] == ["حدثنا", "اسماعيل"]


def test_base_number_and_edition_name():
    assert base("1812 b") == "1812"
    assert base("3722, 3723") == "3722"
    assert base("") is None
    assert edition_of("/x/v3.pairs.refined.json") == "v3"
    assert edition_of("/x/sunan_abi_dawud_arnaut.recovered.pairs.refined.json") == "sunan_abi_dawud_arnaut"


def test_truncated_footnote_still_yields_its_numbers():
    # recovered_additions_v2.json stores spans cut at 300 characters, before
    # the closing "بهذا الإسناد" the extractor anchors on
    span = "وأخرجه الحميدي (٣٦٠)، والبخاري (١٢٥٤) و (١٢٥٨)، ومسلم (٩٣٩) (٣٩)، وابن ماجه (١٤٥٩)"
    assert _extract_note_citations("-", span) == []
    cits = _extract_note_citations("-", span + " بهذا الإسناد")
    got = {(c["collection"], c["numbers"][0]) for c in cits}
    assert ("Sahih al-Bukhari", "١٢٥٤") in got and ("Sahih al-Bukhari", "١٢٥٨") in got
    assert ("Sahih Muslim", "٩٣٩") in got and ("Sunan Ibn Majah", "١٤٥٩") in got
