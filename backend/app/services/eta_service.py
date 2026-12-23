"""Distance and delivery-time estimation (no external maps API).

Distance is the Haversine (straight-line, great-circle) distance between the restaurant and the user, NOT road
distance. If the user has no stored coordinates, the centroid of that city's restaurants (mean latitude and
longitude, derived from the restaurants table) is used and the result is flagged as an estimate; no user
location is ever stored or invented.

    travel_minutes = ceil(distance_km / speed_kmh * 60)       (speed is configurable; default 20 km/h)
    eta_minutes    = preparation_minutes + travel_minutes
    distance_km    is reported rounded to 2 decimals (travel time uses the unrounded value)

Rounding up to whole minutes is deliberate: an ETA should not under-promise. Zero distance gives zero travel.
"""
import math
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_delivery_speed_kmh
from app.models import Restaurant
from app.schemas.restaurant import Eta
from app.services.errors import CommerceError, ErrorCode

EARTH_RADIUS_KM = 6371.0088


@dataclass(frozen=True)
class UserLocation:
    lat: float
    lng: float
    source: str  # "user_coordinates" | "city_centroid_estimate"

    @property
    def is_estimate(self) -> bool:
        return self.source != "user_coordinates"


def _check_point(lat: float, lng: float) -> None:
    for value, limit in ((lat, 90), (lng, 180)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or abs(value) > limit:
            raise ValueError("Coordinates must be finite numbers within range.")


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    _check_point(lat1, lng1)
    _check_point(lat2, lng2)
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi, d_lambda = phi2 - phi1, math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def travel_minutes(distance_km: float, speed_kmh: float | None = None) -> int:
    speed = get_delivery_speed_kmh() if speed_kmh is None else speed_kmh
    if not math.isfinite(distance_km) or distance_km < 0 or not math.isfinite(speed) or speed <= 0:
        raise ValueError("Distance must be non-negative and speed positive.")
    return math.ceil(round(distance_km / speed * 60, 6))  # round(.., 6) removes float noise at exact boundaries


def build_eta(distance_km: float, preparation_minutes: int, source: str, speed_kmh: float | None = None) -> Eta:
    if isinstance(preparation_minutes, bool) or not isinstance(preparation_minutes, int) or preparation_minutes < 0:
        raise ValueError("Preparation minutes must be a non-negative integer.")
    travel = travel_minutes(distance_km, speed_kmh)
    return Eta(
        distance_km=round(distance_km, 2),
        preparation_minutes=preparation_minutes,
        travel_minutes=travel,
        eta_minutes=preparation_minutes + travel,
        location_source=source,
        is_estimate=source != "user_coordinates",
    )


def city_centroid(db: Session, city: str) -> tuple[float, float]:
    """Mean restaurant coordinate for a city (case-insensitive), or CITY_NOT_SUPPORTED."""
    row = db.execute(
        select(func.avg(Restaurant.lat), func.avg(Restaurant.lng)).where(func.lower(Restaurant.city) == city.lower())
    ).one()
    if row[0] is None or row[1] is None:
        raise CommerceError(ErrorCode.CITY_NOT_SUPPORTED, "No restaurants are available for this city.", {"city": city})
    return float(row[0]), float(row[1])


def resolve_user_location(db: Session, user) -> UserLocation:
    if user.lat is not None and user.lng is not None:
        return UserLocation(user.lat, user.lng, "user_coordinates")
    if not user.city:
        raise CommerceError(ErrorCode.CITY_NOT_SUPPORTED, "Your profile has no city, so delivery time can't be estimated.")
    lat, lng = city_centroid(db, user.city)
    return UserLocation(lat, lng, "city_centroid_estimate")


def eta_for(location: UserLocation, restaurant, preparation_minutes: int) -> Eta:
    distance = haversine_km(location.lat, location.lng, restaurant.lat, restaurant.lng)
    return build_eta(distance, preparation_minutes, location.source)