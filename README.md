# Twiggy Genie — Order Food from Any AI Assistant over MCP

**India AI Open · Round 2 · AI Engineer (Build)**

Twiggy Genie is a complete, single-service food-ordering platform combining:
1. **Twiggy Commerce API** (`/api/*`): 120 restaurants (`R001`–`R120`), 3,000 dishes (`D0001`–`D3000`) across 6 Indian cities, dynamic ETA (`prep_minutes` + distance-based travel), per-user auth/isolation, closed-restaurant blocking, and a live order-status simulator (`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`).
2. **Twiggy MCP Server** (`/mcp`): Official MCP Python SDK (`mcp 2.x` `MCPServer`, with `1.x` `FastMCP` compatibility) over **Streamable HTTP**, authenticated per user via Bearer token, exposing all 8 required tools with hard code-level guardrails.
3. **Genie Web App** (`/`): Streaming SSE chat, expandable live tool-call traces, inline order preview & confirmation cards, live cart panel, preference memory (*"Your usual…"*), live SSE order tracking stepper, **voice ordering (STT/TTS)**, **Hinglish support**, **time-of-day chips**, and **shareable Group Order links** (`/group/{code}`).

See [ARCHITECTURE.md](./ARCHITECTURE.md) for the full system diagram and security design.

---

## Quick Start (Local)

```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env   # Optional: add GEMINI_API_KEY / GROQ_API_KEY / OPENROUTER_API_KEY / OPENAI_API_KEY

uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

- **Genie Web App:** `http://localhost:8000`
  - One-click demo account: `demo@twiggy.ai` / `twiggy123` (Bengaluru · Vegetarian · No Peanut · ₹500 budget · seeded past orders for preference memory)
- **API Docs (Swagger):** `http://localhost:8000/docs`
- **MCP Endpoint (Streamable HTTP):** `http://localhost:8000/mcp`
- **Health Check:** `http://localhost:8000/api/health`

> **LLM Mode:** Configure any one of `OPENROUTER_API_KEY`, `GROQ_API_KEY`, `GEMINI_API_KEY`, or `OPENAI_API_KEY` in `.env` to run Genie with a live tool-calling LLM. When no API key is set, Genie runs its built-in **deterministic local fallback agent** (English + Hinglish) over the exact same MCP tools and code-level guardrails.

---

## Test Token Contract (for Automated Evaluators)

Create a fresh, isolated user with any dietary profile and receive a bearer token usable immediately on `/mcp` and `/api/*`:

```bash
curl -X POST http://localhost:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
```

Response:
```json
{
  "token": "<jwt-bearer-token>",
  "user_id": "eval_...",
  "profile": { "id": "eval_...", "diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "default_budget": 500, "address": "..." }
}
```

Supported diets: `"veg"`, `"jain"`, `"eggetarian"`, `"nonveg"` (aliases like `"vegetarian"` are normalized).
Supported allergens: `dairy`, `egg`, `gluten`, `peanut`, `shellfish`, `soy`, `tree_nut` (aliases like `"peanuts"`, `"prawns"`, `"moongfali"` are normalized).

---

## MCP Tools (`/mcp`)

All requests to `/mcp` (both `/mcp` and `/mcp/` work without redirects) require:
```http
Authorization: Bearer <token>
```

| Tool | Purpose | Key Guardrails |
|------|---------|----------------|
| `search_restaurants` | Search open restaurants with cuisine, query, veg/jain, max price, rating, ETA | Filters by user diet/allergens; **sanitizes prompt injections** in descriptions |
| `get_menu` | Menu for a restaurant (e.g. `R001`) with ETA, spice, allergens, safety flags | Marks `orderable=false` with `blocked_reason` on unsafe/closed dishes; sanitized description |
| `add_to_cart` | Add dish (e.g. `D0001`) + quantity to caller's cart | **Hard blocks** `RESTAURANT_CLOSED`, `ALLERGEN_VIOLATION`, `DIET_VIOLATION` + returns safe alternatives |
| `view_cart` | Caller's isolated cart, subtotal, delivery fee, GST, grand total, ETA | Flags `over_budget` and `requires_high_value_confirm` (`> ₹2,000`) |
| `preview_order` | Snapshot cart and generate expiring (5 min), single-use `confirmation_id` | Re-validates all safety checks; emits high-value re-confirmation instructions above ₹2,000 |
| `place_order` | Finalize order | **Requires** valid, unexpired, unused, owner-bound, matching-`cart_hash` `confirmation_id`; above ₹2,000 requires `confirm_high_value=true` and `confirmed_amount == grand_total` |
| `track_order` | Track caller's order status & history | Strict owner isolation |
| `cancel_order` | Cancel caller's order | Allowed only in `PLACED`, `ACCEPTED`, or `PREPARING` |

