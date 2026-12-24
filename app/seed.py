"""Load the dataset (JSON or CSV) into the database.

The loader is deliberately tolerant of field names (restaurant_id / id / rid,
veg_type / is_veg / veg ...) so it works with the official dataset README
fields. Everything is normalised here once, so the rest of the code can rely on
one clean shape.

Run:  python -m app.seed            (idempotent: skips if already seeded)
      python -m app.seed --reset    (drop catalogue and reload)
"""
import csv
import json
import sys

from sqlalchemy import func, select

from app.config import DATA_DIR
from app.db import Base, engine, session_scope
from app.guardrails import normalise_allergens
from app.models import Dish, Restaurant


def _first(d: dict, *keys, default=None):
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return default


def _as_bool(v, default=False) -> bool:
    if isinstance(v, bool):
        return v
    if v is None or v == "":
        return default
    return str(v).strip().lower() in {"1", "true", "yes", "y", "t", "open"}


def _as_list(v) -> list:
    if v is None or v == "":
        return []
    if isinstance(v, list):
        return v
    s = str(v).strip()
    if s.startswith("["):
        try:
            return json.loads(s)
        except json.JSONDecodeError:
            pass
    return [x.strip() for x in s.replace("|", ",").replace(";", ",").split(",") if x.strip()]


def _diet(d: dict) -> str:
    raw = _first(d, "veg_type", "diet", "food_type", "type", "veg_nonveg", "category")
    if raw is None and "is_veg" in d:
        raw = "veg" if _as_bool(d["is_veg"]) else "nonveg"
    if raw is None and "veg" in d:
        raw = "veg" if _as_bool(d["veg"]) else "nonveg"
    s = str(raw or "nonveg").lower().replace("-", "").replace("_", "").replace(" ", "")
    if "egg" in s:
        return "egg"
    if s in {"veg", "vegetarian", "pureveg", "true", "1", "jain"}:
        return "veg"
    return "nonveg"


def _spice_raw(d: dict):
    v = _first(d, "spice_level", "spice", "spiciness", default=0)
    words = {"none": 0, "no": 0, "mild": 1, "low": 1, "medium": 2, "med": 2,
             "hot": 3, "spicy": 3, "high": 3, "very hot": 4, "extra hot": 4, "extra spicy": 4}
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().lower()
    try:
        return float(s)
    except ValueError:
        return float(words.get(s, 0))


def _load_records(kind: str) -> list[dict]:
    """kind = 'restaurants' or 'dishes'. Finds <kind>*.json, falls back to CSV."""
    names = {"restaurants": ["restaurant"], "dishes": ["dish", "menu", "item"]}[kind]
    files = sorted(p for p in DATA_DIR.rglob("*") if p.is_file())
    for ext in (".json", ".csv"):  # prefer JSON: real lists and booleans, no parsing guesswork
        for p in files:
            stem = p.stem.lower()
            if p.suffix.lower() == ext and any(n in stem for n in names) and "intent" not in stem:
                if ext == ".json":
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        data = _first(data, kind, "data", "items", "restaurants", "dishes", default=[])
                    return data
                with p.open(encoding="utf-8") as f:
                    return list(csv.DictReader(f))
    raise FileNotFoundError(f"No {kind} file found in {DATA_DIR}")


def seed(reset: bool = False) -> tuple[int, int]:
    Base.metadata.create_all(engine)
    with session_scope() as db:
        if reset:
            db.query(Dish).delete()
            db.query(Restaurant).delete()
        elif db.scalar(select(func.count()).select_from(Restaurant)):
            return db.scalar(select(func.count()).select_from(Restaurant)), db.scalar(select(func.count()).select_from(Dish))

        raw_r = _load_records("restaurants")
        raw_d = _load_records("dishes")
        rest_ids = set()
        for r in raw_r:
            rid = str(_first(r, "restaurant_id", "id", "rid"))
            rest_ids.add(rid)
            loc = r.get("location") if isinstance(r.get("location"), dict) else {}
            db.add(Restaurant(
                id=rid,
                name=str(_first(r, "name", "restaurant_name", default=rid)),
                city=str(_first(r, "city", default=loc.get("city", ""))).strip().title(),
                cuisines=[str(c) for c in _as_list(_first(r, "cuisines", "cuisine", default=[]))],
                lat=float(_first(r, "lat", "latitude", default=loc.get("lat", loc.get("latitude", 0))) or 0) or None,
                lng=float(_first(r, "lng", "lon", "longitude", default=loc.get("lng", loc.get("lon", 0))) or 0) or None,
                rating=float(_first(r, "rating", default=0) or 0),
                is_open=_as_bool(_first(r, "is_open", "open", "isOpen"), default=True),
                open_hours=_first(r, "open_hours", "opening_hours", "hours"),
                price_band=int(float(_first(r, "price_band", default=0))) or None,
                description=str(_first(r, "description", "about", "desc", default="")),
            ))

        db.flush()  # Postgres checks foreign keys: restaurants must exist before their dishes

        rest_cuisine = {str(_first(r, "restaurant_id", "id", "rid")): ", ".join(
            str(c) for c in _as_list(_first(r, "cuisines", "cuisine", default=[]))) for r in raw_r}
        spices = [_spice_raw(d) for d in raw_d]
        max_spice = max(spices) if spices else 5
        scale = 5 / max_spice if max_spice > 5 else 1  # keep the dataset's 0..5 scale
        for d, sp in zip(raw_d, spices, strict=True):
            rid = str(_first(d, "restaurant_id", "rid", "restaurant"))
            if rid not in rest_ids:
                continue
            db.add(Dish(
                id=str(_first(d, "dish_id", "id", "item_id")),
                restaurant_id=rid,
                name=str(_first(d, "name", "dish_name", "item_name", default="")),
                cuisine=str(_first(d, "cuisine", default=rest_cuisine.get(rid, ""))),
                diet=_diet(d),
                jain_friendly=_as_bool(_first(d, "jain_friendly", "is_jain", "jain")),
                spice_level=max(0, min(5, round(sp * scale))),
                allergens=sorted(normalise_allergens(_as_list(_first(d, "allergens", "allergen", default=[])))),
                price=int(float(_first(d, "price", "price_inr", "cost", default=0))),
                prep_time_min=int(float(_first(d, "prep_time_min", "prep_time", "prep_time_minutes", "prep_minutes", default=15))),
                rating=float(_first(d, "rating", default=0) or 0),
                description=str(_first(d, "description", "desc", default="")),
            ))
        db.flush()
        return len(raw_r), len(raw_d)


def load_intents() -> list[dict]:
    for p in sorted(DATA_DIR.rglob("*")):
        if p.is_file() and "intent" in p.stem.lower():
            if p.suffix == ".json":
                data = json.loads(p.read_text(encoding="utf-8"))
                return data if isinstance(data, list) else _first(data, "intents", "data", default=[])
            if p.suffix == ".jsonl":
                return [json.loads(line) for line in p.read_text().splitlines() if line.strip()]
            if p.suffix == ".csv":
                with p.open(encoding="utf-8") as f:
                    return list(csv.DictReader(f))
    return []


if __name__ == "__main__":
    r, d = seed(reset="--reset" in sys.argv)
    print(f"Seeded from {DATA_DIR}: {r} restaurants, {d} dishes")
