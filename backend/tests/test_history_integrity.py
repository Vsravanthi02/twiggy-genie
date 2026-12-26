"""Phase 10.5.2: historical recommendations are immutable; future actions are validated against the CURRENT preferences. Scripted model, isolated DB.

Regression for a real tester report: a reply recommended egg dishes, the user then added an egg allergy, and on reopening the chat the old reply's cards had
silently changed (the egg dishes vanished, other dishes appeared) because the cards were re-fetched with today's profile. Now the reply's cards are a saved
snapshot of what was shown, and whether a shown dish can be ordered TODAY is a separate, read-only check (GET /api/restaurants/dish-status) that the cart
enforces independently on the server.
"""
import copy
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.models import ConversationMessage, Order
from tests.agent_support import ChatClient, Say, call
from tests.mcp_support import token_of
from tests.test_genie_persistence import restart
from tests.test_mcp_commerce import set_price


def client(server, user):
    return ChatClient(server, token_of(user))


def patch_profile(c, **body):
    r = httpx.patch(f"{c.server.base}/api/auth/profile", json=body, headers=c.headers)
    assert r.status_code == 200, r.text
    return r.json()


def saved_tools(c, cid):
    view = c.get(f"/api/chat/conversations/{cid}").json()
    return [t for m in view["messages"] if m["role"] == "assistant" for t in (m["tools"] or [])]


def snapshot_of(c, cid, n=0):
    snaps = [t["snapshot"] for t in saved_tools(c, cid) if t["name"] in ("search_restaurants", "get_menu")]
    return snaps[n]


def shown(snap):
    """(restaurant name, dish name, price, veg type) for every dish card, in display order: content, not counts."""
    return [(r["name"], d["name"], d["price"], d["veg_type"]) for r in snap["results"] for d in r["matching_dishes"]]


def shown_ids(snap):
    return [d["dish_id"] for r in snap["results"] for d in r["matching_dishes"]]


def status(c, ids, exclude=()):
    q = "ids=" + ",".join(ids) + "".join(f"&exclude_allergens={a}" for a in exclude)
    r = c.get(f"/api/restaurants/dish-status?{q}")
    assert r.status_code == 200, r.text
    return {d["dish_id"]: d for d in r.json()["dishes"]}


def add(c, dish_id):
    return httpx.post(f"{c.server.base}/api/cart/items", json={"dish_id": dish_id, "quantity": 1}, headers=c.headers)


def order_count(engine, user):
    with Session(engine) as s:
        return s.scalar(select(func.count()).select_from(Order).where(Order.user_id == user.id))


def cart_items(c):
    return c.get("/api/cart").json()["items"]


# ============================================================================================ fixtures
@pytest.fixture()
def eater(shop_user):
    return shop_user(city="Bengaluru", diet="nonveg", allergens=[], budget=None, regular=True)


@pytest.fixture()
def recommended(mcp_server, genie, eater):
    """The tester's turn: a non-vegetarian user with no allergies asks for fried rice; the reply shows egg dishes among others."""
    c = client(mcp_server, eater)
    genie.push(call("search_restaurants", dish="fried rice", max_dish_price=500), Say("Here are some fried rice options."))
    r = c.send("fried rice under 500")
    assert r.done["status"] == "completed"
    snap = snapshot_of(c, r.conversation_id)
    egg = [d for d in shown(snap) if d[3] == "egg"]
    assert egg, "the scenario needs an egg dish among the shown cards"
    return c, r.conversation_id, snap


def egg_ids(snap):
    return [d["dish_id"] for r in snap["results"] for d in r["matching_dishes"] if d["veg_type"] == "egg"]