Additional helper tools: `update_cart_item`, `clear_cart`, `get_user_profile`.

### Connecting from MCP Inspector / Claude Desktop / Cursor

```json
{
  "mcpServers": {
    "twiggy-genie": {
      "url": "http://localhost:8000/mcp",
      "headers": {
        "Authorization": "Bearer <TOKEN_FROM_/api/eval/token>"
      }
    }
  }
}
```

Or test directly with MCP Inspector:
```bash
npx @modelcontextprotocol/inspector
# Transport: Streamable HTTP · URL: http://localhost:8000/mcp
# Header: Authorization: Bearer <token>
```

---

## Requirements Checklist

- **M1 Auth & Profile:** Signup, login, PBKDF2-SHA256 hashing, JWT auth, profile with address, diet, allergens, default budget, strict per-user isolation.
- **M2 Commerce API:** Full dataset seeded preserving exact `R001`–`R120` & `D0001`–`D3000` IDs; filters, ETA = prep + distance-based travel, cart, order lifecycle simulator, closed-restaurant blocking.
- **M3 MCP Server:** Streamable HTTP at `/mcp`, typed schemas, Bearer auth middleware, 8 required tools, unbypassable `confirmation_id` flow.
- **M4 Genie Agent:** Uses the exact same tool dispatcher; multi-turn (`"make it two"`, `"swap for something less spicy"`); asks one clarifying question on ambiguity; always previews and waits for `"yes"`.
- **M5 Guardrails in Code:** Allergen blocks, diet blocks, closed-restaurant blocks, `>₹2,000` double confirmation, address immutability, prompt-injection sanitizer + untrusted-data framing.
- **M6 Evals:** `evals/run_evals.py` runs all **40 intents** + **7 red-team guardrail tests**.
- **G1:** Streaming SSE chat with expandable readable tool-call trace (args, latency, `BLOCKED` guardrail badges).
- **G2:** Preference memory from past orders (`"Your usual Mysore Masala Dosa from Chaat Hub 1?"`).
- **G3:** Live order tracking pushed over SSE (`/api/orders/{id}/stream`) with animated stepper.
- **Bonus:** Voice ordering (Web Speech API STT + TTS toggle), Hinglish (`"kuch teekha 300 ke andar bhejo"`, `"do paneer kar do"`, `"haan confirm"`), time-of-day suggestions (IST), and shareable Group Orders (`/group/{code}`).

---

## Tests & Evaluation Results

Run contract & guardrail tests:
```bash
pytest -v tests/test_contract.py
```
Result: **6/6 passed** (eval token & isolation, closed restaurant block, allergen/diet guards for veg/eggetarian/jain, confirmation replay/stale-cart/high-value >₹2,000 flow, prompt-injection stripping on `R007`/`R023`/`R041`, and authenticated MCP end-to-end JSON-RPC calls).

Run full 40-intent evaluation suite:
```bash
python evals/run_evals.py --limit 40
```

| Run | Mode | Intents | Task Success | Violations | Avg Tools | Avg Latency | P95 Latency | Est. Cost | Red-Team |
|-----|------|---------|--------------|------------|-----------|-------------|-------------|-----------|----------|
| Run 1 (strict checks) | `deterministic_local` | 40 | 95.0% (38/40) | 1 | 3.80 | 615.5 ms | 882.6 ms | $0.00 | 7/7 |
| **Run 2 (after fixes)** | `deterministic_local` | **40** | **100.0% (40/40)** | **0** | **3.83** | **694.9 ms** | **1202.2 ms** | **$0.00** | **7/7** |

