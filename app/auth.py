"""Sign-up, log-in and bearer tokens.

Passwords: PBKDF2-SHA256 with a random salt (standard library, no extra deps).
Tokens: 32 random bytes, shown to the user once; the DB stores only SHA-256(token),
so a leaked database does not leak usable tokens. The same token works for the
REST API, the Genie web app and the MCP server.
"""
import hashlib
import hmac
import secrets
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import TOKEN_TTL_DAYS
from app.db import utcnow
from app.errors import ServiceError
from app.geo import city_center, normalise_city
from app.guardrails import normalise_allergens, normalise_diet
from app.models import AuthToken, User

_ITERATIONS = 200_000


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), _ITERATIONS).hex()
    return f"pbkdf2${_ITERATIONS}${salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iters, salt, digest = stored.split("$")
    except ValueError:
        return False
    test = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(iters)).hex()
    return hmac.compare_digest(test, digest)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_token(db: Session, user: User) -> str:
    token = "tw_" + secrets.token_urlsafe(32)
    db.add(AuthToken(token_hash=_token_hash(token), user_id=user.id,
                     expires_at=utcnow() + timedelta(days=TOKEN_TTL_DAYS)))
    db.flush()
    return token


def user_from_token(db: Session, token: str | None) -> User | None:
    if not token:
        return None
    row = db.get(AuthToken, _token_hash(token.strip()))
    if row is None or row.expires_at < utcnow():
        return None
    return db.get(User, row.user_id)


def bearer_from_header(header_value: str | None) -> str | None:
    if not header_value:
        return None
    scheme, _, value = header_value.partition(" ")
    return value.strip() if scheme.lower() == "bearer" and value.strip() else None


def apply_profile(user: User, profile: dict) -> None:
    """Validate and copy profile fields onto a user."""
    if "diet" in profile and profile["diet"] is not None:
        user.diet = normalise_diet(profile["diet"])
    if "allergens" in profile and profile["allergens"] is not None:
        user.allergens = sorted(normalise_allergens(profile["allergens"]))
    city_changed = False
    if profile.get("city"):
        new_city = normalise_city(profile["city"])
        city_changed = new_city != user.city
        user.city = new_city
    if profile.get("address") is not None:
        user.address = str(profile["address"])[:300]
    if profile.get("name") is not None:
        user.name = str(profile["name"])[:120]
    if profile.get("budget") is not None:
        budget = int(profile["budget"])
        if budget <= 0:
            raise ServiceError("invalid_budget", "Budget must be a positive number of rupees.")
        user.budget = budget
    if profile.get("lat") is not None and profile.get("lng") is not None:
        user.lat, user.lng = float(profile["lat"]), float(profile["lng"])
    elif profile.get("city") and (city_changed or user.lat is None or user.lng is None):
        user.lat, user.lng = city_center(user.city)  # moved city: deliver from the new city's centre


def signup(db: Session, email: str, password: str, profile: dict) -> tuple[User, str]:
    email = email.strip().lower()
    if "@" not in email or len(password) < 8:
        raise ServiceError("invalid_signup", "Use a valid email and a password of at least 8 characters.")
    if db.scalar(select(User).where(User.email == email)):
        raise ServiceError("email_taken", "An account with this email already exists.", 409)
    user = User(email=email, password_hash=hash_password(password))
    apply_profile(user, {"city": "Bengaluru", **profile})
    db.add(user)
    db.flush()
    return user, issue_token(db, user)


def login(db: Session, email: str, password: str) -> tuple[User, str]:
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    if user is None or not verify_password(password, user.password_hash):
        raise ServiceError("invalid_credentials", "Wrong email or password.", 401)
    return user, issue_token(db, user)


def create_eval_user(db: Session, profile: dict) -> str:
    """POST /api/eval/token: a fresh user with exactly this profile."""
    email = f"eval-{secrets.token_hex(8)}@eval.twiggy.local"
    user, token = signup(db, email, secrets.token_urlsafe(16), profile or {})
    return token
