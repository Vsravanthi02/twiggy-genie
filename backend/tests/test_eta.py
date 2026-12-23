"""Distance and ETA calculation."""
import math
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from app.schemas.restaurant import Eta
from app.services import eta_service
from app.services.errors import CommerceError, ErrorCode
from tests.shop_helpers import data


def test_one_degree_of_longitude_on_the_equator():
    assert eta_service.haversine_km(0, 0, 0, 1) == pytest.approx(111.195, abs=0.01)


def test_known_city_pair():
    # Bengaluru centre to Mumbai centre is roughly 845 km in a straight line.
    assert eta_service.haversine_km(12.9716, 77.5946, 19.0760, 72.8777) == pytest.approx(845, rel=0.02)


def test_zero_distance_and_symmetry_and_determinism():
    assert eta_service.haversine_km(12.97, 77.59, 12.97, 77.59) == 0
    a = eta_service.haversine_km(12.9, 77.5, 13.1, 77.7)
    assert a == eta_service.haversine_km(13.1, 77.7, 12.9, 77.5) == eta_service.haversine_km(12.9, 77.5, 13.1, 77.7)


@pytest.mark.parametrize("bad", [
    (float("nan"), 0, 0, 0), (0, float("inf"), 0, 0), (0, 0, 91, 0), (0, 0, 0, 181), (0, 0, -91, 0), (True, 0, 0, 0), ("1", 0, 0, 0), (None, 0, 0, 0),
])
def test_invalid_coordinates_rejected(bad):
    with pytest.raises(ValueError):
        eta_service.haversine_km(*bad)


@pytest.mark.parametrize("km,speed,minutes", [
    (0, 20, 0), (10, 20, 30), (10.001, 20, 31), (0.01, 20, 1), (5, 20, 15), (20, 40, 30), (1, 60, 1), (2.5, 15, 10),
])
def test_travel_minutes_round_up_to_whole_minutes(km, speed, minutes):
    assert eta_service.travel_minutes(km, speed) == minutes


@pytest.mark.parametrize("km,speed", [(-1, 20), (float("nan"), 20), (float("inf"), 20), (5, 0), (5, -3), (5, float("nan"))])
def test_travel_minutes_rejects_invalid_input(km, speed):
    with pytest.raises(ValueError):
        eta_service.travel_minutes(km, speed)


def test_eta_is_preparation_plus_travel_and_never_negative():
    eta = eta_service.build_eta(10, 18, "user_coordinates", speed_kmh=20)
    assert isinstance(eta, Eta)
    assert (eta.distance_km, eta.preparation_minutes, eta.travel_minutes, eta.eta_minutes) == (10, 18, 30, 48)
    assert eta.is_estimate is False and eta.location_source == "user_coordinates"
    assert eta_service.build_eta(0, 0, "user_coordinates").eta_minutes == 0
    with pytest.raises(ValueError):
        eta_service.build_eta(1, -1, "user_coordinates")
    with pytest.raises(ValueError):
        eta_service.build_eta(1, True, "user_coordinates")


def test_distance_is_reported_rounded_but_travel_uses_the_exact_value():
    eta = eta_service.build_eta(10.004, 10, "user_coordinates", speed_kmh=20)
    assert eta.distance_km == 10.0 and eta.travel_minutes == 31  # 30.012 minutes rounds up


def test_speed_is_configurable(monkeypatch):
    assert eta_service.travel_minutes(10) == 30
    monkeypatch.setenv("DELIVERY_SPEED_KMH", "40")
    assert eta_service.travel_minutes(10) == 15
    monkeypatch.setenv("DELIVERY_SPEED_KMH", "0")
    with pytest.raises(RuntimeError):
        eta_service.travel_minutes(10)


def test_user_coordinates_are_used_when_present(shop_engine):
    user = SimpleNamespace(lat=12.9, lng=77.6, city="Bengaluru")
    with Session(shop_engine) as db:
        location = eta_service.resolve_user_location(db, user)
    assert (location.lat, location.lng, location.source, location.is_estimate) == (12.9, 77.6, "user_coordinates", False)


def test_missing_coordinates_fall_back_to_the_city_centroid_and_say_so(shop_engine):
    restaurants, _ = data()
    in_city = [r for r in restaurants.values() if r["city"] == "Pune"]
    expected = (sum(r["lat"] for r in in_city) / len(in_city), sum(r["lng"] for r in in_city) / len(in_city))
    user = SimpleNamespace(lat=None, lng=None, city="pune")  # case-insensitive
    with Session(shop_engine) as db:
        first = eta_service.resolve_user_location(db, user)
        second = eta_service.resolve_user_location(db, user)
    assert (first.lat, first.lng) == pytest.approx(expected) and first == second
    assert first.source == "city_centroid_estimate" and first.is_estimate is True


def test_unsupported_or_missing_city_cannot_be_estimated(shop_engine):
    with Session(shop_engine) as db:
        for city in ("Atlantis", None, ""):
            with pytest.raises(CommerceError) as exc:
                eta_service.resolve_user_location(db, SimpleNamespace(lat=None, lng=None, city=city))
            assert exc.value.code == ErrorCode.CITY_NOT_SUPPORTED


def test_eta_for_a_restaurant_uses_its_coordinates(shop_engine):
    restaurants, _ = data()
    r = restaurants["R001"]
    user = SimpleNamespace(lat=r["lat"], lng=r["lng"], city=r["city"])
    with Session(shop_engine) as db:
        eta = eta_service.eta_for(eta_service.resolve_user_location(db, user), SimpleNamespace(lat=r["lat"], lng=r["lng"]), 12)
    assert (eta.distance_km, eta.travel_minutes, eta.eta_minutes) == (0.0, 0, 12)
    assert math.isfinite(eta.distance_km)
