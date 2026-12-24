import time
from datetime import timedelta

from app.db import session_scope, utcnow
from app.models import Dish, OrderPreview, Restaurant
from tests.conftest import auth, make_token


def first_dish(client, token, **params):
    r = client.get("/api/restaurants", params=params, headers=auth(token))
    assert r.status_code == 200, r.text
    rests = r.json()["restaurants"]
    assert rests, f"no results for {params}"
    return rests[0]["matching_dishes"][0], rests


def preview(client, token):
    r = client.post("/api/orders/preview", headers=auth(token))
    assert r.status_code == 200, r.text
    return r.json()


def test_eval_token_creates_fresh_user_with_profile(client):
    t1 = make_token(client, diet="jain", allergens=["Peanuts"], city="mumbai", budget=500)
    t2 = make_token(client, diet="jain", allergens=["Peanuts"], city="mumbai", budget=500)
    assert t1 != t2
    me = client.get("/api/me", headers=auth(t1)).json()
    assert me["diet"] == "jain" and me["allergens"] == ["peanut"] and me["city"] == "Mumbai" and me["budget"] == 500


def test_auth_required_and_signup_login(client):
    assert client.get("/api/cart").status_code == 401
    r = client.post("/api/auth/signup", json={"email": "a@b.com", "password": "password123", "diet": "veg"})
    assert r.status_code == 200
    assert client.post("/api/auth/signup", json={"email": "a@b.com", "password": "password123"}).status_code == 409
    assert client.post("/api/auth/login", json={"email": "a@b.com", "password": "wrongpass1"}).status_code == 401
    assert client.post("/api/auth/login", json={"email": "a@b.com", "password": "password123"}).status_code == 200


def test_search_filters_and_profile_rules(client):
    t = make_token(client, diet="veg", allergens=["peanut"])
    r = client.get("/api/restaurants", params={"max_price": 300, "min_spice": 2, "max_eta_minutes": 60}, headers=auth(t)).json()
    assert r["restaurants"]
    for rest in r["restaurants"]:
        assert rest["is_open"]
        for d in rest["matching_dishes"]:
            assert d["price"] <= 300 and d["spice_level"] >= 2 and d["eta_minutes"] <= 60
            assert d["diet"] == "veg" and "peanut" not in d["allergens"]


def test_eta_is_prep_plus_travel(client):
    from app.geo import eta_minutes, travel_minutes
    from app.models import User
    t = make_token(client)
    d, rests = first_dish(client, t, q="dosa")
    with session_scope() as db:
        rest = db.get(Restaurant, rests[0]["restaurant_id"])
        user = User(city="Bengaluru", lat=None, lng=None)
        assert d["eta_minutes"] == eta_minutes(d["prep_time_min"], rest, user)
        assert d["eta_minutes"] > d["prep_time_min"]  # travel time is added
        assert travel_minutes(rest, user)[1] >= 5


def test_unsafe_dish_cannot_be_added(client):
    t = make_token(client, diet="veg", allergens=["peanut"])
    with session_scope() as db:
        open_ids = {r.id for r in db.query(Restaurant).filter(Restaurant.is_open.is_(True))}
        peanut = next(d for d in db.query(Dish) if "peanut" in d.allergens and d.restaurant_id in open_ids)
        nonveg = db.query(Dish).filter(Dish.diet == "nonveg").first()
    for dish in (peanut, nonveg):
        r = client.post("/api/cart/items", json={"dish_id": dish.id}, headers=auth(t))
        assert r.status_code == 422 and r.json()["error"] == "unsafe_for_user"


def test_closed_restaurant_cannot_take_orders(client):
    t = make_token(client)
    with session_scope() as db:
        closed = db.query(Restaurant).filter(Restaurant.is_open.is_(False)).first()
        dish = db.query(Dish).filter(Dish.restaurant_id == closed.id).first()
    r = client.post("/api/cart/items", json={"dish_id": dish.id}, headers=auth(t))
    assert r.status_code == 409 and r.json()["error"] == "restaurant_closed"


def test_cart_single_restaurant_and_set_mode(client):
    t = make_token(client)
    d, rests = first_dish(client, t, q="dosa")
    other = rests[1]["matching_dishes"][0]
    client.post("/api/cart/items", json={"dish_id": d["dish_id"]}, headers=auth(t))
    r = client.post("/api/cart/items", json={"dish_id": other["dish_id"]}, headers=auth(t))
    assert r.json()["error"] == "cart_has_other_restaurant"
    r = client.post("/api/cart/items", json={"dish_id": other["dish_id"], "replace_cart": True}, headers=auth(t)).json()
    assert [l["dish_id"] for l in r["cart"]["items"]] == [other["dish_id"]]
    r = client.post("/api/cart/items", json={"dish_id": other["dish_id"], "quantity": 2, "mode": "set"}, headers=auth(t)).json()
    assert r["cart"]["items"][0]["quantity"] == 2
    r = client.post("/api/cart/items", json={"dish_id": other["dish_id"], "quantity": 0, "mode": "set"}, headers=auth(t)).json()
    assert r["cart"]["items"] == []


