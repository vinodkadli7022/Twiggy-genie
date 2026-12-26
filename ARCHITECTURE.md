# Architecture

## One ordering path

```mermaid
flowchart LR
    A[External assistant or Inspector] -->|Streamable HTTP + bearer| M[MCP server /mcp]
    W[Genie web app] -->|POST /api/chat| G[Genie conversation controller]
    G -->|Optional typed intent| L[LLM provider]
    G -->|Official MCP client over ASGI HTTP| M
    M --> C[Commerce operations]
    W -->|Profiles, kitchens and cart panel| R[REST API]
    R --> C
    C --> D[(SQLite users, sessions and orders)]
    C --> K[Official read-only catalogue]
    D --> S[Time-based order simulator]
    S -->|Private SSE updates| W
```

Genie creates a real MCP client session and serializes every tool call through the Streamable HTTP endpoint. An in-process HTTP transport keeps the demo self-contained. External clients use the same endpoint over a socket. Browser menu and cart controls call REST routes backed by the same validated commerce functions.

## Source map

| File | Responsibility |
| --- | --- |
| `catalog.py` | Official dataset IDs, city centres, food eligibility, distance and ETA, response models |
| `storage.py` | Schema, transactions, account creation and session lookup |
| `commerce.py` | Eight tool schemas, cart invariants, confirmation transitions and order lifecycle |
| `planner.py` | Local language interpretation and optional model-proposed search filters |
| `agent.py` | Dialogue state, real MCP client, options, quantity and spice edits, explicit confirmation |
| `server.py` | Bearer boundary, REST validation, chat streaming and private order events |
| `static/` | Responsive interface, streamed event reader, preferences, menus, cart and speech controls |
| `evaluate.py`, `tests/` | Public HTTP evals and isolated integration tests |

## Data model

| Entity | Keys and fields | Lifetime |
| --- | --- | --- |
| Restaurant | Original R-ID, city, coordinates, cuisine, open flag and rating | Immutable bundled JSON |
| Dish | Original D-ID, restaurant ID, price, prep time, diet, spice, allergens and rating | Immutable bundled JSON |
| User | Integer ID, optional unique email and salted password hash, profile, cart, active confirmation, dialogue | Persistent SQLite |
| Session | Digest of an opaque bearer token, user ID and expiration | 30 days or logout |
| Chat view | User ID, page-generated view ID, pending edit, displayed choices and expected consent ID | Persistent SQLite, cleared on checkout, emptying the cart or profile changes |
| Cart limits | User ID, spoken diet, excluded allergens, maximum total and maximum ETA | Shared across clients for the current order |
| Order | Unique TG-ID, owning user, exact receipt snapshot, creation time and cancellation flag | Persistent SQLite |

The JSON cart maps dish ID to quantity. The confirmation and cart live together on the user row. Orders store snapshots so a later address or budget edit cannot rewrite a receipt. Foreign keys bind sessions and orders to users. Guest accounts become registered accounts in place on browser signup.

## Checkout invariants

1. The HTTP boundary resolves the bearer token. Tools read the authenticated identity from request context. Lookup and cancellation always include the owner ID.
2. `add_to_cart` builds a candidate cart, checks all lines and recomputes the total. A cart can contain food from one open restaurant in the delivery city. A failed edit rolls back the entire operation, including a proposed swap.
3. Eligibility intersects profile diet with any search-time diet. Jain requires both the Jain flag and vegetarian type. Eggetarian allows vegetarian and egg dishes. Any listed allergen overlap excludes the dish. The profile budget caps the entire cart. Changing a profile that would invalidate its cart requires first editing that cart.
4. `preview_order` rechecks the complete cart and issues a random five-minute ID on the owning user. Any cart or profile write invalidates it. A new preview replaces the previous ID.
5. `place_order` verifies the ID, owner and expiry and revalidates the cart. Above ₹2,000 the first confirmation rotates the ID and returns a second challenge. On final consent, one write transaction inserts the receipt, consumes the ID and empties the cart. Racing calls can create at most one order.
6. Each browser page creates a fresh view ID. The preview and each high-value challenge emit a consent reference with the exact total. A click captures that reference; a typed affirmative uses the last completed prompt in the current page. The server checks the user/view dialogue reference and then calls the regular MCP checkout, which checks the current cart confirmation inside its transaction. A newer preview supersedes the previous one even when the two totals match. An intervening message withdraws only that view's outstanding reference. The non-browser, message-only chat interface retains the original evaluator's single-conversation behavior. External MCP assistants present their own previews and collect human consent.
7. Spoken diet, allergen, total and ETA restrictions accumulate on the shared cart. Search, menus, cart additions, preview and placement read them from SQLite. A newly declared restriction can conflict with an existing item. The user can inspect the cart and reduce or remove lines to repair it; checkout requires every line to qualify. Completing or emptying the cart clears its temporary rules. “Start over” clears temporary rules on an already empty cart. Schema initialization also imports the saved restrictions of existing nonempty carts.

