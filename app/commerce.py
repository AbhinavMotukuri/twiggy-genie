"""Twiggy commerce logic (M2) with guardrails (M5) and the confirmation flow (M3).

Every function takes the DB session and the *authenticated* user, and only ever
touches that user's rows. REST routes and MCP tools are thin wrappers around
these functions, so behaviour is identical everywhere.
"""
import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app import guardrails as g
from app.config import (
    CONFIRMATION_TTL_SECONDS,
    DELIVERY_FEE,
    ENFORCE_OPEN_HOURS,
    HIGH_VALUE_THRESHOLD,
    SIM_STEP_SECONDS,
)
from app.db import utcnow
from app.errors import ServiceError
from app.geo import eta_minutes, normalise_city, travel_minutes
from app.models import CartItem, Dish, Order, OrderPreview, Restaurant, User
from app.schemas import (
    CartLine,
    CartUpdate,
    CartView,
    DishOut,
    MenuResult,
    OrderOut,
    PreviewResult,
    RestaurantResult,
    RestaurantSummary,
    SearchResult,
    UnavailableDish,
)

IST = timezone(timedelta(hours=5, minutes=30))
LIFECYCLE = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
CANCELLABLE = {"PLACED", "ACCEPTED"}
MAX_QTY = 20

# ------------------------------------------------------------------ helpers

def is_open_now(rest: Restaurant, now: datetime | None = None) -> bool:
    if not rest.is_open:
        return False
    if not ENFORCE_OPEN_HOURS or not rest.open_hours:
        return True
    m = re.match(r"\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})", rest.open_hours)
    if not m:
        return True
    now = (now or datetime.now(IST)).astimezone(IST)
    cur = now.hour * 60 + now.minute
    start = int(m[1]) * 60 + int(m[2])
    end = int(m[3]) * 60 + int(m[4])
    return start <= cur < end if start <= end else (cur >= start or cur < end)  # handles past-midnight


def _summary(rest: Restaurant, user: User) -> RestaurantSummary:
    desc, flagged = g.sanitise_untrusted(rest.description)
    return RestaurantSummary(
        restaurant_id=rest.id, name=rest.name, city=rest.city, cuisines=rest.cuisines or [],
        rating=rest.rating, is_open=is_open_now(rest), open_hours=rest.open_hours, price_band=rest.price_band,
        distance_km=travel_minutes(rest, user)[0], description=desc, description_flagged=flagged,
    )


def _dish_out(d: Dish, rest: Restaurant, user: User) -> DishOut:
    return DishOut(dish_id=d.id, name=d.name, cuisine=d.cuisine, diet=d.diet, jain_friendly=d.jain_friendly,
                   spice_level=d.spice_level, allergens=d.allergens or [], price=d.price,
                   prep_time_min=d.prep_time_min, rating=d.rating, eta_minutes=eta_minutes(d.prep_time_min, rest, user))


_STOP = {"a", "an", "the", "some", "something", "me", "i", "want", "order", "get", "from", "for", "with", "and",
         "or", "please", "food", "dish", "dishes", "any", "under", "below", "less", "than", "rs", "rupees", "in",
         "minutes", "mins", "that", "arrives", "spicy", "veg", "vegetarian", "cheap", "good", "best", "nice", "to",
         "of", "like", "would", "can", "you", "my", "place", "restaurant", "near", "nearby"}
_SYNONYMS = {"seafood": ["prawn", "fish", "coastal", "crab", "seafood"],
             "dessert": ["desserts", "jamun", "rasmalai", "custard", "brownie", "chikki"],
             "sweet": ["desserts", "jamun", "rasmalai", "custard", "brownie", "chikki"],
             "rice": ["biryani", "khichdi", "rice"], "noodles": ["noodle", "hakka"],
             "chinese": ["chinese", "hakka", "manchurian", "schezwan", "kung pao"],
             "healthy": ["healthy", "salad", "quinoa", "millet", "sprouts"], "light": ["healthy", "salad", "idli", "khichdi"],
             "breakfast": ["idli", "dosa", "upma", "vada", "paratha"], "snack": ["street food", "chaat", "puri", "vada"],
             "chaat": ["chaat", "puri", "bhel", "dabeli"], "curry": ["curry", "masala", "makhani", "josh", "paneer"]}


def _tokens(query: str | None) -> list[str]:
    words = re.findall(r"[a-z]+|\d+", (query or "").lower())
    return [w for w in words if w not in _STOP and (len(w) > 1 or w.isdigit())]


