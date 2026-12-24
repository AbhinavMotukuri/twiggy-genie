"""Cities, distances and delivery ETA.

ETA = prep time + distance-based travel (M2):
    travel = haversine_km / rider_speed * 60 + pickup buffer
"""
import math

from app.config import PICKUP_BUFFER_MIN, RIDER_SPEED_KMPH

CITY_CENTERS = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
    "Kolkata": (22.5726, 88.3639),
    "Ahmedabad": (23.0225, 72.5714),
    "Gurugram": (28.4595, 77.0266),
    "Noida": (28.5355, 77.3910),
}
_ALIASES = {"bangalore": "Bengaluru", "bengaluru": "Bengaluru", "bombay": "Mumbai", "new delhi": "Delhi",
            "madras": "Chennai", "gurgaon": "Gurugram", "calcutta": "Kolkata", "hyd": "Hyderabad"}


def normalise_city(city: str) -> str:
    s = (city or "").strip()
    return _ALIASES.get(s.lower(), s.title())


def city_center(city: str) -> tuple[float, float]:
    return CITY_CENTERS.get(normalise_city(city), (12.9716, 77.5946))


def haversine_km(lat1, lng1, lat2, lng2) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def user_location(user) -> tuple[float, float]:
    if user.lat is not None and user.lng is not None:
        return user.lat, user.lng
    return city_center(user.city)


def restaurant_location(rest) -> tuple[float, float]:
    if rest.lat is not None and rest.lng is not None:
        return rest.lat, rest.lng
    return city_center(rest.city)


def travel_minutes(rest, user) -> tuple[float, int]:
    ulat, ulng = user_location(user)
    rlat, rlng = restaurant_location(rest)
    km = haversine_km(ulat, ulng, rlat, rlng)
    return round(km, 1), round(km / RIDER_SPEED_KMPH * 60) + PICKUP_BUFFER_MIN


def eta_minutes(prep_minutes: int, rest, user) -> int:
    return int(prep_minutes) + travel_minutes(rest, user)[1]
