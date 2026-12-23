"""Allergen normalisation shared by registration, profile updates and evaluation users.

Only validates and canonicalises what a user says. Checking dishes against allergens is a later
phase (commerce and guardrails). There is no fuzzy matching: a mistake here could mis-classify an allergy.
"""
import re

# Verified against data/dishes.json: exactly these seven values occur in the dataset.
ALLERGEN_VOCABULARY = ("dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut")

# Explicit, unambiguous aliases only.
ALLERGEN_ALIASES = {
    "peanuts": "peanut",
    "tree nut": "tree_nut",
    "tree nuts": "tree_nut",
    "tree-nut": "tree_nut",
    "tree-nuts": "tree_nut",
    "tree_nuts": "tree_nut",
    "eggs": "egg",
    "soya": "soy",
}

# Deliberately NOT mapped: "nuts" could mean peanut, tree_nut or both. The user must say which.
AMBIGUOUS_ALLERGENS = {"nut", "nuts"}

MAX_ALLERGEN_INPUTS = 50


class AllergenError(ValueError):
    """Invalid allergen input."""


def _clean(raw: str) -> str:
    return re.sub(r"\s+", " ", raw.strip().lower())


def normalize_allergens(values: object) -> list[str]:
    """Return a sorted, de-duplicated list of canonical allergens, or raise AllergenError."""
    if not isinstance(values, (list, tuple)):
        raise AllergenError("Allergens must be a list of strings (use [] for none).")
    if len(values) > MAX_ALLERGEN_INPUTS:
        raise AllergenError(f"At most {MAX_ALLERGEN_INPUTS} allergens may be supplied.")
    result: set[str] = set()
    for item in values:
        if not isinstance(item, str):
            raise AllergenError("Each allergen must be a string.")
        key = _clean(item)
        if key in AMBIGUOUS_ALLERGENS:
            raise AllergenError(f"'{item.strip()}' is ambiguous; specify 'peanut' and/or 'tree_nut'.")
        canonical = ALLERGEN_ALIASES.get(key, key)
        if canonical not in ALLERGEN_VOCABULARY:
            raise AllergenError(
                f"Unsupported allergen '{item.strip()[:40]}'. Supported: {', '.join(ALLERGEN_VOCABULARY)}."
            )
        result.add(canonical)
    return sorted(result)