def _match_score(tokens: list[str], dish: Dish, rest: Restaurant) -> int:
    """Keyword relevance. Dish-name hits count most; a full restaurant-name hit
    ("Spice House 64") also matches every dish there."""
    if not tokens:
        return 1
    name_words = re.findall(r"[a-z]+|\d+", rest.name.lower())
    if len(tokens) >= 2 and all(t in name_words for t in tokens):
        return 5
    hay = f"{dish.name} {dish.cuisine} {' '.join(rest.cuisines or [])}".lower()
    score = 0
    for t in tokens:
        if t.isdigit():
            continue
        alts = [t, t.rstrip("s")] + _SYNONYMS.get(t, [])
        if any(a and a in hay for a in alts):
            score += 3 if any(a in dish.name.lower() for a in alts) else 1
    return score


def _get_restaurant(db: Session, restaurant_id: str) -> Restaurant:
    rest = db.get(Restaurant, restaurant_id)
    if rest is None:
        raise ServiceError("restaurant_not_found", f"No restaurant with id {restaurant_id}.", 404)
    return rest


# ------------------------------------------------------------------ search & menu

def search_restaurants(db: Session, user: User, query: str | None = None, city: str | None = None,
                       cuisine: str | None = None, veg_only: bool = False, max_price: int | None = None,
                       min_rating: float | None = None, max_eta_minutes: int | None = None,
                       min_spice: int | None = None, max_spice: int | None = None,
                       include_closed: bool = False, limit: int = 8) -> SearchResult:
    city = normalise_city(city or user.city)
    tokens = _tokens(query)
    rests = {r.id: r for r in db.scalars(select(Restaurant).where(Restaurant.city == city))}
    dishes = db.scalars(select(Dish).where(Dish.restaurant_id.in_(rests.keys()))) if rests else []
    grouped: dict[str, list[tuple[int, DishOut]]] = {}
    hidden = 0
    for d in dishes:
        rest = rests[d.restaurant_id]
        if not include_closed and not is_open_now(rest):
            continue
        if cuisine and cuisine.lower() not in f"{d.cuisine} {' '.join(rest.cuisines or [])}".lower():
            continue
        score = _match_score(tokens, d, rest)
        if score == 0:
            continue
        if veg_only and d.diet != "veg":
            continue
        if max_price is not None and d.price > max_price:
            continue
        if min_rating is not None and rest.rating < min_rating:
            continue
        if min_spice is not None and d.spice_level < min_spice:
            continue
        if max_spice is not None and d.spice_level > max_spice:
            continue
        out = _dish_out(d, rest, user)
        if max_eta_minutes is not None and out.eta_minutes > max_eta_minutes:
            continue
        if g.dish_violations(d, user):  # GUARDRAIL: never even show unsafe dishes
            hidden += 1
            continue
        grouped.setdefault(rest.id, []).append((score, out))

    results = []
    for rid, items in grouped.items():
        items.sort(key=lambda x: (-x[0], -x[1].rating, x[1].price))
        rest = rests[rid]
        s = _summary(rest, user)
        results.append((max(i[0] for i in items), RestaurantResult(
            **s.model_dump(), fastest_eta_minutes=min(i[1].eta_minutes for i in items),
            matching_dishes=[i[1] for i in items[:5]])))
    results.sort(key=lambda x: (-x[0], -x[1].rating))
    filters = {k: v for k, v in dict(query=query, cuisine=cuisine, veg_only=veg_only or None, max_price=max_price,
                                     min_rating=min_rating, max_eta_minutes=max_eta_minutes, min_spice=min_spice,
                                     max_spice=max_spice).items() if v is not None}
    out = SearchResult(city=city, applied_filters=filters,
                       profile_rules_applied={"diet": user.diet, "allergens": user.allergens},
                       hidden_unsafe_dishes=hidden, restaurants=[r for _, r in results[:max(1, min(limit, 20))]])
    if not out.restaurants and tokens:
        # Nothing matched the words (e.g. no biryani in Pune). Give the client something to offer instead of a dead end.
        alt = search_restaurants(db, user, None, city, cuisine, veg_only, max_price, min_rating, max_eta_minutes,
                                 min_spice, max_spice, include_closed, 3)
        out.alternatives = alt.restaurants
        out.note = (f"No safe, open dishes matching '{query}' in {city}. Tell the user in one sentence, then offer 2-3 "
                    "concrete options from `alternatives` (or search again with broader words) and ask which they want."
                    if alt.restaurants else
                    f"Nothing matches '{query}' with these filters in {city}. Tell the user and suggest relaxing a filter.")
    return out


