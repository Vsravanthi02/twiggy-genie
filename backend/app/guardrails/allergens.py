"""Deterministic allergen compatibility: a dish is rejected if its declared allergens intersect the user's.

This checks the allergens the DATASET declares for a dish. It is not a real-world guarantee: it says nothing
about cross-contamination, undeclared ingredients or kitchen practices. Unreadable allergen data fails safe:
if the user has any allergen and the dish's list can't be read or contains a value outside the known
vocabulary, the dish is treated as NOT compatible.
"""
from dataclasses import dataclass, field

from app.services.allergen_service import ALLERGEN_VOCABULARY, AllergenError, normalize_allergens


@dataclass(frozen=True)
class AllergenCheck:
    ok: bool
    conflicts: list[str] = field(default_factory=list)
    reason: str | None = None


def check_allergens(user_allergens: object, dish_allergens: object) -> AllergenCheck:
    try:
        user = normalize_allergens(user_allergens)
    except AllergenError:
        return AllergenCheck(False, [], "Your stored allergy information could not be read, so this dish can't be confirmed as safe.")
    if not user:
        return AllergenCheck(True)
    if not isinstance(dish_allergens, (list, tuple)) or any(
        not isinstance(a, str) or a not in ALLERGEN_VOCABULARY for a in dish_allergens
    ):
        return AllergenCheck(False, [], "This dish's allergen information could not be verified, so it can't be confirmed as safe.")
    conflicts = sorted(set(user) & set(dish_allergens))
    if conflicts:
        return AllergenCheck(False, conflicts, f"Contains {', '.join(conflicts)}, which you are allergic to (per the restaurant's listed allergens).")
    return AllergenCheck(True)


def filter_by_allergens(user_allergens: object, dishes):
    return [d for d in dishes if check_allergens(user_allergens, d.allergens).ok]
