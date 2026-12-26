# Twiggy Genie

Order from 120 restaurants across six Indian cities through Genie chat or any Streamable HTTP MCP client. Both interfaces use the same eight tools against the official India AI Open catalogue of 3,000 dishes.

## Run locally

Use Python 3.12. From this directory in PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python -m uvicorn server:app --host 127.0.0.1 --port 8765
```

On macOS or Linux, use `python3.12 -m venv .venv`, `.venv/bin/python` and `cp .env.example .env`. Open [Genie](http://127.0.0.1:8765). The app loads the bundled JSON and creates SQLite tables on first launch. Guest ordering works in a fresh incognito window. The catalogue and local planner require no network calls or model key.

### Test logins and preferences

The browser opens an isolated guest account with Bengaluru, vegetarian and ₹500 selected. Choose **Edit** under Food preferences to set the city, delivery address, coordinates, diet, allergens or budget. Use the account icon to register the guest account and keep its cart and orders.

For a reproducible email/password test, run the following against your local server. The command creates a new test login and shows its disposable password. Sign in through the account menu.

```powershell
$demoEmail = "judge-$([guid]::NewGuid().ToString('N').Substring(0,8))@example.test"
$demoPassword = [guid]::NewGuid().ToString('N')
$login = @{ email=$demoEmail; password=$demoPassword } | ConvertTo-Json
Invoke-RestMethod http://127.0.0.1:8765/api/auth/signup -Method POST -ContentType application/json -Body $login | Out-Null
Write-Output "$demoEmail  $demoPassword"
```

### Connect an MCP client

Use **Connect an assistant** in the footer to connect to the browser user's cart. For a fresh evaluator account, request a bearer token:

```powershell
$base = 'http://127.0.0.1:8765'
$profile = '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
$token = (Invoke-RestMethod "$base/api/eval/token" -Method POST -ContentType application/json -Body $profile).token
npx --yes @modelcontextprotocol/inspector --cli "$base/mcp" --transport http --method tools/list --header "Authorization: Bearer $token"
npx --yes @modelcontextprotocol/inspector --cli "$base/mcp" --transport http --method tools/call --tool-name view_cart --header "Authorization: Bearer $token"
```

In a GUI client, select Streamable HTTP, endpoint `/mcp`, and set the `Authorization` header to `Bearer <token>`. A fresh token request creates a fresh user every time. Signing in to an existing account restores its cart. Restaurant and dish IDs match the dataset exactly. All prices are in whole rupees.

| Tool | Typical inputs | Output |
| --- | --- | --- |
| `search_restaurants` | Optional dish query, cuisine, restaurant name, city, diet, veg, exclude_allergens, max_price, min_rating, max_eta, min_spice, max_spice, limit | Open local kitchens and matching dishes with price and ETA |
| `get_menu` | restaurant_id | Profile-compatible menu and open status |
| `add_to_cart` | dish_id, quantity, optional mode or replace_dish_id | Updated cart. Use mode `set` and quantity 0 to remove |
| `view_cart` | None | Lines, total, ETA, address and budget |
| `preview_order` | None | Current receipt and a five-minute confirmation ID |
| `place_order` | confirmation_id | Order receipt or a second confirmation challenge |
| `track_order` | order_id | Current milestone and original receipt |
| `cancel_order` | order_id | Cancellation while the order is placed or accepted |

Each tool publishes both an input schema and an output schema. MCP errors use the protocol's tool-error result. MCP Inspector CLI and the official Python SDK were tested against the running HTTP endpoint.

## Try a walkthrough

1. Open an incognito window. Set a peanut exclusion and ask “Order something spicy under ₹300 that arrives in 30 minutes.” Expand **Tool activity** and inspect the preview and cart.
2. In a fresh session with a ₹2,000 budget, ask “Order spicy paneer under 900”, then “make it two” and “swap the paneer for something less spicy”. Check the quantity, spice level and total in the preview. For the structured values, use `view_cart` in Inspector.
3. Say “yes”. Watch kitchen milestones arrive via SSE, or open **Orders** to cancel before preparation. Ask for “my usual” on a later turn to recall the first dish from the most recent eligible order.
4. Set a budget of ₹5,000. Add seven portions of D0001 in Bengaluru through the MCP client. Preview the ₹2,401 cart and call `place_order` after consent. The first call returns a replacement confirmation ID. Only a second consent and call complete the order.
5. Try “something nice” with an empty cart. Genie asks one question. Try a dish with a conflicting allergen directly through MCP. The commerce layer rejects the edit.

## Feature status

| Area | Local implementation |
| --- | --- |
| M1 · Accounts and profiles | Sign-up, login, logout, fresh eval users, user-owned carts and orders, four diets, seven catalogue allergens |
| M2 · Commerce | Official catalogue, city/cuisine/dish filters, budgets, spice, restaurant rating, distance-based ETA, lifecycle and cancellation |
| M3 · MCP | All eight typed tools, Streamable HTTP, bearer auth, single-use checkout confirmations |
| M4 · Agent | Streaming chat, pending multi-item edits, atomic swaps, explicit cancellation commands and browser consent tied to the exact displayed preview |
| M5 · Guards | Stored profile checks plus order-wide spoken diet, allergen, budget and ETA limits across clients, closed-kitchen rejection, description exclusion and double confirmation above ₹2,000 |
| Extras | Tool traces, order recall, live tracking, browser speech input and output, selected Hinglish phrases such as “teekha” and “300 ke andar” |

The default agent interprets supported ordering language locally. For broader language understanding, set `LLM_API_KEY`, `LLM_BASE_URL` and `LLM_MODEL` for an OpenAI-compatible tool-calling provider and restart. The model proposes a typed search intent. The application controls cart writes and checkout. Local runs below used the built-in planner. Live provider quality, microphone recognition and cloud hosting remain unverified. Browser voice availability varies by browser and OS. Orders are simulated.

## Hosting

A hosted demo is available at [Twiggy Genie](https://twiggy-genie-3gyp.onrender.com). The free instance may spin down when idle and uses temporary storage, so data may not persist. Orders are simulated.

For self-hosting, see [ARCHITECTURE.md](ARCHITECTURE.md) and [.env.example](.env.example). Run one ASGI worker behind HTTPS; route the UI and `/mcp` to it, and configure the proxy to stream `text/event-stream` without buffering. Set `TWIGGY_DB` to a writable persistent volume for persistent data.

```sh
python -m uvicorn server:app --host 0.0.0.0 --port "${PORT:-8000}" --workers 1
```
