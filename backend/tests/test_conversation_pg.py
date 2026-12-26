"""Phase 8.6 on REAL PostgreSQL: durable conversations. Skipped (never "passed") unless TEST_DATABASE_URL points at the guarded disposable local database.

Covers what SQLite cannot show: timezone-aware timestamps, JSON round trips, the unique constraints under real concurrency, cascades, a revision-0003
upgrade over existing data, and a restart of the whole application against the same database.
"""
import argparse
import json
import threading

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import func, inspect, select, text
from sqlalchemy.exc import IntegrityError

from app.agent.conversation_repo import ConversationRepo
from app.models import Conversation, ConversationMessage, User
from tests.agent_support import ChatClient, FakeLlm, Say, call
from tests.mcp_support import McpServer, token_of
from tests.pg_common import BACKEND_DIR, make_user

pytestmark = pytest.mark.pg


def token(user_id):
    from datetime import timedelta

    from app.auth.tokens import create_access_token

    return create_access_token(user_id, timedelta(minutes=30))


@pytest.fixture()
def pg_server(pg):
    server = McpServer(pg).start()
    fake = FakeLlm()
    server.app.state.genie.set_llm(fake)
    try:
        yield server, fake
    finally:
        server.stop()


def test_the_conversation_tables_exist_with_their_constraints_and_timezone_aware_timestamps(pg, pg_engine):
    names = set(inspect(pg_engine).get_table_names())
    assert {"conversations", "conversation_messages"} <= names
    uniques = {u["name"] for u in inspect(pg_engine).get_unique_constraints("conversation_messages")}
    assert {"uq_conversation_messages_seq", "uq_conversation_messages_client_id"} <= uniques
    with pg_engine.connect() as c:
        assert c.execute(text("select version_num from alembic_version")).scalar() == "0003"
        types = dict(c.execute(text("select column_name, data_type from information_schema.columns where table_name='conversations' and column_name in ('created_at','updated_at','context')")).all())
    assert types["created_at"] == "timestamp with time zone" and types["updated_at"] == "timestamp with time zone" and types["context"] in ("json", "jsonb")


def test_save_restore_json_round_trip_and_cascade_on_postgresql(pg):
    uid, other = make_user(pg), make_user(pg)
    repo = ConversationRepo(lambda: pg)
    repo.create(uid, "c_pg_one")
    repo.begin_turn("c_pg_one", turn_number=1, turn_id="t1", client_message_id="pg_client_1", text="I am allergic to dairy", kind="message",
                    restrictions={"session_allergens": {"dairy"}, "explicit_budget": 300, "request_diet": "veg"}, context={"seen_names": {"gulab jamun (large)"}, "known_order_ids": {7}})
    repo.finish_turn("c_pg_one", turn_number=1, turn_id="t1", status="done", text="Noted.", tool_trace=[{"name": "search_restaurants", "arguments": {"dish": "ünïcode ₹"}, "status": "ok"}],
                     last_state="SHOPPING", restrictions={"session_allergens": {"dairy"}, "explicit_budget": 300, "request_diet": "veg"}, context={"seen_names": {"gulab jamun (large)"}, "known_order_ids": {7}})
    stored = repo.load(uid, "c_pg_one")
    assert stored.session_allergens == ["dairy"] and str(stored.explicit_budget) == "300.00" and stored.request_diet == "veg" and stored.context["known_order_ids"] == [7]
    assert stored.created_at.tzinfo is not None and [m.seq for m in stored.messages] == [1, 2] and stored.messages[1].tool_trace[0]["arguments"]["dish"] == "ünïcode ₹"
    assert repo.load(other, "c_pg_one") is None and repo.delete(other, "c_pg_one") is False
    assert repo.delete(uid, "c_pg_one") is True
    with pg() as s:
        assert s.scalar(select(func.count()).select_from(ConversationMessage)) == 0


