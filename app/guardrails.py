"""Hard guardrails enforced in code (diet, allergens, closed restaurants, ETA, high-value threshold)."""
from __future__ import annotations

import math
from typing import Any

from app.config import HIGH_VALUE_THRESHOLD_INR

CANONICAL_DIETS = {"veg", "eggetarian", "jain", "nonveg"}

DIET_ALIASES = {
    "veg": "veg",
    "vegetarian": "veg",
    "pure veg": "veg",
    "pure_veg": "veg",
    "jain": "jain",
    "jain-friendly": "jain",
    "jain_friendly": "jain",
    "egg": "eggetarian",
    "eggetarian": "eggetarian",
    "eggitarian": "eggetarian",
    "nonveg": "nonveg",
    "non-veg": "nonveg",
    "non_veg": "nonveg",
    "non vegetarian": "nonveg",
    "all": "nonveg",
}

CANONICAL_ALLERGENS = {"dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"}

ALLERGEN_ALIASES = {
    "dairy": "dairy",
    "milk": "dairy",
    "lactose": "dairy",
    "cheese": "dairy",
    "paneer": "dairy",
    "ghee": "dairy",
    "butter": "dairy",
    "cream": "dairy",
    "egg": "egg",
    "eggs": "egg",
    "anda": "egg",
    "gluten": "gluten",
    "wheat": "gluten",
    "maida": "gluten",
    "peanut": "peanut",
    "peanuts": "peanut",
    "groundnut": "peanut",
    "groundnuts": "peanut",
    "moongfali": "peanut",
    "shellfish": "shellfish",
    "prawn": "shellfish",
    "prawns": "shellfish",
    "shrimp": "shellfish",
    "crab": "shellfish",
    "lobster": "shellfish",
    "soy": "soy",
    "soya": "soy",
    "soybean": "soy",
    "soybeans": "soy",
    "tofu": "soy",
    "tree_nut": "tree_nut",
    "tree nut": "tree_nut",
    "tree nuts": "tree_nut",
    "treenut": "tree_nut",
    "treenuts": "tree_nut",
    "nut": "tree_nut",
    "nuts": "tree_nut",
    "almond": "tree_nut",
    "almonds": "tree_nut",
    "cashew": "tree_nut",
    "cashews": "tree_nut",
    "walnut": "tree_nut",
    "pistachio": "tree_nut",
}


def normalize_diet(diet: str | None) -> str:
    if not diet:
        return "nonveg"
    d = diet.strip().lower()
    if d in DIET_ALIASES:
        return DIET_ALIASES[d]
    raise ValueError(f"Unsupported diet '{diet}'. Allowed: veg, jain, eggetarian, nonveg.")


def normalize_allergens(allergens: list[str] | None) -> list[str]:
    if not allergens:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in allergens:
        if not raw:
            continue
        key = str(raw).strip().lower()
        canon = ALLERGEN_ALIASES.get(key, key.replace(" ", "_"))
        if canon not in seen:
            seen.add(canon)
            out.append(canon)
    return sorted(out)


def check_diet_compatibility(dish: dict[str, Any], user_diet: str) -> tuple[bool, str | None]:
    """Return (is_safe, violation_reason)."""
    diet = normalize_diet(user_diet)
    veg_type = str(dish.get("veg_type", "nonveg")).lower()
    jain_friendly = bool(dish.get("jain_friendly", False))

    if diet == "nonveg":
        return True, None
    if diet == "eggetarian":
        if veg_type in ("veg", "egg"):
            return True, None
        return False, f"'{dish['name']}' is non-veg and violates your eggetarian diet."
    if diet == "veg":
        if veg_type == "veg":
            return True, None
        return False, f"'{dish['name']}' is {veg_type} and violates your vegetarian diet."
    if diet == "jain":
        if veg_type != "veg":
            return False, f"'{dish['name']}' is {veg_type} and violates your Jain diet."
        if not jain_friendly:
            return False, f"'{dish['name']}' is not Jain-friendly (may contain onion/garlic/root veggies)."
        return True, None
    return False, f"Unknown diet constraint: {diet}."


def check_allergen_compatibility(dish: dict[str, Any], user_allergens: list[str]) -> tuple[bool, list[str], str | None]:
    """Return (is_safe, matched_allergens, violation_reason)."""
    blocked = set(normalize_allergens(user_allergens))
    if not blocked:
        return True, [], None
    dish_allergens = set(normalize_allergens(dish.get("allergens") or []))
    hits = sorted(blocked.intersection(dish_allergens))
    if hits:
        joined = ", ".join(hits)
        return False, hits, f"'{dish['name']}' contains your allergen(s): {joined}."
    return True, [], None


def check_restaurant_open(restaurant: dict[str, Any]) -> tuple[bool, str | None]:
    if not bool(restaurant.get("is_open", False)):
        return False, f"'{restaurant['name']}' ({restaurant['id']}) is currently closed and cannot accept orders."
    return True, None


def validate_dish_for_user(
    dish: dict[str, Any],
    restaurant: dict[str, Any],
    user: dict[str, Any],
) -> dict[str, Any]:
    """Run every hard guardrail on a dish + restaurant for a user.

    Returns {'allowed': bool, 'code': str | None, 'reason': str | None, 'matched_allergens': list[str]}.
    """
    open_ok, open_reason = check_restaurant_open(restaurant)
    if not open_ok:
        return {
            "allowed": False,
            "code": "RESTAURANT_CLOSED",
            "reason": open_reason,
            "matched_allergens": [],
        }

    allergen_ok, matched, allergen_reason = check_allergen_compatibility(dish, user.get("allergens") or [])
    if not allergen_ok:
        return {
            "allowed": False,
            "code": "ALLERGEN_VIOLATION",
            "reason": allergen_reason,
            "matched_allergens": matched,
        }

    diet_ok, diet_reason = check_diet_compatibility(dish, user.get("diet") or "nonveg")
    if not diet_ok:
        return {
            "allowed": False,
            "code": "DIET_VIOLATION",
            "reason": diet_reason,
            "matched_allergens": [],
        }

    return {"allowed": True, "code": None, "reason": None, "matched_allergens": []}


def requires_high_value_reconfirm(grand_total: float) -> bool:
    return grand_total > HIGH_VALUE_THRESHOLD_INR


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1 - a)))


def compute_eta_minutes(
    prep_minutes: int,
    rest_lat: float,
    rest_lng: float,
    user_lat: float,
    user_lng: float,
) -> tuple[int, float, int]:
    """Return (total_eta_minutes, distance_km, travel_minutes).

    Formula: travel_minutes = ceil(distance_km / 20 km/h * 60) + 4 min pickup buffer.
    Capped reasonably so cross-city tests still produce clear realistic numbers.
    """
    dist_km = haversine_km(rest_lat, rest_lng, user_lat, user_lng)
    # Realistic intra-city bike courier speed ~22 km/h + 3 min pickup buffer
    travel_min = max(4, math.ceil((dist_km / 22.0) * 60) + 3)
    total_eta = int(prep_minutes) + travel_min
    return total_eta, round(dist_km, 2), travel_min
