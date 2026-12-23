"""Safety rules applied to commerce operations.

Phase 3 provides the deterministic dish-level rules (diet and allergens). The full guardrail system (high-value
approval, confirmation checks, prompt-injection handling in the agent) arrives in later phases.
"""
from dataclasses import dataclass, field

from app.guardrails.allergens import check_allergens
from app.guardrails.dietary import check_diet
from app.services.errors import ErrorCode


@dataclass(frozen=True)
class DishCheck:
    """Result of checking one dish against a person's diet and allergens."""

    ok: bool
    code: str | None = None  # DIET_VIOLATION or ALLERGEN_VIOLATION
    message: str | None = None
    conflicting_allergens: list[str] = field(default_factory=list)

    def reason(self) -> dict | None:
        if self.ok:
            return None
        return {"code": self.code, "message": self.message, "conflicting_allergens": self.conflicting_allergens}


def check_dish(diet: object, allergens: object, dish) -> DishCheck:
    """Diet is checked first, then allergens. `dish` needs veg_type, jain_friendly and allergens."""
    diet_result = check_diet(diet, dish.veg_type, dish.jain_friendly)
    if not diet_result.ok:
        return DishCheck(False, ErrorCode.DIET_VIOLATION, diet_result.reason)
    allergen_result = check_allergens(allergens, dish.allergens)
    if not allergen_result.ok:
        return DishCheck(False, ErrorCode.ALLERGEN_VIOLATION, allergen_result.reason, allergen_result.conflicts)
    return DishCheck(True)