def test_concurrent_writers_cannot_duplicate_a_sequence_number_or_a_client_message_id(pg):
    uid = make_user(pg)
    repo = ConversationRepo(lambda: pg)
    repo.create(uid, "c_pg_race")
    results, barrier = [], threading.Barrier(8)

    def writer(n):
        barrier.wait()
        try:
            repo.begin_turn("c_pg_race", turn_number=n, turn_id=f"t{n}", client_message_id=f"pg_race_{n}", text=f"m{n}", kind="message", restrictions={}, context={})
            results.append("ok")
        except IntegrityError:
            results.append("conflict")

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(8)]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    with pg() as s:
        seqs = [m.seq for m in s.scalars(select(ConversationMessage).where(ConversationMessage.conversation_id == "c_pg_race").order_by(ConversationMessage.seq))]
    assert len(seqs) == len(set(seqs)) == results.count("ok") >= 1 and seqs == list(range(1, len(seqs) + 1))  # whoever lost the race changed nothing
    # the same client_message_id, started concurrently: exactly one wins
    results.clear()
    barrier2 = threading.Barrier(6)

    def same(n):
        barrier2.wait()
        try:
            repo.begin_turn("c_pg_race", turn_number=100 + n, turn_id=f"s{n}", client_message_id="pg_same_id_1", text="same", kind="message", restrictions={}, context={})
            results.append("ok")
        except IntegrityError:
            results.append("conflict")

    ts = [threading.Thread(target=same, args=(n,)) for n in range(6)]
    [t.start() for t in ts]
    [t.join(60) for t in ts]
    assert results.count("ok") == 1 and results.count("conflict") == 5


def test_the_application_restart_keeps_history_and_restrictions_but_not_approvals_on_postgresql(pg, pg_server):
    server, fake = pg_server
    uid = make_user(pg, city="Bengaluru", diet="veg")
    from tests.shop_helpers import find_dish

    dish = find_dish(city="Bengaluru", veg_type="veg", no_allergen="peanut")
    a = ChatClient(server, token(uid))
    fake.push(Say("Noted."), call("add_to_cart", dish_id=dish["id"], quantity=1), Say("Added."))
    r1 = a.send("I am allergic to soy")
    a.send(f"add one {dish['name']}", conversation_id=r1.conversation_id)
    pre = a.send("checkout", conversation_id=r1.conversation_id)
    assert pre.of("confirmation_required")
    new = McpServer(pg).start()
    try:
        nf = FakeLlm()
        new.app.state.genie.set_llm(nf)
        b = ChatClient(new, token(uid))
        view = b.get(f"/api/chat/conversations/{r1.conversation_id}").json()
        assert view["session_allergens"] == ["soy"] and view["pending"] is None and view["restore_notice"] and len(view["messages"]) >= 5
        res = b.send("", conversation_id=r1.conversation_id, approval={"approval_id": pre.approval_id, "decision": "approve"})
        assert not res.of("order_placed")
        with pg() as s:
            from app.models import Order

            assert s.scalar(select(func.count()).select_from(Order)) == 0
    finally:
        new.stop()


def test_revision_0003_upgrades_over_existing_data_without_changing_it(pg, pg_engine):
    uid = make_user(pg, city="Pune", diet="veg")
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.cmd_opts = argparse.Namespace(x=[f"db_url={pg_engine.url.render_as_string(hide_password=False)}"])
    with pg_engine.connect() as c:
        before = {t: c.execute(text(f"select * from {t} order by 1")).fetchall() for t in ("users", "restaurants", "dishes")}
    command.downgrade(config, "0002")
    try:
        assert "conversations" not in inspect(pg_engine).get_table_names()
        with pg_engine.connect() as c:
            assert c.execute(text("select version_num from alembic_version")).scalar() == "0002"
    finally:
        command.upgrade(config, "head")
    with pg_engine.connect() as c:
        after = {t: c.execute(text(f"select * from {t} order by 1")).fetchall() for t in before}
        assert c.execute(text("select version_num from alembic_version")).scalar() == "0003"
    assert after == before and len(before["users"]) == 1 and uid
