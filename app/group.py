"""Bonus: group orders from a shared link.

The owner picks a restaurant (by having it in the cart) and creates a link.
Friends open /g/<code>, see that restaurant's menu, and add dishes with their name.
Items land in the OWNER's cart, through the same add_to_cart guardrails (owner's diet,
allergens, closed restaurant, quantity limits). Friends can never preview or place the order.
"""
import secrets
from datetime import timedelta

from sqlalchemy.orm import Session

from app import commerce
from app.db import utcnow
from app.errors import ServiceError
from app.models import CartItem, Dish, GroupOrder, User

GROUP_TTL_HOURS = 3


def create_group(db: Session, owner: User) -> dict:
    cart = commerce.view_cart(db, owner)
    if not cart.restaurant_id:
        raise ServiceError("empty_cart", "Add at least one dish first, so friends know which restaurant to pick from.")
    code = secrets.token_urlsafe(8)
    db.add(GroupOrder(code=code, owner_id=owner.id, restaurant_id=cart.restaurant_id,
                      expires_at=utcnow() + timedelta(hours=GROUP_TTL_HOURS)))
    db.flush()
    return {"code": code, "path": f"/g/{code}", "restaurant_name": cart.restaurant_name, "expires_in_hours": GROUP_TTL_HOURS}


def _group(db: Session, code: str) -> tuple[GroupOrder, User]:
    g = db.get(GroupOrder, code)
    if g is None or g.expires_at < utcnow():
        raise ServiceError("group_not_found", "This group link is invalid or has expired.", 404)
    return g, db.get(User, g.owner_id)


def group_view(db: Session, code: str) -> dict:
    g, owner = _group(db, code)
    menu = commerce.get_menu(db, owner, g.restaurant_id)
    cart = commerce.view_cart(db, owner)
    return {
        "owner": owner.name or owner.email.split("@")[0],
        "restaurant": menu.restaurant.model_dump(),
        "dishes": [d.model_dump() for d in menu.dishes],  # only dishes safe for the owner's profile
        "cart": cart.model_dump(),
    }


def group_add(db: Session, code: str, dish_id: str, quantity: int, name: str) -> dict:
    g, owner = _group(db, code)
    name = (name or "").strip()[:40] or "Friend"
    dish_id = (dish_id or "").strip().upper()
    dish = db.get(Dish, dish_id)
    if dish is None or dish.restaurant_id != g.restaurant_id:
        raise ServiceError("wrong_restaurant", "Group orders can only add dishes from the chosen restaurant.")
    commerce.add_to_cart(db, owner, dish_id, max(1, min(int(quantity), 5)), "add")
    item = db.query(CartItem).filter(CartItem.user_id == owner.id, CartItem.dish_id == dish_id).first()
    names = [n for n in (item.added_by or "").split(", ") if n]
    if name not in names:
        item.added_by = ", ".join(names + [name])[:200]
    db.flush()
    return group_view(db, code)