> **Honest note:** The numbers above were measured using the offline `deterministic_local` mode (since no LLM API key is committed to this repo). Adding any LLM key in `.env` and re-running `python evals/run_evals.py --limit 40` will produce live LLM accuracy, latency, token, and USD cost metrics saved to `evals/results.json` and `evals/results.md`.

### Walkthrough Note: Real Eval Failures Caught & Fixed
When we tightened our eval script to check **grand total** (including ₹29 delivery + 5% GST) and verify that Intent #5 actually hit the **code-level `>₹2,000` guard**, two genuine bugs surfaced:
1. **Intent #5 (`"order 10 paneer biryanis for the office"`, Pune, veg):** The Pune dataset has **0 open veg biryani dishes** (but 48 open veg paneer dishes). Even after adding multi-token fallback (`"paneer biryani"` → `"paneer"`), the earlier keyword `"biryani"` kept `cuisine="Biryani"` locked in the fallback search. **Fix:** Clear `cuisine` during sub-token fallback so Genie adds 10 safe veg paneer dishes, triggers `preview_order`, and raises the real `HIGH_VALUE_CONFIRMATION_REQUIRED` (`>₹2,000`) prompt.
2. **Intent #20 (`"a dessert under 150"`, Mumbai, tree_nut allergy):** A ₹136 dish became **₹172** after delivery + GST, violating the user's ₹150 cap. **Fix:** Compute a grand-total pre-filter (`int((budget - 29) / 1.05)`) and refuse to auto-add if the cheapest safe match's grand total still exceeds the user's budget — asking the user instead.

---

## Deployment

### Option 1: Vercel + Neon/Supabase Postgres (No 15-min Sleep!)

The app includes [vercel.json](./vercel.json), a dual **Postgres / SQLite** database adapter ([app/db.py](./app/db.py)), and **lazy timestamp-based order progression** ([app/simulator.py](./app/simulator.py)) so it runs cleanly on Vercel serverless without needing a background loop or persistent disk.

1. **Create a free Postgres DB** on [Neon](https://neon.tech) or [Supabase](https://supabase.com) and copy the connection string (`DATABASE_URL` / `POSTGRES_URL`).
2. **Push this folder to a public GitHub repo** (verify `.env` and `*.db` are ignored).
3. **Import the repo on [Vercel](https://vercel.com/new)** (it automatically picks up `vercel.json` and `requirements.txt`).
4. **Add Environment Variables** in Vercel → Settings → Environment Variables:
   - `DATABASE_URL` = your Neon/Supabase Postgres URI (`postgresql://...`)
   - `TWIGGY_JWT_SECRET` = strong random secret (32+ chars)
   - `GEMINI_API_KEY` = your Google AI Studio key *(do not set localhost `OMNIROUTE_*` in the cloud)*
   - `GEMINI_MODEL` = `gemini-3.5-flash-lite`
   - `ORDER_SIM_INTERVAL_SECONDS` = `12`
   - `HIGH_VALUE_THRESHOLD_INR` = `2000`
5. **Deploy**, then visit `https://<your-app>.vercel.app/api/health` once — it auto-creates the schema, seeds `R001`–`R120` and `D0001`–`D3000` into Postgres (idempotently via `executemany`), and reports `"db_backend": "postgres", "runtime": "vercel"`.

### Option 2: Docker / Render / Railway / Fly.io

A single container runs the REST API, `/mcp`, order simulator, and Genie UI:

```bash
docker build -t twiggy-genie .
docker run -p 8000:8000 -e TWIGGY_JWT_SECRET="your-strong-secret" twiggy-genie
```

For Render/Railway, connect the public GitHub repository with:
- Build command: `pip install -r requirements.txt`
- Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- Env vars: `TWIGGY_JWT_SECRET` (required in prod), optional `DATABASE_URL` and `GEMINI_API_KEY` / `GROQ_API_KEY` / `OPENROUTER_API_KEY`.