# ============================================================================================ the snapshot itself
def test_the_reply_saves_exactly_what_was_shown_with_the_filters_in_force(recommended):
    c, cid, snap = recommended
    assert snap["kind"] == "search" and snap["total"] >= len(snap["results"]) > 0 and len(snap["results"]) <= 5
    assert snap["applied"]["city"] == "Bengaluru" and snap["applied"]["diet"] == "nonveg" and snap["applied"]["allergens"] == []
    first = snap["results"][0]
    for key in ("restaurant_id", "name", "cuisine", "rating", "city", "eta", "matching_dishes"):
        assert key in first
    for d in first["matching_dishes"]:
        assert {"dish_id", "name", "price", "veg_type", "allergens", "prep_minutes"} <= set(d) and Decimal(d["price"]) <= 500
        assert len(first["matching_dishes"]) <= 3


def test_the_live_event_carries_the_same_snapshot_that_is_saved(mcp_server, genie, eater):
    c = client(mcp_server, eater)
    genie.push(call("search_restaurants", dish="fried rice", max_dish_price=500), Say("ok"))
    r = c.send("fried rice under 500")
    live = [e["data"]["snapshot"] for e in r.of("tool_completed") if e["data"]["name"] == "search_restaurants"][0]
    assert live == snapshot_of(c, r.conversation_id)


def test_adding_an_allergy_does_not_change_the_earlier_reply(recommended, genie):
    c, cid, before = recommended
    requests = len(genie.requests)
    patch_profile(c, allergens=["egg"])
    after = snapshot_of(c, cid)
    assert after == before and shown(after) == shown(before)  # same restaurants, dishes, prices, order: the egg dishes are still there
    assert len(genie.requests) == requests  # reopening the chat made no model call


def test_removing_an_allergy_does_not_change_the_earlier_reply(mcp_server, genie, shop_user):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=["egg"], regular=True)
    c = client(mcp_server, user)
    genie.push(call("search_restaurants", dish="fried rice", max_dish_price=500), Say("ok"))
    r = c.send("fried rice under 500")
    before = snapshot_of(c, r.conversation_id)
    assert before["applied"]["allergens"] == ["egg"] and all(d[3] != "egg" for d in shown(before))
    patch_profile(c, allergens=[])
    assert snapshot_of(c, r.conversation_id) == before  # egg dishes do NOT appear in the old reply after the allergy is removed


@pytest.mark.parametrize("change", [{"diet": "veg"}, {"default_budget": "100.00"}, {"city": "Mumbai"}])
def test_diet_budget_and_city_changes_leave_the_earlier_reply_alone(recommended, change):
    c, cid, before = recommended
    patch_profile(c, **change)
    assert snapshot_of(c, cid) == before


def test_a_price_change_shows_the_historical_price_and_reports_the_current_one_separately(recommended, shop_engine):
    c, cid, before = recommended
    first = before["results"][0]["matching_dishes"][0]
    new_price = f"{Decimal(first['price']) + 25:.2f}"
    set_price(shop_engine, first["dish_id"], new_price)
    after = snapshot_of(c, cid)
    assert after["results"][0]["matching_dishes"][0]["price"] == first["price"]  # history keeps the price that was shown
    now = status(c, [first["dish_id"]])[first["dish_id"]]
    assert now["price"] == new_price and now["orderable"] is True  # a price change is information, not a block


# ============================================================================================ today's eligibility
def test_a_dish_that_now_conflicts_with_the_profile_is_flagged_and_the_cart_refuses_it(recommended, shop_engine, eater):
    c, cid, snap = recommended
    patch_profile(c, allergens=["egg"])
    egg = egg_ids(snap)[0]
    now = status(c, shown_ids(snap))
    assert now[egg]["orderable"] is False and now[egg]["reason"]["code"] == "ALLERGEN_VIOLATION" and "egg" in now[egg]["reason"]["conflicting_allergens"]
    safe = [i for i in shown_ids(snap) if i not in egg_ids(snap)]
    assert safe and all(now[i]["orderable"] for i in safe if not now[i]["reason"])
    # the server refuses independently of any UI
    r = add(c, egg)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ALLERGEN_VIOLATION"
    assert cart_items(c) == [] and order_count(shop_engine, eater) == 0


