"""Deterministic dietary and allergen rules, and the pricing rules (pure functions, no database)."""
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.guardrails import check_dish
from app.guardrails.allergens import check_allergens, filter_by_allergens
from app.guardrails.dietary import DIETS, check_diet, diet_allows, filter_by_diet
from app.models.user import DIETS as MODEL_DIETS
from app.services import pricing_service
from app.services.allergen_service import ALLERGEN_VOCABULARY
from app.services.errors import CommerceError, ErrorCode, http_status_for

# (veg_type, jain_friendly) -> which diets may eat it
MATRIX = {
    ("veg", True): {"veg", "jain", "eggetarian", "nonveg"},
    ("veg", False): {"veg", "eggetarian", "nonveg"},
    ("egg", False): {"eggetarian", "nonveg"},
    ("egg", True): {"eggetarian", "nonveg"},   # an egg dish is never Jain, whatever the flag says
    ("nonveg", False): {"nonveg"},
    ("nonveg", True): {"nonveg"},
}


def dish(veg_type="veg", jain=False, allergens=()):
    return SimpleNamespace(veg_type=veg_type, jain_friendly=jain, allergens=list(allergens))


def test_diet_constants_match_the_database_model():
    assert DIETS == MODEL_DIETS


@pytest.mark.parametrize("diet", DIETS)
@pytest.mark.parametrize("veg_type,jain", list(MATRIX))
def test_diet_matrix(diet, veg_type, jain):
    assert check_diet(diet, veg_type, jain).ok == (diet in MATRIX[(veg_type, jain)])


def test_rejections_explain_themselves():
    assert "meat or fish" in check_diet("veg", "nonveg", False).reason
    assert "egg" in check_diet("veg", "egg", False).reason
    assert "Jain" in check_diet("jain", "veg", False).reason
    assert check_diet("veg", "veg", False).reason is None


@pytest.mark.parametrize("diet,veg_type,jain", [
    (None, "veg", True), ("vegan", "veg", True), ("", "veg", True), ("VEG", "veg", True),
    ("veg", "fish", True), ("veg", None, True), ("jain", "veg", None), ("jain", "veg", 1), ("nonveg", "veg", "yes"),
])
def test_unknown_or_malformed_values_fail_safe(diet, veg_type, jain):
    assert check_diet(diet, veg_type, jain).ok is False


def test_filter_by_diet_keeps_only_suitable_dishes():
    dishes = [dish("veg", True), dish("egg"), dish("nonveg"), dish("veg", False)]
    assert filter_by_diet("jain", dishes) == [dishes[0]]
    assert filter_by_diet("eggetarian", dishes) == [dishes[0], dishes[1], dishes[3]]
    assert diet_allows("nonveg", "nonveg", False)


# ---------------- allergens ----------------
def test_no_user_allergens_means_every_dish_passes_even_with_unreadable_data():
    assert check_allergens([], ["peanut"]).ok
    assert check_allergens([], None).ok


@pytest.mark.parametrize("user,declared,conflicts", [
    (["peanut"], ["peanut"], ["peanut"]),
    (["peanut", "dairy"], ["dairy", "gluten", "peanut"], ["dairy", "peanut"]),
    (["soy"], ["gluten", "tree_nut"], []),
    (["peanuts"], ["peanut"], ["peanut"]),            # aliases are normalised
    (["tree nuts", "Egg"], ["egg", "tree_nut"], ["egg", "tree_nut"]),
])
def test_intersection_decides(user, declared, conflicts):
    result = check_allergens(user, declared)
    assert result.ok is (not conflicts) and result.conflicts == conflicts
    assert result.reason is None if result.ok else all(c in result.reason for c in conflicts)


@pytest.mark.parametrize("declared", [None, "peanut", 5, ["peanut", None], ["kryptonite"], [["soy"]]])
def test_unreadable_dish_allergens_fail_safe_for_allergic_users(declared):
    result = check_allergens(["soy"], declared)
    assert result.ok is False and result.conflicts == []


@pytest.mark.parametrize("stored", [None, "peanut", ["nuts"], ["kryptonite"]])
def test_unreadable_user_allergens_fail_safe(stored):
    assert check_allergens(stored, []).ok is False


def test_filter_by_allergens():
    dishes = [dish(allergens=["soy"]), dish(allergens=[]), dish(allergens=["peanut"])]
    assert filter_by_allergens(["peanut"], dishes) == dishes[:2]


def test_vocabulary_is_the_seven_dataset_allergens():
    assert set(ALLERGEN_VOCABULARY) == {"peanut", "tree_nut", "dairy", "egg", "gluten", "soy", "shellfish"}


# ---------------- combined ----------------
def test_check_dish_reports_diet_before_allergens_with_structured_reason():
    result = check_dish("veg", ["peanut"], dish("nonveg", allergens=["peanut"]))
    assert (result.ok, result.code) == (False, ErrorCode.DIET_VIOLATION)
    result = check_dish("nonveg", ["peanut", "soy"], dish("nonveg", allergens=["soy", "peanut", "dairy"]))
    assert (result.ok, result.code, result.conflicting_allergens) == (False, ErrorCode.ALLERGEN_VIOLATION, ["peanut", "soy"])
    assert result.reason()["conflicting_allergens"] == ["peanut", "soy"]
    assert check_dish("veg", ["peanut"], dish("veg", allergens=["dairy"])).reason() is None


# ---------------- errors ----------------
def test_error_codes_map_to_http_statuses():
    assert http_status_for(ErrorCode.ORDER_NOT_FOUND) == 404
    assert http_status_for(ErrorCode.INVALID_QUANTITY) == 422
    assert http_status_for(ErrorCode.RESTAURANT_MISMATCH) == 409
    assert CommerceError("X", "msg", {"a": 1}).as_dict() == {"code": "X", "message": "msg", "details": {"a": 1}}


# ---------------- pricing ----------------
def test_line_and_cart_totals_use_exact_decimals():
    assert pricing_service.line_total(Decimal("0.10"), 3) == Decimal("0.30")   # floats would give 0.30000000000000004
    assert pricing_service.cart_total([Decimal("343.00") * 2, Decimal("286.50")]) == Decimal("972.50")
    assert pricing_service.cart_total([]) == Decimal("0.00")


@pytest.mark.parametrize("total,high", [("2000.00", False), ("2000.01", True), ("1999.99", False), ("3430.00", True)])
def test_high_value_is_strictly_above_2000(total, high):
    assert pricing_service.is_high_value(Decimal(total)) is high


def test_unsupported_totals_rejected():
    with pytest.raises(CommerceError) as exc:
        pricing_service.line_total(Decimal("706.00"), 10**9)
    assert exc.value.code == ErrorCode.CART_TOTAL_TOO_LARGE


def test_budget_info():
    over = pricing_service.budget_info(Decimal("300"), Decimal("343.00"))
    assert (over.over_budget, over.remaining) == (True, Decimal("-43.00"))
    within = pricing_service.budget_info(Decimal("500"), Decimal("343.00"))
    assert (within.over_budget, within.remaining) == (False, Decimal("157.00"))
    assert pricing_service.budget_info(Decimal("343"), Decimal("343.00")).over_budget is False
    none = pricing_service.budget_info(None, Decimal("10"))
    assert (none.default_budget, none.remaining, none.over_budget) == (None, None, None)
