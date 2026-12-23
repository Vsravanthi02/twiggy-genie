"""Registration, login and token response schemas."""
from typing import Annotated, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from app.auth.password import validate_password_length
from app.schemas.user import Address, Allergens, Budget, CityText, Diet, Email, Latitude, Longitude, UserResponse
from app.services.profile_validation import normalize_login_email

Password = Annotated[str, BeforeValidator(validate_password_length)]  # never stripped or altered


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")  # blocks mass assignment (is_eval, id, password_hash, ...)

    email: Email
    password: Password
    delivery_address: Address
    city: CityText
    diet: Diet  # required: a diet is never guessed
    allergens: Allergens = Field(default_factory=list)  # omitted means "none declared"
    default_budget: Budget | None = None
    lat: Latitude | None = None
    lng: Longitude | None = None

    @model_validator(mode="after")
    def _coordinates_come_as_a_pair(self) -> Self:
        if (self.lat is None) != (self.lng is None):
            raise ValueError("Latitude and longitude must be provided together.")
        return self


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Annotated[str, BeforeValidator(normalize_login_email)]
    password: str = Field(min_length=1, max_length=1024)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse
