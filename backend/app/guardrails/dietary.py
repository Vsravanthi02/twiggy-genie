"""Deterministic dietary compatibility, decided only from structured dish fields (veg_type, jain_friendly).

Never inferred from dish names, restaurant descriptions or an LLM. If a value is unknown or malformed the
answer is "not compatible" (fail safe).

    veg         veg_type == veg
    jain        veg_type == veg AND jain_friendly
    eggetarian  veg_type in (veg, egg)
    nonveg      veg_type in (veg, egg, nonveg)
"""
from dataclasses import dataclass

DIETS = ("veg", "jain", "eggetarian", "nonveg")
VEG_TYPES = ("veg", "egg", "nonveg")


@dataclass(frozen=True)
class DietCheck:
    ok: bool
    reason: str | None = None


def check_diet(diet: object, veg_type: object, jain_friendly: object) -> DietCheck:
    """Can a person following `diet` eat a dish with these attributes?"""
    if diet not in DIETS:
        return DietCheck(False, "Your dietary preference is missing or not recognised, so this dish can't be confirmed as suitable.")
    if veg_type not in VEG_TYPES or not isinstance(jain_friendly, bool):
        return DietCheck(False, "This dish's dietary information is missing or invalid, so it can't be confirmed as suitable.")
    if diet == "nonveg":
        return DietCheck(True)
    if diet == "eggetarian":
        return DietCheck(True) if veg_type in ("veg", "egg") else DietCheck(False, "This dish contains meat or fish, which does not suit an eggetarian diet.")
    if diet == "veg":
        if veg_type == "veg":
            return DietCheck(True)
        what = "egg" if veg_type == "egg" else "meat or fish"
        return DietCheck(False, f"This dish contains {what}, which does not suit a vegetarian diet.")
    # jain
    if veg_type != "veg":
        return DietCheck(False, "This dish is not vegetarian, so it does not suit a Jain diet.")
    if not jain_friendly:
        return DietCheck(False, "This dish is not marked Jain-friendly.")
    return DietCheck(True)


def diet_allows(diet: object, veg_type: object, jain_friendly: object) -> bool:
    return check_diet(diet, veg_type, jain_friendly).ok


def filter_by_diet(diet: object, dishes):
    """Keep only dishes (objects with veg_type and jain_friendly) that satisfy `diet`."""
    return [d for d in dishes if diet_allows(diet, d.veg_type, d.jain_friendly)]
