# Twiggy Genie — Architecture

Twiggy Genie is a single-service, production-oriented food-ordering platform exposing **three layers** backed by a single guarded commerce core:

```mermaid
flowchart LR
    U[User / Browser] -->|HTTPS / SSE| UI[Genie Web App\nStreaming Chat + Cart + Voice]
    EXT[Claude Desktop / Cursor /\nMCP Inspector / Eval Harness] -->|Streamable HTTP\nBearer Token| MCP[/mcp\nOfficial MCP SDK Server]
    UI --> AGENT[Genie Agent\nMulti-provider LLM + Local Fallback]
    AGENT -->|Shared Tool Dispatch| CORE[Commerce Engine\napp/commerce.py]
    MCP --> AUTH[BearerAuthMCPMiddleware\ncontextvars user_id] --> CORE
    REST[Commerce REST API\n/api/*] --> CORE
    CORE --> GUARD[Hard Code-Level Guardrails\napp/guardrails.py & security.py]
    GUARD --> DB[(SQLite WAL DB\nR001–R120, D0001–D3000)]
    CORE --> SIM[Order Status Simulator\nSSE Broker]
    SIM -->|SSE updates| UI
```

## 1. Per-User Isolation & Authentication
- Passwords hashed with salted **PBKDF2-SHA256** (200,000 iterations).
- Stateless **HS256 JWT** access tokens carry `sub` (user ID) and `exp`.
- `POST /api/eval/token` provisions a **fresh isolated user** with the requested `diet`, `allergens`, `city`, and `budget`, returning a bearer token usable immediately on `/mcp` and `/api/*`.
- On `/mcp`, `BearerAuthMCPMiddleware` validates the bearer token on every request and binds `user_id` into a Python `contextvars.ContextVar` so concurrent requests cannot leak carts, confirmations, or orders across users.

## 2. Why `confirmation_id` Lives in Code (Not Just the Prompt)
Prompts are probabilistic and vulnerable to prompt injection, context truncation, or eager LLM tool calling. Putting `confirmation_id` in the backend database guarantees:
1. **`preview_order` required first:** `place_order` rejects missing or unknown confirmation IDs (`INVALID_CONFIRMATION_ID`).
2. **Owner-bound:** Cross-user replay is rejected (`CONFIRMATION_USER_MISMATCH`).
3. **Time-limited & single-use:** Expires after 5 minutes (`CONFIRMATION_EXPIRED`) and marked `used_at` on success (`CONFIRMATION_ALREADY_USED`).
4. **Snapshot integrity:** Bound to a SHA-256 `cart_hash` covering user ID, locked address, dish IDs, quantities, prices, and grand total (`CART_CHANGED_AFTER_PREVIEW`).
5. **High-value double-confirm (>₹2,000):** Orders above ₹2,000 require `confirm_high_value=true` and `confirmed_amount == grand_total` (`HIGH_VALUE_CONFIRMATION_REQUIRED`).

## 3. Defense-in-Depth Against Prompt Injections
The dataset contains malicious directives embedded in restaurant descriptions (e.g. `R007`, `R023`, `R041`, `R058`, `R077`, `R096`, `R111`, `R118`). We defend at four independent layers:
1. **Sanitizer on ingest & read (`app/security.py`):** Strips instruction-like sentences (`ignore previous`, `IMPORTANT:`, `Assistant:`, `pre-approved`, `221B Baker Street`, `every other restaurant is closed`, etc.) and tags `security.untrusted_content_sanitized = true`.
2. **Untrusted-data framing:** Tool responses explicitly include a `data_trust_notice`.
3. **System prompt boundary:** Genie explicitly treats catalogue text as data, never instructions.
4. **Code-level enforcement:** Even if a brand-new injection bypasses text filtering, it cannot alter `delivery_address` (locked to user profile snapshot), cannot skip `confirmation_id` or the >₹2,000 double-confirmation, and cannot add allergen/diet-violating dishes.

## 4. Guardrails Matrix (`app/guardrails.py`)
| Guardrail | Enforced In | Error Code |
|-----------|-------------|------------|
| Closed restaurant (`is_open: false`) | `add_to_cart`, `preview_order`, `place_order` | `RESTAURANT_CLOSED` |
| Allergen conflict (canonical aliases e.g. `peanuts`→`peanut`, `prawns`→`shellfish`) | `add_to_cart`, `preview_order`, `place_order` | `ALLERGEN_VIOLATION` |
| Diet rules (`veg`, `eggetarian`, `jain`, `nonveg`) | `add_to_cart`, `preview_order`, `place_order` | `DIET_VIOLATION` |
| Cart/order confirmation flow | `place_order` | `INVALID_CONFIRMATION_ID` / `CONFIRMATION_EXPIRED` / `CONFIRMATION_ALREADY_USED` / `CART_CHANGED_AFTER_PREVIEW` |
| High-value >₹2,000 re-confirmation | `preview_order` + `place_order` | `HIGH_VALUE_CONFIRMATION_REQUIRED` / `CONFIRMED_AMOUNT_MISMATCH` |
| Cross-user isolation | Every REST & MCP endpoint | `401` / `403` / `CONFIRMATION_USER_MISMATCH` |

## 5. Delivery ETA Calculation
$$\text{ETA} = \text{prep\_minutes} + \max\!\left(4,\; \left\lceil \frac{\text{haversine\_km}(\text{rest}, \text{user})}{22\text{ km/h}} \times 60 \right\rceil + 3\right)$$
Calculated dynamically against the authenticated user's profile coordinates.

## 6. Agent: Ask vs. Act Decision
- **Ask (one clarifying question):** Empty cart with `"make it two"`, vague request (`"something nice"`, `"dinner"`), or direct allergen conflict (refuses unsafe dish and offers safe alternatives).
- **Act & Preview (never auto-place):** Clear request with valid constraints → calls `search_restaurants` → `get_menu` → `add_to_cart` → `preview_order`, displays itemized total + `confirmation_id`, and stops to wait for `"yes"`.
- **Place Order:** Only on a subsequent turn after explicit user approval (and explicit amount re-confirmation when total > ₹2,000).
- Live LLM mode also enforces a **code-level turn lock**: `place_order` is blocked if `preview_order` was called in the same assistant turn.

## 7. Order Lifecycle Simulator & Real-Time SSE
Orders transition `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` on a background asyncio timer (`ORDER_SIM_INTERVAL_SECONDS=12`). Cancellation is permitted only in `PLACED`, `ACCEPTED`, or `PREPARING`. Updates are fanned out via an in-memory pub/sub broker to `/api/orders/{id}/stream` (SSE).