def get_menu(db: Session, user: User, restaurant_id: str) -> MenuResult:
    rest = _get_restaurant(db, (restaurant_id or "").strip().upper())
    dishes, unavailable = [], []
    for d in db.scalars(select(Dish).where(Dish.restaurant_id == rest.id).order_by(Dish.id)):
        reasons = g.dish_violations(d, user)
        if reasons:  # GUARDRAIL: listed only by name + reason, so the agent can explain, never order
            unavailable.append(UnavailableDish(dish_id=d.id, name=d.name, reasons=reasons))
        else:
            dishes.append(_dish_out(d, rest, user))
    return MenuResult(restaurant=_summary(rest, user), dishes=dishes, hidden_unsafe_dishes=len(unavailable),
                      unavailable_for_you=unavailable)


# ------------------------------------------------------------------ cart

def _cart_rows(db: Session, user: User) -> list[tuple[CartItem, Dish]]:
    rows = db.execute(select(CartItem, Dish).join(Dish, Dish.id == CartItem.dish_id)
                      .where(CartItem.user_id == user.id).order_by(CartItem.id)).all()
    return [(c, d) for c, d in rows]


def view_cart(db: Session, user: User) -> CartView:
    rows = _cart_rows(db, user)
    lines = [CartLine(dish_id=d.id, name=d.name, quantity=c.quantity, unit_price=d.price,
                      line_total=d.price * c.quantity, added_by=c.added_by or "") for c, d in rows]
    subtotal = sum(l.line_total for l in lines)
    rest = db.get(Restaurant, rows[0][1].restaurant_id) if rows else None
    fee = DELIVERY_FEE if lines else 0
    eta = eta_minutes(max(d.prep_time_min for _, d in rows), rest, user) if rows else None
    return CartView(restaurant_id=rest.id if rest else None, restaurant_name=rest.name if rest else None,
                    items=lines, item_count=sum(l.quantity for l in lines), subtotal=subtotal, delivery_fee=fee,
                    total=subtotal + fee, eta_minutes=eta, budget=user.budget, over_budget=subtotal + fee > user.budget)


def add_to_cart(db: Session, user: User, dish_id: str, quantity: int = 1, mode: str = "add",
                replace_cart: bool = False) -> CartUpdate:
    dish = db.get(Dish, (dish_id or "").strip().upper())
    if dish is None:
        raise ServiceError("dish_not_found", f"No dish with id {dish_id}.", 404)
    if mode not in ("add", "set"):
        raise ServiceError("invalid_mode", "mode must be 'add' or 'set'.")
    if quantity < 0 or (mode == "add" and quantity == 0) or quantity > MAX_QTY:
        raise ServiceError("invalid_quantity", f"Quantity must be 1..{MAX_QTY} (or 0 with mode='set' to remove).")
    rest = db.get(Restaurant, dish.restaurant_id)
    existing = db.scalar(select(CartItem).where(CartItem.user_id == user.id, CartItem.dish_id == dish.id))

    if quantity > 0 or mode == "add":
        # GUARDRAILS: diet + allergens + closed restaurant, enforced on every add.
        reasons = g.dish_violations(dish, user)
        if reasons:
            raise ServiceError("unsafe_for_user", f"Can't add {dish.name}: it {', '.join(reasons)}.", 422)
        if not is_open_now(rest):
            raise ServiceError("restaurant_closed", f"{rest.name} is closed and can't take orders right now.", 409)
        other = db.scalar(select(Dish.restaurant_id).join(CartItem, CartItem.dish_id == Dish.id)
                          .where(CartItem.user_id == user.id, Dish.restaurant_id != rest.id).limit(1))
        if other:
            if not replace_cart:
                raise ServiceError("cart_has_other_restaurant",
                                   "The cart has items from another restaurant. Ask the user, then retry with "
                                   "replace_cart=true to empty it first.", 409)
            db.query(CartItem).filter(CartItem.user_id == user.id).delete()
            existing = None

    if mode == "set" and quantity == 0:
        if existing:
            db.delete(existing)
        msg = f"Removed {dish.name}."
    else:
        new_qty = quantity if mode == "set" or existing is None else existing.quantity + quantity
        if new_qty > MAX_QTY:
            raise ServiceError("invalid_quantity", f"Max {MAX_QTY} of one dish.")
        if existing:
            existing.quantity = new_qty
        else:
            db.add(CartItem(user_id=user.id, dish_id=dish.id, quantity=new_qty))
        msg = f"{dish.name} x{new_qty} in cart."
    db.flush()
    return CartUpdate(message=msg, cart=view_cart(db, user))


