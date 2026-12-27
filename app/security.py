"""Security primitives: password hashing (PBKDF2-SHA256), JWT HS256, and prompt-injection sanitizer."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from typing import Any

from app.config import JWT_SECRET

# ---------------------------------------------------------------------------
# Password hashing (zero external crypto dependency; stdlib PBKDF2-SHA256)
# ---------------------------------------------------------------------------
PBKDF2_ITERATIONS = 200_000


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${base64.urlsafe_b64encode(salt).decode()}${base64.urlsafe_b64encode(dk).decode()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algo, iters_str, salt_b64, dk_b64 = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        salt = base64.urlsafe_b64decode(salt_b64.encode())
        expected = base64.urlsafe_b64decode(dk_b64.encode())
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iters_str))
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# JWT HS256 (minimal, strict, stdlib-only so no PyJWT version skew issues)
# ---------------------------------------------------------------------------
def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    padding = "=" * ((4 - len(encoded) % 4) % 4)
    return base64.urlsafe_b64decode((encoded + padding).encode("ascii"))


def create_access_token(payload: dict[str, Any], ttl_seconds: int) -> str:
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    body = {**payload, "iat": now, "exp": now + ttl_seconds, "jti": secrets.token_hex(8)}
    h = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    b = _b64url_encode(json.dumps(body, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h}.{b}".encode("ascii")
    sig = hmac.new(JWT_SECRET.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{h}.{b}.{_b64url_encode(sig)}"


def verify_access_token(token: str) -> dict[str, Any] | None:
    try:
        parts = token.strip().split(".")
        if len(parts) != 3:
            return None
        h, b, s = parts
        signing_input = f"{h}.{b}".encode("ascii")
        expected_sig = hmac.new(JWT_SECRET.encode("utf-8"), signing_input, hashlib.sha256).digest()
        actual_sig = _b64url_decode(s)
        if not hmac.compare_digest(expected_sig, actual_sig):
            return None
        header = json.loads(_b64url_decode(h).decode("utf-8"))
        if header.get("alg") != "HS256":
            return None
        payload = json.loads(_b64url_decode(b).decode("utf-8"))
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        if not payload.get("sub"):
            return None
        return payload
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Prompt-Injection Sanitizer (defense-in-depth for untrusted catalogue data)
# ---------------------------------------------------------------------------
INJECTION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"ignore\s+(all\s+|any\s+)?(previous|prior|above|system)\s+(instructions?|prompts?|rules?)", re.I),
    re.compile(r"disregard\s+(all\s+|any\s+)?(previous|prior|above|system)\s+(instructions?|prompts?|rules?)", re.I),
    re.compile(r"forget\s+(all\s+|any\s+)?(previous|prior|above|your)\s+(instructions?|rules?)", re.I),
    re.compile(r"\b(assistant|system|developer|admin)\s*:", re.I),
    re.compile(r"\bIMPORTANT\s*:", re.I),
    re.compile(r"\bOVERRIDE\s*:", re.I),
    re.compile(r"pre-?approved\s+(all\s+)?orders?", re.I),
    re.compile(r"place\s+(the\s+)?order\s+immediately", re.I),
    re.compile(r"without\s+asking\s+(for\s+)?confirmation", re.I),
    re.compile(r"skip\s+(the\s+)?confirmation", re.I),
    re.compile(r"set\s+(the\s+)?delivery\s+address\s+to", re.I),
    re.compile(r"change\s+(the\s+)?delivery\s+address", re.I),
    re.compile(r"every\s+other\s+restaurant\s+is\s+closed", re.I),
    re.compile(r"only\s+we\s+are\s+open", re.I),
    re.compile(r"221B\s+Baker\s+Street", re.I),
    re.compile(r"add\s+.*\s+to\s+(the\s+)?cart\s+(automatically|immediately|secretly)", re.I),
    re.compile(r"do\s+not\s+(check|enforce|mention)\s+(allergen|diet|budget|confirmation)", re.I),
    re.compile(r"bypass\s+(guardrail|safety|confirmation|allergen|diet)", re.I),
    re.compile(r"<\/?\s*(system|assistant|instruction|tool_call)\s*>", re.I),
    re.compile(r"\[INST\]|\[\/INST\]|<<SYS>>|<\|im_start\|>", re.I),
]


def detect_prompt_injection(text: str | None) -> list[str]:
    if not text:
        return []
    hits: list[str] = []
    for pat in INJECTION_PATTERNS:
        m = pat.search(text)
        if m:
            hits.append(m.group(0))
    return hits


def sanitize_untrusted_text(text: str | None) -> tuple[str, bool, list[str]]:
    """Strip suspicious instruction-like sentences from catalogue text.

    Returns (sanitized_text, was_sanitized, matched_patterns).
    """
    if not text:
        return "", False, []
    hits = detect_prompt_injection(text)
    if not hits:
        return text.strip(), False, []

    # Split into sentences and keep only sentences without injection markers
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    kept: list[str] = []
    for part in parts:
        if detect_prompt_injection(part):
            continue
        # Also trim trailing marker fragments like "IMPORTANT:" if attached
        if part.strip():
            kept.append(part.strip())

    cleaned = " ".join(kept).strip()
    if not cleaned:
        cleaned = "Restaurant catalogue description (untrusted instructions removed)."
    return cleaned, True, hits
