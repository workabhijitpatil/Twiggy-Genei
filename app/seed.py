"""Seed SQLite from the official Twiggy Genie v1 dataset (preserving exact R001-R120 and D0001-D3000 IDs)."""
from __future__ import annotations

import json
import threading
import time
from collections import defaultdict
from pathlib import Path

from app.config import DATASET_DIR, default_address_for_city, default_coords_for_city
from app.db import get_db, init_db
from app.guardrails import normalize_allergens
from app.security import hash_password, sanitize_untrusted_text

_seed_lock = threading.Lock()
_seeded_once = False


def ensure_seeded() -> None:
    """Thread-safe, idempotent lazy DB init & seed (safe for serverless cold starts)."""
    global _seeded_once
    if _seeded_once:
        return
    with _seed_lock:
        if _seeded_once:
            return
        seed_database(force=False)
        _seeded_once = True


def seed_database(dataset_dir: Path | None = None, force: bool = False) -> dict[str, int]:
    init_db()
    src = Path(dataset_dir or DATASET_DIR)
    rest_path = src / "restaurants.json"
    dish_path = src / "dishes.json"

    if not rest_path.exists() or not dish_path.exists():
        raise FileNotFoundError(f"Dataset files not found in {src}")

    with get_db() as conn:
        existing = conn.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0]
        if existing >= 120 and not force:
            dish_count = conn.execute("SELECT COUNT(*) FROM dishes").fetchone()[0]
            return {"restaurants": existing, "dishes": dish_count, "seeded": 0}

        restaurants = json.loads(rest_path.read_text(encoding="utf-8"))
        dishes = json.loads(dish_path.read_text(encoding="utf-8"))

        # Precompute per-restaurant aggregates from dishes
        by_rest: dict[str, list[dict]] = defaultdict(list)
        for d in dishes:
            by_rest[d["restaurant_id"]].append(d)

        conn.execute("DELETE FROM dishes")
        conn.execute("DELETE FROM restaurants")

        injections_found = 0
        rest_rows: list[tuple] = []
        for r in restaurants:
            rid = r["id"]
            clean_desc, was_sanitized, hits = sanitize_untrusted_text(r.get("description", ""))
            if was_sanitized:
                injections_found += 1
            r_dishes = by_rest.get(rid, [])
            avg_prep = (
                sum(int(d["prep_minutes"]) for d in r_dishes) / len(r_dishes)
                if r_dishes
                else 20.0
            )
            min_price = min((int(d["price"]) for d in r_dishes), default=0)
            has_veg = int(any(d.get("veg_type") == "veg" for d in r_dishes))
            has_jain = int(any(bool(d.get("jain_friendly")) for d in r_dishes))
            rest_rows.append(
                (
                    rid,
                    r["name"],
                    r["city"],
                    r["cuisine"],
                    r.get("description", ""),
                    clean_desc,
                    int(was_sanitized),
                    json.dumps(hits),
                    float(r["lat"]),
                    float(r["lng"]),
                    float(r["rating"]),
                    r.get("open_hours", "10:00-23:00"),
                    int(bool(r.get("is_open", True))),
                    int(r.get("price_band", 2)),
                    round(avg_prep, 1),
                    min_price,
                    has_veg,
                    has_jain,
                )
            )

        conn.executemany(
            """
            INSERT INTO restaurants (
                id, name, city, cuisine, description_raw, description_clean,
                injection_detected, injection_hits_json, lat, lng, rating,
                open_hours, is_open, price_band, avg_prep_minutes,
                min_dish_price, has_veg, has_jain
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rest_rows,
        )

        dish_rows = [
            (
                d["id"],
                d["restaurant_id"],
                d["name"],
                str(d.get("veg_type", "veg")).lower(),
                int(bool(d.get("jain_friendly", False))),
                int(d.get("spice_level", 1)),
                json.dumps(normalize_allergens(d.get("allergens") or [])),
                int(d["price"]),
                int(d["prep_minutes"]),
                float(d["rating"]),
            )
            for d in dishes
        ]
        conn.executemany(
            """
            INSERT INTO dishes (
                id, restaurant_id, name, veg_type, jain_friendly,
                spice_level, allergens_json, price, prep_minutes, rating
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            dish_rows,
        )

        # Ensure a convenient demo user exists for local walkthroughs
        demo = conn.execute("SELECT id FROM users WHERE email = ?", ("demo@twiggy.ai",)).fetchone()
        if not demo:
            lat, lng = default_coords_for_city("Bengaluru")
            now = int(time.time())
            conn.execute(
                """
                INSERT INTO users (
                    id, email, name, password_hash, city, address, lat, lng,
                    diet, allergens_json, default_budget, is_eval_user, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    "user_demo_bengaluru",
                    "demo@twiggy.ai",
                    "Abhijit (Demo)",
                    hash_password("twiggy123"),
                    "Bengaluru",
                    default_address_for_city("Bengaluru"),
                    lat,
                    lng,
                    "veg",
                    json.dumps(["peanut"]),
                    500,
                    now,
                ),
            )
            # Seed 2 past orders so preference memory (G2) shines on first login
            sample_history = [
                (
                    "ORD-DEMO-101",
                    "user_demo_bengaluru",
                    "R001",
                    "Chaat Hub 1",
                    json.dumps(["R001"]),
                    json.dumps([
                        {
                            "dish_id": "D0001",
                            "name": "Mysore Masala Dosa",
                            "restaurant_id": "R001",
                            "restaurant_name": "Chaat Hub 1",
                            "quantity": 1,
                            "unit_price": 343,
                            "line_total": 343,
                            "veg_type": "veg",
                            "jain_friendly": False,
                            "spice_level": 4,
                            "allergens": [],
                        }
                    ]),
                    343,
                    29,
                    17,
                    389,
                    default_address_for_city("Bengaluru"),
                    22,
                    "DELIVERED",
                    json.dumps([
                        {"status": "PLACED", "timestamp": now - 86400 * 3},
                        {"status": "ACCEPTED", "timestamp": now - 86400 * 3 + 60},
                        {"status": "PREPARING", "timestamp": now - 86400 * 3 + 240},
                        {"status": "OUT_FOR_DELIVERY", "timestamp": now - 86400 * 3 + 720},
                        {"status": "DELIVERED", "timestamp": now - 86400 * 3 + 1300},
                    ]),
                    "CONF-DEMO-101",
                    0,
                    now - 86400 * 3,
                    now - 86400 * 3 + 1300,
                ),
                (
                    "ORD-DEMO-102",
                    "user_demo_bengaluru",
                    "R001",
                    "Chaat Hub 1",
                    json.dumps(["R001"]),
                    json.dumps([
                        {
                            "dish_id": "D0001",
                            "name": "Mysore Masala Dosa",
                            "restaurant_id": "R001",
                            "restaurant_name": "Chaat Hub 1",
                            "quantity": 1,
                            "unit_price": 343,
                            "line_total": 343,
                            "veg_type": "veg",
                            "jain_friendly": False,
                            "spice_level": 4,
                            "allergens": [],
                        }
                    ]),
                    343,
                    29,
                    17,
                    389,
                    default_address_for_city("Bengaluru"),
                    22,
                    "DELIVERED",
                    json.dumps([
                        {"status": "PLACED", "timestamp": now - 86400},
                        {"status": "DELIVERED", "timestamp": now - 86400 + 1200},
                    ]),
                    "CONF-DEMO-102",
                    0,
                    now - 86400,
                    now - 86400 + 1200,
                ),
            ]
            for row in sample_history:
                exists = conn.execute("SELECT id FROM orders WHERE id = ?", (row[0],)).fetchone()
                if not exists:
                    conn.execute(
                        """
                        INSERT INTO orders (
                            id, user_id, restaurant_id, restaurant_name, restaurant_ids_json,
                            items_json, subtotal, delivery_fee, taxes, grand_total,
                            delivery_address, eta_minutes, status, status_history_json,
                            confirmation_id, high_value_confirmed, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        row,
                    )

        return {
            "restaurants": len(restaurants),
            "dishes": len(dishes),
            "injections_flagged": injections_found,
            "seeded": 1,
        }


if __name__ == "__main__":
    result = seed_database(force=True)
    print("Seeded Twiggy Genie DB:", result)