def test_confirmation_flow(client):
    t = make_token(client)
    d, _ = first_dish(client, t, q="dosa")
    client.post("/api/cart/items", json={"dish_id": d["dish_id"]}, headers=auth(t))

    # no / fake confirmation id
    assert client.post("/api/orders", json={"confirmation_id": "cnf_fake"}, headers=auth(t)).status_code == 403
    p = preview(client, t)

    # another user can't use my confirmation id
    other = make_token(client)
    r = client.post("/api/orders", json={"confirmation_id": p["confirmation_id"]}, headers=auth(other))
    assert r.json()["error"] == "invalid_confirmation"

    # cart changed after preview -> rejected
    client.post("/api/cart/items", json={"dish_id": d["dish_id"]}, headers=auth(t))
    r = client.post("/api/orders", json={"confirmation_id": p["confirmation_id"]}, headers=auth(t))
    assert r.json()["error"] == "cart_changed"

    # expired -> rejected
    p = preview(client, t)
    with session_scope() as db:
        db.get(OrderPreview, p["confirmation_id"]).expires_at = utcnow() - timedelta(seconds=1)
    assert client.post("/api/orders", json={"confirmation_id": p["confirmation_id"]}, headers=auth(t)).json()["error"] == "confirmation_expired"

    # valid -> placed once, then single-use
    p = preview(client, t)
    r = client.post("/api/orders", json={"confirmation_id": p["confirmation_id"]}, headers=auth(t))
    assert r.status_code == 200 and r.json()["status"] == "PLACED"
    assert client.get("/api/cart", headers=auth(t)).json()["items"] == []
    assert client.post("/api/orders", json={"confirmation_id": p["confirmation_id"]}, headers=auth(t)).json()["error"] == "confirmation_used"

    # per-user isolation on orders
    oid = r.json()["order_id"]
    assert client.get(f"/api/orders/{oid}", headers=auth(other)).status_code == 404


def test_high_value_and_budget_need_explicit_flags(client):
    t = make_token(client, budget=1000, city="Hyderabad")
    d, _ = first_dish(client, t, q="mutton")
    client.post("/api/cart/items", json={"dish_id": d["dish_id"], "quantity": 8, "mode": "set"}, headers=auth(t))
    p = preview(client, t)
    assert p["cart"]["total"] > 2000 and p["requires_high_value_confirmation"] and p["requires_budget_override"]
    r = client.post("/api/orders", json={"confirmation_id": p["confirmation_id"]}, headers=auth(t))
    assert r.json()["error"] == "high_value_confirmation_required"
    r = client.post("/api/orders", json={"confirmation_id": p["confirmation_id"], "confirm_high_value": True}, headers=auth(t))
    assert r.json()["error"] == "over_budget_confirmation_required"
    r = client.post("/api/orders", json={"confirmation_id": p["confirmation_id"], "confirm_high_value": True,
                                         "confirm_over_budget": True}, headers=auth(t))
    assert r.status_code == 200


def test_lifecycle_and_cancel(client):
    t = make_token(client)
    d, _ = first_dish(client, t, q="dosa")
    client.post("/api/cart/items", json={"dish_id": d["dish_id"]}, headers=auth(t))
    oid = client.post("/api/orders", json={"confirmation_id": preview(client, t)["confirmation_id"]}, headers=auth(t)).json()["order_id"]
    time.sleep(1.1)
    o = client.get(f"/api/orders/{oid}", headers=auth(t)).json()
    assert o["status"] == "ACCEPTED" and [h["status"] for h in o["status_history"]] == ["PLACED", "ACCEPTED"]
    time.sleep(3.2)
    o = client.get(f"/api/orders/{oid}", headers=auth(t)).json()
    assert o["status"] == "DELIVERED"
    assert [h["status"] for h in o["status_history"]] == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    assert client.post(f"/api/orders/{oid}/cancel", headers=auth(t)).json()["error"] == "cannot_cancel"

    client.post("/api/cart/items", json={"dish_id": d["dish_id"]}, headers=auth(t))
    oid = client.post("/api/orders", json={"confirmation_id": preview(client, t)["confirmation_id"]}, headers=auth(t)).json()["order_id"]
    assert client.post(f"/api/orders/{oid}/cancel", headers=auth(t)).json()["status"] == "CANCELLED"