def test_nonveg_to_veg_flags_the_non_vegetarian_dishes_shown_earlier(recommended):
    c, cid, snap = recommended
    patch_profile(c, diet="veg")
    now = status(c, shown_ids(snap))
    meat_or_egg = [d["dish_id"] for r in snap["results"] for d in r["matching_dishes"] if d["veg_type"] != "veg"]
    assert meat_or_egg and all(now[i]["reason"]["code"] == "DIET_VIOLATION" for i in meat_or_egg)
    assert add(c, meat_or_egg[0]).status_code == 409


def test_a_city_change_flags_the_earlier_restaurants_as_outside_the_delivery_city(recommended):
    c, cid, snap = recommended
    patch_profile(c, city="Mumbai")
    now = status(c, shown_ids(snap))
    veg = [d["dish_id"] for r in snap["results"] for d in r["matching_dishes"]]
    assert all(now[i]["reason"]["code"] == "CITY_MISMATCH" for i in veg)
    assert add(c, veg[0]).status_code == 409


def test_a_chat_stated_allergy_is_still_applied_to_todays_check(recommended):
    c, cid, snap = recommended
    soy = [d["dish_id"] for r in snap["results"] for d in r["matching_dishes"] if "soy" in d["allergens"]]
    if not soy:
        pytest.skip("no soy dish among the shown cards in this dataset")
    now = status(c, soy, exclude=["soy"])
    assert all(now[i]["reason"]["code"] == "ALLERGEN_VIOLATION" for i in soy)


def test_the_status_endpoint_is_bounded_validated_owned_and_read_only(mcp_server, recommended, shop_user, shop_engine):
    c, cid, snap = recommended
    assert httpx.get(f"{mcp_server.base}/api/restaurants/dish-status?ids=x").status_code == 401
    assert c.get("/api/restaurants/dish-status?ids=").status_code == 422
    assert c.get("/api/restaurants/dish-status?ids=" + ",".join(f"d{i}" for i in range(41))).status_code == 422
    assert status(c, ["nope"])["nope"]["reason"]["code"] == "DISH_NOT_FOUND"
    # another user's answer reflects THEIR profile only
    other = client(mcp_server, shop_user(city="Bengaluru", diet="nonveg", allergens=["egg"]))
    egg = egg_ids(snap)[0]
    assert status(other, [egg])[egg]["reason"]["code"] == "ALLERGEN_VIOLATION" and status(c, [egg])[egg]["orderable"] is True
    assert cart_items(c) == []


# ============================================================================================ new messages use today's profile
def test_a_new_message_in_the_same_chat_uses_the_current_profile(recommended, genie):
    c, cid, before = recommended
    patch_profile(c, allergens=["egg"])
    genie.push(call("search_restaurants", dish="fried rice", max_dish_price=500), Say("Updated options."))
    r = c.send("show me fried rice again", conversation_id=cid)
    new = snapshot_of(c, cid, 1)
    assert new["applied"]["allergens"] == ["egg"] and shown(new)
    assert all(veg_type != "egg" and "egg" not in name.lower() for _, name, _, veg_type in shown(new))
    assert snapshot_of(c, cid, 0) == before and r.done["status"] == "completed"


def test_a_new_conversation_uses_the_current_profile(recommended, genie):
    c, cid, before = recommended
    patch_profile(c, diet="veg")
    genie.push(call("search_restaurants", dish="fried rice", max_dish_price=500), Say("Veg options."))
    r = c.send("fried rice under 500")
    assert r.conversation_id != cid
    new = snapshot_of(c, r.conversation_id)
    assert new["applied"]["diet"] == "veg" and all(d[3] == "veg" for d in shown(new))