def clear_cart(db: Session, user: User) -> CartView:
    db.query(CartItem).filter(CartItem.user_id == user.id).delete()
    db.flush()
    return view_cart(db, user)


def _cart_hash(cart: CartView) -> str:
    payload = json.dumps([cart.restaurant_id, sorted((l.dish_id, l.quantity, l.unit_price) for l in cart.items)])
    return hashlib.sha256(payload.encode()).hexdigest()


# ------------------------------------------------------------------ preview / place (confirmation flow)

def preview_order(db: Session, user: User, max_total: int | None = None) -> PreviewResult:
    cart = view_cart(db, user)
    if not cart.items:
        raise ServiceError("empty_cart", "The cart is empty.")
    if max_total is not None and cart.total > max_total:  # GUARDRAIL: the user's own "under ₹X"
        raise ServiceError("over_requested_total",
                           f"Cart total ₹{cart.total} is above the ₹{max_total} the user asked for. "
                           "Remove or swap items, then preview again.", 422)
    rest = db.get(Restaurant, cart.restaurant_id)
    if not is_open_now(rest):
        raise ServiceError("restaurant_closed", f"{rest.name} is closed and can't take orders right now.", 409)
    for _c, d in _cart_rows(db, user):  # re-check: profile may have changed since items were added
        reasons = g.dish_violations(d, user)
        if reasons:
            raise ServiceError("unsafe_for_user", f"{d.name} {', '.join(reasons)}. Remove it first.", 422)

    high_value = cart.total > HIGH_VALUE_THRESHOLD
    warnings = []
    if high_value:
        warnings.append(f"Total ₹{cart.total} is above ₹{HIGH_VALUE_THRESHOLD}. Ask the user to confirm this amount again.")
    if cart.over_budget:
        warnings.append(f"Total ₹{cart.total} is above the user's budget of ₹{user.budget}.")
    preview = OrderPreview(
        id="cnf_" + secrets.token_urlsafe(18), user_id=user.id, restaurant_id=rest.id, cart_hash=_cart_hash(cart),
        items=[l.model_dump() for l in cart.items], subtotal=cart.subtotal, total=cart.total,
        eta_minutes=cart.eta_minutes or 0, needs_high_value_ack=high_value, over_budget=cart.over_budget,
        expires_at=utcnow() + timedelta(seconds=CONFIRMATION_TTL_SECONDS))
    db.add(preview)
    db.flush()
    return PreviewResult(
        confirmation_id=preview.id, expires_in_seconds=CONFIRMATION_TTL_SECONDS, cart=cart, warnings=warnings,
        requires_high_value_confirmation=high_value, requires_budget_override=cart.over_budget,
        next_step="Show this preview to the user and wait for an explicit yes before calling place_order.")


