from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

IS_VERCEL = bool(os.getenv("VERCEL"))
DATABASE_URL = (
    os.getenv("DATABASE_URL")
    or os.getenv("POSTGRES_URL")
    or os.getenv("POSTGRES_URL_NON_POOLING")
    or ""
).strip()
DEFAULT_DB_FILE = Path("/tmp/twiggy.db") if IS_VERCEL else (BASE_DIR / "twiggy.db")
DB_PATH = Path(os.getenv("TWIGGY_DB_PATH", str(DEFAULT_DB_FILE)))
DATASET_DIR = Path(os.getenv("TWIGGY_DATASET_DIR", str(BASE_DIR / "dataset" / "twiggy_genie_v1")))
JWT_SECRET = os.getenv("TWIGGY_JWT_SECRET", "twiggy-genie-dev-secret-change-in-prod-2026")
JWT_ALGORITHM = "HS256"
TOKEN_TTL_SECONDS = int(os.getenv("TOKEN_TTL_SECONDS", str(60 * 60 * 24 * 7)))  # 7 days
EVAL_TOKEN_TTL_SECONDS = int(os.getenv("EVAL_TOKEN_TTL_SECONDS", str(60 * 60 * 6)))  # 6 hours
CONFIRMATION_TTL_SECONDS = int(os.getenv("CONFIRMATION_TTL_SECONDS", "300"))  # 5 min
ORDER_SIM_INTERVAL_SECONDS = float(os.getenv("ORDER_SIM_INTERVAL_SECONDS", "12"))
HIGH_VALUE_THRESHOLD_INR = int(os.getenv("HIGH_VALUE_THRESHOLD_INR", "2000"))

DELIVERY_FEE_BASE = 29
DELIVERY_FEE_FREE_ABOVE = 499
GST_RATE = 0.05  # 5% restaurant GST

# Default delivery centroids for each of the 6 dataset cities
CITY_CENTROIDS: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9680, 77.5871),
    "Chennai": (13.0689, 80.2747),
    "Delhi": (28.6225, 77.2146),
    "Hyderabad": (17.3892, 78.4804),
    "Mumbai": (19.0590, 72.8782),
    "Pune": (18.5116, 73.8745),
}

CITY_ALIASES: dict[str, str] = {
    "bengaluru": "Bengaluru",
    "bangalore": "Bengaluru",
    "blr": "Bengaluru",
    "chennai": "Chennai",
    "madras": "Chennai",
    "delhi": "Delhi",
    "new delhi": "Delhi",
    "ncr": "Delhi",
    "hyderabad": "Hyderabad",
    "hyd": "Hyderabad",
    "mumbai": "Mumbai",
    "bombay": "Mumbai",
    "pune": "Pune",
    "poona": "Pune",
}


def canonical_city(city: str | None) -> str:
    if not city:
        return "Bengaluru"
    c = city.strip().lower()
    if c in CITY_ALIASES:
        return CITY_ALIASES[c]
    # Exact case-insensitive check
    for name in CITY_CENTROIDS:
        if name.lower() == c:
            return name
    return city.strip().title()


def default_coords_for_city(city: str) -> tuple[float, float]:
    return CITY_CENTROIDS.get(canonical_city(city), CITY_CENTROIDS["Bengaluru"])


def default_address_for_city(city: str) -> str:
    canon = canonical_city(city)
    samples = {
        "Bengaluru": "12 MG Road, Indiranagar, Bengaluru 560038",
        "Chennai": "24 Cathedral Road, Gopalapuram, Chennai 600086",
        "Delhi": "18 Connaught Place, Block B, New Delhi 110001",
        "Hyderabad": "42 Road No. 12, Banjara Hills, Hyderabad 500034",
        "Mumbai": "7 Pali Hill, Bandra West, Mumbai 400050",
        "Pune": "15 Koregaon Park, Lane 6, Pune 411001",
    }
    return samples.get(canon, f"Central Area, {canon}")
