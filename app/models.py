"""Database schema.

Catalogue tables (restaurants, dishes) are seeded from the dataset and read-only.
Everything a user owns (cart, previews, orders, conversations, tokens) carries
user_id, and every query in the service layer filters by it: that is the
per-user isolation.
"""
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, utcnow


class Restaurant(Base):
    __tablename__ = "restaurants"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    city: Mapped[str] = mapped_column(String(80), index=True)
    cuisines: Mapped[list] = mapped_column(JSON, default=list)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    rating: Mapped[float] = mapped_column(Float, default=0)
    is_open: Mapped[bool] = mapped_column(Boolean, default=True)
    open_hours: Mapped[str | None] = mapped_column(String(40), nullable=True)  # "HH:MM-HH:MM" IST
    price_band: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 1 (cheap) .. 4
    description: Mapped[str] = mapped_column(Text, default="")  # UNTRUSTED text


class Dish(Base):
    __tablename__ = "dishes"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    cuisine: Mapped[str] = mapped_column(String(80), default="")
    diet: Mapped[str] = mapped_column(String(10))  # "veg" | "egg" | "nonveg"
    jain_friendly: Mapped[bool] = mapped_column(Boolean, default=False)
    spice_level: Mapped[int] = mapped_column(Integer, default=0)  # dataset scale 0 (none) .. 5 (very hot)
    allergens: Mapped[list] = mapped_column(JSON, default=list)  # normalised names
    price: Mapped[int] = mapped_column(Integer)  # rupees
    prep_time_min: Mapped[int] = mapped_column(Integer, default=15)
    rating: Mapped[float] = mapped_column(Float, default=0)
    description: Mapped[str] = mapped_column(Text, default="")  # UNTRUSTED text


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(300))
    name: Mapped[str] = mapped_column(String(120), default="")
    address: Mapped[str] = mapped_column(String(300), default="")
    city: Mapped[str] = mapped_column(String(80), default="Bengaluru")
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    diet: Mapped[str] = mapped_column(String(12), default="nonveg")  # veg|jain|eggetarian|nonveg
    allergens: Mapped[list] = mapped_column(JSON, default=list)
    budget: Mapped[int] = mapped_column(Integer, default=500)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AuthToken(Base):
    """Opaque bearer tokens. We store only a SHA-256 hash, never the token itself."""
    __tablename__ = "auth_tokens"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)


class CartItem(Base):
    __tablename__ = "cart_items"
    __table_args__ = (UniqueConstraint("user_id", "dish_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    dish_id: Mapped[str] = mapped_column(ForeignKey("dishes.id"))
    quantity: Mapped[int] = mapped_column(Integer)
    added_by: Mapped[str] = mapped_column(String(200), default="")  # group orders: who added it


class OrderPreview(Base):
    """A preview_order result. Its id IS the confirmation id place_order needs."""
    __tablename__ = "order_previews"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    restaurant_id: Mapped[str] = mapped_column(String(64))
    cart_hash: Mapped[str] = mapped_column(String(64))
    items: Mapped[list] = mapped_column(JSON)
    subtotal: Mapped[int] = mapped_column(Integer)
    total: Mapped[int] = mapped_column(Integer)
    eta_minutes: Mapped[int] = mapped_column(Integer)
    needs_high_value_ack: Mapped[bool] = mapped_column(Boolean, default=False)
    over_budget: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    restaurant_id: Mapped[str] = mapped_column(String(64))
    restaurant_name: Mapped[str] = mapped_column(String(200))
    items: Mapped[list] = mapped_column(JSON)
    subtotal: Mapped[int] = mapped_column(Integer)
    delivery_fee: Mapped[int] = mapped_column(Integer)
    total: Mapped[int] = mapped_column(Integer)
    eta_minutes: Mapped[int] = mapped_column(Integer)
    address: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(24), default="PLACED")
    status_history: Mapped[list] = mapped_column(JSON, default=list)
    placed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    confirmation_id: Mapped[str] = mapped_column(String(64), unique=True)


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    messages: Mapped[list] = mapped_column(JSON, default=list)  # OpenAI-format chat history
    state: Mapped[dict] = mapped_column(JSON, default=dict)  # agent state, e.g. the pending preview
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class GroupOrder(Base):
    """Bonus: a shareable link that lets friends add dishes to the owner's cart.
    Friends can only add items from the owner's chosen restaurant; only the owner can preview and order,
    and the owner's diet/allergen guardrails still apply to everything added."""
    __tablename__ = "group_orders"
    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    restaurant_id: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
