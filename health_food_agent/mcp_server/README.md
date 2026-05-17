# Health MCP Server

MCP tools used by the Health Food Agent (`get_calories`, `get_recipe`, `manage_steps`). Implemented in `mcp_health_server.py`.

## Recent robustness updates

### 1. Structured tool responses

Tools return **Pydantic models** (JSON) instead of plain strings. Agents can read `status` and `message` without parsing free text.

| Tool | Model | `status` values |
|------|--------|-----------------|
| `get_calories` | `CalorieResult` | `ok`, `not_found`, `no_nutrition`, `error` |
| `get_recipe` | `RecipeResult` | `ok`, `not_found`, `error` |
| `manage_steps` | `StepsResult` | `ok`, `invalid_input`, `error` |

`get_calories` also returns up to three `matches` (each with `product_name`, `kcal_per_100g`, `confidence`). Use kcal values only when `status` is `"ok"`.

### 2. Hardened HTTP

- Shared `requests.Session` with a consistent `User-Agent`
- `raise_for_status()` before parsing JSON
- Retries (3 attempts, exponential backoff) on timeouts, connection errors, and 5xx responses

### 3. Smarter calorie matching

- Normalizes queries (e.g. `"How many calories in paneer?"` → `"paneer"`)
- Scores Open Food Facts products by name similarity to the query
- Converts kJ to kcal when only energy in kJ is available (`kcal = kJ / 4.184`)
- Returns the **top 3** ranked matches; `product_name` and `kcal_per_100g` are the best match

## Quick test

From the repo root with the venv active:

```bash
python -c "from health_food_agent.mcp_server.mcp_health_server import get_calories; r = get_calories('rice'); print(r.model_dump())"
```

Or use **ADK Dev UI** (`adk web` → `health_food_agent`) and ask: *How many calories in rice?*

## Files

- `mcp_health_server.py` — MCP server and tool logic
- `../calorie_agent/agent.py` — updated to respect `status` and structured calorie results
