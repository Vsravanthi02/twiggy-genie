"""Allergen normalisation: canonical vocabulary, approved aliases, strict rejection of anything else."""
import pytest

from app.services.allergen_service import ALLERGEN_VOCABULARY, AllergenError, normalize_allergens
from app.services.seed import load_dataset


def test_vocabulary_matches_the_dataset_exactly():
    _, dishes = load_dataset()
    in_dataset = {a for d in dishes for a in d["allergens"]}
    assert in_dataset == set(ALLERGEN_VOCABULARY)


@pytest.mark.parametrize("value", ALLERGEN_VOCABULARY)
def test_canonical_values_pass_through(value):
    assert normalize_allergens([value]) == [value]


@pytest.mark.parametrize("alias,canonical", [
    ("peanuts", "peanut"), ("tree nuts", "tree_nut"), ("tree nut", "tree_nut"), ("tree-nuts", "tree_nut"),
    ("tree-nut", "tree_nut"), ("tree_nuts", "tree_nut"), ("eggs", "egg"), ("soya", "soy"),
])
def test_approved_aliases(alias, canonical):
    assert normalize_allergens([alias]) == [canonical]


@pytest.mark.parametrize("raw,expected", [
    (["PEANUTS"], ["peanut"]), (["  Dairy  "], ["dairy"]), (["Tree   Nuts"], ["tree_nut"]), (["\tSOYA\n"], ["soy"]),
])
def test_case_and_whitespace_are_normalised(raw, expected):
    assert normalize_allergens(raw) == expected


def test_duplicates_removed_and_output_is_sorted_and_deterministic():
    result = normalize_allergens(["soy", "peanuts", "Peanut", "dairy", "soya"])
    assert result == ["dairy", "peanut", "soy"]
    assert normalize_allergens(["dairy", "soy", "peanut"]) == result  # input order does not matter


def test_empty_list_is_valid():
    assert normalize_allergens([]) == []


@pytest.mark.parametrize("bad", [None, "peanut", 5, {"peanut"}, {"a": 1}, True])
def test_non_list_input_rejected(bad):
    with pytest.raises(AllergenError):
        normalize_allergens(bad)


@pytest.mark.parametrize("bad", [[None], [1], [["peanut"]], ["peanut", None], [True]])
def test_non_string_items_rejected(bad):
    with pytest.raises(AllergenError):
        normalize_allergens(bad)


@pytest.mark.parametrize("bad", ["kryptonite", "", "  ", "pea", "peanut butter", "glutten", "shellfishes", "fish"])
def test_unknown_values_rejected_not_discarded_or_fuzzy_matched(bad):
    with pytest.raises(AllergenError, match="Unsupported allergen"):
        normalize_allergens(["peanut", bad])  # a valid sibling must not hide the bad value


@pytest.mark.parametrize("ambiguous", ["nuts", "Nut", " NUTS "])
def test_ambiguous_terms_are_rejected_with_guidance(ambiguous):
    with pytest.raises(AllergenError, match="ambiguous"):
        normalize_allergens([ambiguous])


def test_too_many_inputs_rejected():
    with pytest.raises(AllergenError):
        normalize_allergens(["soy"] * 51)