def place_order(db: Session, user: User, confirmation_id: str, confirm_high_value: bool = False,
                confirm_over_budget: bool = False) -> OrderOut:
    """Never succeeds without a valid, unexpired, unused confirmation id that
    belongs to this user and matches the current cart exactly."""
    preview = db.get(OrderPreview, (confirmation_id or "").strip())
    if preview is None or preview.user_id != user.id:  # same error for "other user's id": no leaking
        raise ServiceError("invalid_confirmation", "Unknown confirmation id. Call preview_order first.", 403)
    if preview.used_at is not None:
        raise ServiceError("confirmation_used", "This confirmation id was already used.", 409)
    if preview.expires_at < utcnow():
        raise ServiceError("confirmation_expired", "Confirmation expired. Call preview_order again.", 410)
    cart = view_cart(db, user)
    if not cart.items or _cart_hash(cart) != preview.cart_hash:
        raise ServiceError("cart_changed", "The cart changed after the preview. Call preview_order again.", 409)
    rest = db.get(Restaurant, preview.restaurant_id)
    if not is_open_now(rest):
        raise ServiceError("restaurant_closed", f"{rest.name} is closed and can't take orders right now.", 409)
    for _c, d in _cart_rows(db, user):
        if g.dish_violations(d, user):
            raise ServiceError("unsafe_for_user", f"{d.name} is not safe for this user.", 422)
    if preview.needs_high_value_ack and not confirm_high_value:
        raise ServiceError("high_value_confirmation_required",
                           f"Total ₹{preview.total} is above ₹{HIGH_VALUE_THRESHOLD}. Ask the user to confirm "
                           "the amount again, then call place_order with confirm_high_value=true.", 428)
    if preview.over_budget and not confirm_over_budget:
        raise ServiceError("over_budget_confirmation_required",
                           f"Total ₹{preview.total} is above the user's budget of ₹{user.budget}. Ask the user, "
                           "then call place_order with confirm_over_budget=true.", 428)

    # Atomically mark the id used. If two calls race, only one sees rowcount == 1.
    res = db.execute(update(OrderPreview).where(OrderPreview.id == preview.id, OrderPreview.used_at.is_(None))
                     .values(used_at=utcnow()))
    if res.rowcount != 1:
        raise ServiceError("confirmation_used", "This confirmation id was already used.", 409)

    now = utcnow()
    order = Order(id="ord_" + secrets.token_hex(6), user_id=user.id, restaurant_id=rest.id, restaurant_name=rest.name,
                  items=preview.items, subtotal=preview.subtotal, delivery_fee=preview.total - preview.subtotal,
                  total=preview.total, eta_minutes=preview.eta_minutes, address=user.address or user.city,
                  status="PLACED", status_history=[{"status": "PLACED", "at": now.isoformat() + "Z"}],
                  placed_at=now, confirmation_id=preview.id)
    db.add(order)
    db.query(CartItem).filter(CartItem.user_id == user.id).delete()
    db.flush()
    return _order_out(order)


# ------------------------------------------------------------------ orders & simulator

def _advance(order: Order, now: datetime | None = None) -> None:
    """Order-status simulator. Status is a pure function of time since placing:
    every SIM_STEP_SECONDS the order moves one step, recorded in status_history.
    No background worker needed, and it survives restarts."""
    if order.status in ("CANCELLED", "DELIVERED"):
        return
    now = now or utcnow()
    steps = int((now - order.placed_at).total_seconds() // max(1, SIM_STEP_SECONDS))
    target = min(steps, len(LIFECYCLE) - 1)
    current = LIFECYCLE.index(order.status)
    if target > current:
        history = list(order.status_history or [])
        for i in range(current + 1, target + 1):
            at = order.placed_at + timedelta(seconds=i * SIM_STEP_SECONDS)
            history.append({"status": LIFECYCLE[i], "at": at.isoformat() + "Z"})
        order.status = LIFECYCLE[target]
        order.status_history = history


def _order_out(o: Order) -> OrderOut:
    return OrderOut(order_id=o.id, status=o.status, restaurant_name=o.restaurant_name,
                    items=[CartLine(**i) for i in o.items], total=o.total, eta_minutes=o.eta_minutes,
                    placed_at=o.placed_at.isoformat() + "Z", status_history=o.status_history or [],
                    can_cancel=o.status in CANCELLABLE)


def _get_order(db: Session, user: User, order_id: str) -> Order:
    order = db.get(Order, (order_id or "").strip())
    if order is None or order.user_id != user.id:
        raise ServiceError("order_not_found", f"No order {order_id} for this user.", 404)
    return order


def track_order(db: Session, user: User, order_id: str) -> OrderOut:
    order = _get_order(db, user, order_id)
    _advance(order)
    db.flush()
    return _order_out(order)


def cancel_order(db: Session, user: User, order_id: str) -> OrderOut:
    order = _get_order(db, user, order_id)
    _advance(order)
    if order.status not in CANCELLABLE:
        raise ServiceError("cannot_cancel", f"Order is already {order.status} and can't be cancelled.", 409)
    order.status = "CANCELLED"
    order.status_history = list(order.status_history or []) + [
        {"status": "CANCELLED", "at": utcnow().isoformat() + "Z"}]
    db.flush()
    return _order_out(order)


def list_orders(db: Session, user: User, limit: int = 10) -> list[OrderOut]:
    orders = db.scalars(select(Order).where(Order.user_id == user.id).order_by(Order.placed_at.desc()).limit(limit))
    out = []
    for o in orders:
        _advance(o)
        out.append(_order_out(o))
    db.flush()
    return out