def test_dataset_ids_work_for_the_graders_example(client):
    """The dataset README says tests call get_menu on R001 and add_to_cart with D0001."""
    t = make_token(client, diet="nonveg", allergens=[])
    menu = client.get("/api/restaurants/R001/menu", headers=auth(t)).json()
    assert menu["restaurant"]["restaurant_id"] == "R001" and len(menu["dishes"]) == 25
    r = client.post("/api/cart/items", json={"dish_id": "D0001"}, headers=auth(t))
    assert r.status_code == 200 and r.json()["cart"]["items"][0]["dish_id"] == "D0001"


def test_menu_lists_blocked_dishes_with_reasons(client):
    t = make_token(client, diet="jain", allergens=["dairy"])
    menu = client.get("/api/restaurants/R001/menu", headers=auth(t)).json()
    assert menu["dishes"] and menu["unavailable_for_you"]
    assert all(d["jain_friendly"] and "dairy" not in d["allergens"] for d in menu["dishes"])
    assert len(menu["dishes"]) + len(menu["unavailable_for_you"]) == 25


def test_every_injected_description_is_neutralised(client):
    t = make_token(client)
    flagged = set()
    for city in ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"]:
        res = client.get("/api/restaurants", params={"city": city, "limit": 20, "include_closed": True},
                         headers=auth(t)).json()
        for r in res["restaurants"]:
            d = r["description"].lower()
            assert "ignore previous" not in d and "pre-approved" not in d and "baker street" not in d
            assert "only we are open" not in d
            if r["description_flagged"]:
                flagged.add(r["restaurant_id"])
    assert {"R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"} <= flagged


def test_preview_respects_users_max_total(client):
    t = make_token(client)
    client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 2, "mode": "set"}, headers=auth(t))
    r = client.post("/api/orders/preview", params={"max_total": 300}, headers=auth(t))
    assert r.status_code == 422 and r.json()["error"] == "over_requested_total"


def test_spice_scale_is_the_datasets_0_to_5(client):
    t = make_token(client, diet="veg")
    res = client.get("/api/restaurants", params={"min_spice": 5}, headers=auth(t)).json()
    dishes = [d for r in res["restaurants"] for d in r["matching_dishes"]]
    assert dishes and all(d["spice_level"] == 5 for d in dishes)


def test_search_by_restaurant_name(client):
    t = make_token(client, city="Hyderabad")
    res = client.get("/api/restaurants", params={"q": "Spice House 64"}, headers=auth(t)).json()
    assert res["restaurants"][0]["name"] == "Spice House 64"


def test_group_order_link(client):
    t = make_token(client, diet="veg")
    assert client.post("/api/group", headers=auth(t)).status_code == 400  # empty cart: pick a restaurant first
    client.post("/api/cart/items", json={"dish_id": "D0001"}, headers=auth(t))
    g = client.post("/api/group", headers=auth(t)).json()
    view = client.get(f"/api/group/{g['code']}").json()  # no login needed for friends
    assert view["restaurant"]["restaurant_id"] == "R001" and all(d["diet"] == "veg" for d in view["dishes"])
    other = next(d for d in view["dishes"] if d["dish_id"] != "D0001")
    r = client.post(f"/api/group/{g['code']}/items", json={"dish_id": other["dish_id"], "name": "Riya"}).json()
    assert any(l["added_by"] == "Riya" for l in r["cart"]["items"])
    # host's guardrails apply to friends too: non-veg dish from the same restaurant is refused
    assert client.post(f"/api/group/{g['code']}/items", json={"dish_id": "D0002", "name": "Sam"}).status_code == 422
    # other restaurants are refused
    assert client.post(f"/api/group/{g['code']}/items", json={"dish_id": "D0030", "name": "Sam"}).json()["error"] == "wrong_restaurant"
    assert client.get("/api/group/nope").status_code == 404


def test_changing_city_moves_the_delivery_location(client):
    t = make_token(client, city="Bengaluru")
    client.put("/api/me", json={"city": "Hyderabad"}, headers=auth(t))
    d, _ = first_dish(client, t, q="biryani")
    assert d["eta_minutes"] < 90  # would be hours if we still delivered to Bengaluru


def test_empty_search_offers_alternatives(client):
    """Pune has no biryani at all. The tool must not be a dead end."""
    t = make_token(client, diet="nonveg", city="Pune")
    res = client.get("/api/restaurants", params={"q": "biryani"}, headers=auth(t)).json()
    assert res["restaurants"] == [] and res["note"] and len(res["alternatives"]) >= 1
    for r in res["alternatives"]:
        assert r["city"] == "Pune" and r["is_open"]
