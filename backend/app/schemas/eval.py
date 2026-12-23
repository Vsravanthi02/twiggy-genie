"""Evaluation token endpoint contract (POST /api/eval/token)."""
from pydantic import BaseModel, ConfigDict, Field

from app.schemas.user import Allergens, Budget, CityText, Diet


class EvalTokenRequest(BaseModel):
    # Unknown extra fields are ignored (never stored) rather than rejected: a hidden evaluator that adds a
    # field must not fail. Nothing but these four fields can influence the created user.
    model_config = ConfigDict(extra="ignore")

    diet: Diet
    allergens: Allergens = Field(default_factory=list)
    city: CityText
    budget: Budget


class EvalTokenResponse(BaseModel):
    token: str  # the competition contract names this field "token", not "access_token"