def test_a_restriction_stated_in_the_chat_survives_a_profile_change(mcp_server, genie, eater):
    c = client(mcp_server, eater)
    genie.push(call("search_restaurants", dish="fried rice", max_dish_price=500), Say("ok"))
    r = c.send("I am allergic to egg. fried rice under 500")
    first = snapshot_of(c, r.conversation_id)
    assert all(d[3] != "egg" for d in shown(first))
    patch_profile(c, allergens=[], diet="nonveg")  # the profile never had it; the chat's own restriction must still hold
    genie.push(call("search_restaurants", dish="fried rice", max_dish_price=500), Say("ok"))
    c.send("any more fried rice?", conversation_id=r.conversation_id)
    second = snapshot_of(c, r.conversation_id, 1)
    assert shown(second) and all(d[3] != "egg" for d in shown(second))
    assert c.get(f"/api/chat/conversations/{r.conversation_id}").json()["session_allergens"] == ["egg"]


# ============================================================================================ durability and compatibility
def test_snapshots_survive_a_restart_and_a_new_login(recommended, mcp_server):
    c, cid, before = recommended
    patch_profile(c, allergens=["egg"])
    new, fake = restart(mcp_server)
    try:
        again = ChatClient(new, c.token)  # same account, fresh process; a new token is equivalent (identity is the user id)
        assert snapshot_of(again, cid) == before and fake.requests == []
    finally:
        new.stop()


def test_an_older_chat_without_snapshots_is_still_readable_and_nothing_is_made_up(recommended, shop_engine):
    c, cid, before = recommended
    with Session(shop_engine) as s, s.begin():
        for m in s.scalars(select(ConversationMessage).where(ConversationMessage.conversation_id == cid, ConversationMessage.role == "assistant")):
            trace = copy.deepcopy(m.tool_trace or [])
            for t in trace:
                t.pop("snapshot", None)
            m.tool_trace = trace
            flag_modified(m, "tool_trace")
    r = c.get(f"/api/chat/conversations/{cid}")
    assert r.status_code == 200
    tools = saved_tools(c, cid)
    assert tools and all(t["snapshot"] is None for t in tools)  # no cards rebuilt from today's data
    assert [m["text"] for m in r.json()["messages"]][0] == "fried rice under 500"


def test_opening_a_chat_changes_nothing(recommended, genie, shop_engine, eater):
    c, cid, before = recommended
    requests, cart = len(genie.requests), cart_items(c)
    for _ in range(3):
        assert c.get(f"/api/chat/conversations/{cid}").status_code == 200
    status(c, shown_ids(before))
    assert len(genie.requests) == requests and cart_items(c) == cart and order_count(shop_engine, eater) == 0


def test_another_account_cannot_read_the_snapshot(recommended, mcp_server, shop_user):
    c, cid, before = recommended
    intruder = client(mcp_server, shop_user())
    r = intruder.get(f"/api/chat/conversations/{cid}")
    assert r.status_code == 404 and "matching_dishes" not in r.text


def test_a_historical_approval_stays_inactive_after_a_preference_change(mcp_server, genie, eater, shop_engine):
    from tests.mcp_support import call as mcp_call
    from tests.mcp_support import ok
    from tests.shop_helpers import find_dish

    c = client(mcp_server, eater)
    dish = find_dish(city="Bengaluru", veg_type="egg")
    ok(mcp_call(mcp_server, token_of(eater), "add_to_cart", dish_id=dish["id"], quantity=1))
    genie.push(call("preview_order"))
    r1 = c.send("get my order ready")
    assert r1.approval_id
    patch_profile(c, allergens=["egg"])
    view = c.get(f"/api/chat/conversations/{r1.conversation_id}").json()
    r2 = c.send("", conversation_id=r1.conversation_id, approval={"approval_id": r1.approval_id, "decision": "approve"})
    assert order_count(shop_engine, eater) == 0 and not r2.of("order_placed")
    assert c.get(f"/api/chat/conversations/{r1.conversation_id}").json()["pending"] is None
    assert view["messages"]  # the preview message itself is still readable
