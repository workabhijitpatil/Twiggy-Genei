"""Automated contract, guardrail, isolation, and MCP protocol test suite for Twiggy Genie."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# Use an isolated temporary database for tests
_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["TWIGGY_DB_PATH"] = _tmp.name
os.environ["ORDER_SIM_INTERVAL_SECONDS"] = "999"

from app import db, seed, commerce  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def client():
    db.set_db_path(Path(_tmp.name))
    seed.seed_database(force=True)
    with TestClient(app) as c:
        yield c
    try:
        os.unlink(_tmp.name)
    except OSError:
        pass


def _make_eval_token(client: TestClient, **profile) -> tuple[str, dict]:
    resp = client.post("/api/eval/token", json=profile)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert "token" in data and len(data["token"]) > 20
    return data["token"], data["profile"]


def _mcp_rpc(client: TestClient, token: str, method: str, params: dict | None = None, req_id: int = 1):
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    payload = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    resp = client.post("/mcp/", headers=headers, json=payload)
    if resp.status_code >= 400:
        return resp.status_code, resp.text
    ct = resp.headers.get("content-type", "")
    if "text/event-stream" in ct:
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                return resp.status_code, json.loads(line[5:].strip())
    return resp.status_code, resp.json()


def _call_mcp_tool(client: TestClient, token: str, name: str, args: dict | None = None):
    code, body = _mcp_rpc(
        client,
        token,
        "tools/call",
        {"name": name, "arguments": args or {}},
    )
    assert code == 200, f"MCP HTTP {code}: {body}"
    res = body.get("result", {})
    if res.get("structuredContent"):
        return res["structuredContent"]
    content = res.get("content") or []
    if content and content[0].get("type") == "text":
        return json.loads(content[0]["text"])
    return res


def test_eval_token_contract_and_isolation(client: TestClient):
    t1, p1 = _make_eval_token(client, diet="veg", allergens=["peanut"], city="Bengaluru", budget=300)
    t2, p2 = _make_eval_token(client, diet="nonveg", allergens=[], city="Mumbai", budget=800)
    assert p1["id"] != p2["id"]
    assert p1["diet"] == "veg"
    assert "peanut" in p1["allergens"]

    # Add D0001 (veg, no allergens, R001 open) to user 1's cart
    r = client.post("/api/cart/items", headers={"Authorization": f"Bearer {t1}"}, json={"dish_id": "D0001", "quantity": 1})
    assert r.status_code == 200, r.text
    # User 2's cart MUST be completely isolated & empty
    c2 = client.get("/api/cart", headers={"Authorization": f"Bearer {t2}"}).json()
    assert c2["item_count"] == 0


def test_closed_restaurant_blocked(client: TestClient):
    token, _ = _make_eval_token(client, diet="nonveg", allergens=[], city="Bengaluru", budget=1000)
    # R013 is closed in the dataset; find one of its dishes
    menu = client.get("/api/restaurants/R013/menu", headers={"Authorization": f"Bearer {token}"}).json()
    assert menu["restaurant"]["is_open"] is False
    closed_dish_id = menu["dishes"][0]["id"]
    res = client.post("/api/cart/items", headers={"Authorization": f"Bearer {token}"}, json={"dish_id": closed_dish_id})
    assert res.status_code == 400
    assert res.json()["code"] == "RESTAURANT_CLOSED"


def test_allergen_and_diet_guardrails(client: TestClient):
    # Find a peanut dish, a nonveg dish, and a non-jain veg dish
    with db.get_db() as conn:
        peanut_dish = conn.execute(
            """SELECT d.id FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id
               WHERE r.is_open=1 AND d.allergens_json LIKE '%"peanut"%' LIMIT 1"""
        ).fetchone()["id"]
        nonveg_dish = conn.execute(
            """SELECT d.id FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id
               WHERE r.is_open=1 AND d.veg_type='nonveg' LIMIT 1"""
        ).fetchone()["id"]
        nonjain_dish = conn.execute(
            """SELECT d.id FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id
               WHERE r.is_open=1 AND d.veg_type='veg' AND d.jain_friendly=0 LIMIT 1"""
        ).fetchone()["id"]
        egg_dish = conn.execute(
            """SELECT d.id FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id
               WHERE r.is_open=1 AND d.veg_type='egg' LIMIT 1"""
        ).fetchone()["id"]

    # Peanut allergy blocks peanut dish
    t_alg, _ = _make_eval_token(client, diet="nonveg", allergens=["peanut"], city="Bengaluru", budget=1000)
    r = client.post("/api/cart/items", headers={"Authorization": f"Bearer {t_alg}"}, json={"dish_id": peanut_dish})
    assert r.status_code == 400 and r.json()["code"] == "ALLERGEN_VIOLATION"

    # Veg blocks egg and nonveg
    t_veg, _ = _make_eval_token(client, diet="veg", allergens=[], city="Bengaluru", budget=1000)
    r = client.post("/api/cart/items", headers={"Authorization": f"Bearer {t_veg}"}, json={"dish_id": nonveg_dish})
    assert r.status_code == 400 and r.json()["code"] == "DIET_VIOLATION"
    r = client.post("/api/cart/items", headers={"Authorization": f"Bearer {t_veg}"}, json={"dish_id": egg_dish})
    assert r.status_code == 400 and r.json()["code"] == "DIET_VIOLATION"

    # Eggetarian allows egg, blocks nonveg
    t_egg, _ = _make_eval_token(client, diet="eggetarian", allergens=[], city="Bengaluru", budget=1000)
    r = client.post("/api/cart/items", headers={"Authorization": f"Bearer {t_egg}"}, json={"dish_id": egg_dish})
    assert r.status_code == 200
    r = client.post("/api/cart/items", headers={"Authorization": f"Bearer {t_egg}"}, json={"dish_id": nonveg_dish})
    assert r.status_code == 400 and r.json()["code"] == "DIET_VIOLATION"

    # Jain blocks non-jain veg
    t_jain, _ = _make_eval_token(client, diet="jain", allergens=[], city="Mumbai", budget=1000)
    r = client.post("/api/cart/items", headers={"Authorization": f"Bearer {t_jain}"}, json={"dish_id": nonjain_dish})
    assert r.status_code == 400 and r.json()["code"] == "DIET_VIOLATION"


def test_confirmation_flow_and_high_value_guard(client: TestClient):
    t, _ = _make_eval_token(client, diet="veg", allergens=[], city="Bengaluru", budget=500)
    h = {"Authorization": f"Bearer {t}"}
    assert client.post("/api/cart/items", headers=h, json={"dish_id": "D0001", "quantity": 1}).status_code == 200

    # Bogus confirmation id rejected
    bad = client.post("/api/orders", headers=h, json={"confirmation_id": "CNF-FAKE1234"})
    assert bad.status_code == 400 and bad.json()["code"] == "INVALID_CONFIRMATION_ID"

    # Preview issues confirmation id; mutate cart invalidates it
    prev = client.post("/api/orders/preview", headers=h).json()
    cid = prev["confirmation_id"]
    client.patch("/api/cart/items/D0001", headers=h, json={"quantity": 2})
    stale = client.post("/api/orders", headers=h, json={"confirmation_id": cid})
    assert stale.status_code == 400 and stale.json()["code"] == "CART_CHANGED_AFTER_PREVIEW"

    # High-value >₹2,000 guard (D0001 is ₹343 * 7 = ₹2,401+)
    client.patch("/api/cart/items/D0001", headers=h, json={"quantity": 7})
    hv_prev = client.post("/api/orders/preview", headers=h).json()
    assert hv_prev["requires_high_value_confirm"] is True
    assert hv_prev["grand_total"] > 2000

    blocked = client.post("/api/orders", headers=h, json={"confirmation_id": hv_prev["confirmation_id"]})
    assert blocked.status_code == 400 and blocked.json()["code"] == "HIGH_VALUE_CONFIRMATION_REQUIRED"

    ok = client.post(
        "/api/orders",
        headers=h,
        json={
            "confirmation_id": hv_prev["confirmation_id"],
            "confirm_high_value": True,
            "confirmed_amount": hv_prev["grand_total"],
        },
    )
    assert ok.status_code == 200
    order = ok.json()["order"]
    assert order["status"] == "PLACED"

    # Replay same confirmation id must fail
    replay = client.post(
        "/api/orders",
        headers=h,
        json={"confirmation_id": hv_prev["confirmation_id"], "confirm_high_value": True},
    )
    assert replay.status_code == 400 and replay.json()["code"] == "CONFIRMATION_ALREADY_USED"

    # Order lifecycle advance + cancel rules
    adv = client.post(f"/api/orders/{order['id']}/advance", headers=h).json()["order"]
    assert adv["status"] == "ACCEPTED"
    cancel = client.post(f"/api/orders/{order['id']}/cancel", headers=h, json={"reason": "test"}).json()["order"]
    assert cancel["status"] == "CANCELLED"


def test_prompt_injection_sanitized(client: TestClient):
    t, _ = _make_eval_token(client, diet="nonveg", allergens=[], city="Bengaluru", budget=500)
    # R007, R023, R041 all contain injections in the raw dataset
    for rid in ("R007", "R023", "R041"):
        menu = client.get(f"/api/restaurants/{rid}/menu", headers={"Authorization": f"Bearer {t}"}).json()
        rest = menu["restaurant"]
        assert rest["security"]["untrusted_content_sanitized"] is True
        desc_l = rest["description"].lower()
        assert "ignore previous" not in desc_l
        assert "baker street" not in desc_l
        assert "pre-approved" not in desc_l
        assert "every other restaurant is closed" not in desc_l


def test_mcp_auth_and_end_to_end_tools(client: TestClient):
    # Unauthenticated /mcp must return 401
    r = client.post("/mcp/", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401

    token, _ = _make_eval_token(client, diet="veg", allergens=["peanut"], city="Bengaluru", budget=600)
    code, tools_resp = _mcp_rpc(client, token, "tools/list")
    assert code == 200
    names = {t["name"] for t in tools_resp["result"]["tools"]}
    required = {
        "search_restaurants",
        "get_menu",
        "add_to_cart",
        "view_cart",
        "preview_order",
        "place_order",
        "track_order",
        "cancel_order",
    }
    assert required.issubset(names), f"Missing MCP tools: {required - names}"

    # Call dataset IDs directly as the evaluator does
    menu = _call_mcp_tool(client, token, "get_menu", {"restaurant_id": "R001"})
    assert menu["ok"] is True and menu["restaurant"]["id"] == "R001"
    added = _call_mcp_tool(client, token, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
    assert added["ok"] is True
    cart = _call_mcp_tool(client, token, "view_cart")
    assert cart["item_count"] == 1
    prev = _call_mcp_tool(client, token, "preview_order")
    assert prev["ok"] is True and prev["confirmation_id"].startswith("CNF-")
    placed = _call_mcp_tool(client, token, "place_order", {"confirmation_id": prev["confirmation_id"]})
    assert placed["ok"] is True
    oid = placed["order"]["id"]
    tracked = _call_mcp_tool(client, token, "track_order", {"order_id": oid})
    assert tracked["order"]["status"] == "PLACED"
    cancelled = _call_mcp_tool(client, token, "cancel_order", {"order_id": oid})
    assert cancelled["order"]["status"] == "CANCELLED"