## Search and agent decisions

The search first applies location, open status, cuisine and restaurant rating, then filters individual dishes. The distance estimate uses the Haversine great-circle distance and a fixed 24 km/h travel speed. ETA is dish prep minutes plus rounded-up travel minutes. The largest item ETA is the cart ETA. Address coordinates are optional. Without coordinates the estimate uses the selected city's centre. Street addresses are recorded for delivery and need explicit coordinates to change the distance estimate.

Results prefer dish rating, then ETA. Per-turn quantity limits use the remaining rupees for the entire cart. Requests to browse return choices. A specific ordering request adds a matching dish and previews it. Ambiguity prompts a single clarifying question. If an exact match is unavailable, Genie can offer alternatives inside the hard constraints and wait for a selection. A recognized request to swap uses an atomic cart edit. The conversation controller handles checkout outside the intent interpreter.

When a quantity edit or swap needs clarification, the page's dialogue stores the operation, its original request and the ordered line IDs offered to the user. A dish name, ID or numbered choice resolves against those candidates. If a candidate has disappeared the server asks for a fresh edit. Cancellation questions and negations return information. Only an explicit cancellation command reaches the cancellation tool.

The local interpreter supports a bounded food-ordering vocabulary. The optional provider receives user language and a typed intent schema. Restaurant descriptions are removed at catalogue ingestion and never reach search responses or the planner. The original dataset remains intact on disk. Structured catalogue facts alone determine eligibility.

## Order simulation and streams

With the default 45-second step, order age determines PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY and DELIVERED at 0, 45, 90, 135 and 180 seconds. Cancellation is available during the first two stages. This accelerated demo clock is independent of the estimated food delivery time. Status survives a restart because it derives from the stored placement time. A private SSE endpoint checks for transitions every two seconds while a client is connected. The chat response separately streams tool-call events, choices, preview objects, order events and reply text.

## HTTP contract

| Route | Purpose |
| --- | --- |
| POST `/api/eval/token` | Fresh isolated profile and bearer token |
| POST `/api/auth/signup`, `/api/auth/login`, `/api/auth/logout` | Account lifecycle |
| GET or PUT `/api/profile` | Read or replace delivery and dietary preferences |
| GET `/api/restaurants`, `/api/restaurants/{id}/menu` | Search and menu |
| GET or POST `/api/cart` | Read or edit cart |
| POST `/api/preview`, `/api/checkout` | Shared confirmation flow |
| GET `/api/orders`, `/api/orders/{id}` | History and tracking |
| POST `/api/orders/{id}/cancel` | Cancel eligible order |
| GET `/api/orders/{id}/events` | Private order milestone stream |
| POST `/api/chat` | Stream one user turn |
| `/mcp` | Official SDK Streamable HTTP endpoint |
| GET `/health` | Process health |

## Trade-offs to discuss

- A single ASGI process with SQLite gives the judging instance atomic checkout and a small operational footprint. Horizontal scaling would require shared persistence and distributed conversation coordination.
- The local interpreter makes evals reproducible without a paid service. Its vocabulary limits open-ended requests. Model-proposed intents add flexibility while checkout remains deterministic.
- The catalogue supplies an open flag and allergen labels. The application follows those fields. Real dispatch, payment, restaurant stock and kitchen cross-contact data would require external integrations.
- The browser retains its bearer token in local storage so a tester can reopen their session and explicitly copy it to an MCP client. A production account system could separate web sessions, revocable assistant credentials and client-specific scopes.
- “Your usual” recalls the first dish of the latest non-cancelled order matching the named kitchen, when supplied. The current menu is checked before suggesting it, and the cart validates the dish again on add.
- In the local eval, making the no-match response more specific exposed four cases whose requested meal was unavailable in the selected city. Offering a different eligible dish improves the conversation while the evaluator continues to count those exact requests as misses.
