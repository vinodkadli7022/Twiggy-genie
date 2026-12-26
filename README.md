# Twiggy Genie

Twiggy Genie is a food-ordering project for the India AI Open. This release exposes the commerce API and eight authenticated MCP tools over Streamable HTTP. The catalogue contains the organizers' 120 restaurants and 3,000 dishes across six cities.

## Run the API and connect an assistant

With Python 3.12 in a virtual environment:

```sh
python -m pip install -r requirements.txt
python -m uvicorn server:app --host 127.0.0.1 --port 8765
```

Open a second PowerShell terminal and request a fresh test account:

```powershell
$base = 'http://127.0.0.1:8765'
$profile = '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
$token = (Invoke-RestMethod "$base/api/eval/token" -Method Post -ContentType application/json -Body $profile).token
```

In MCP Inspector select **Streamable HTTP**, enter `http://127.0.0.1:8765/mcp`, and set the Authorization header to `Bearer <token>`. List tools, call `get_menu` for R001, and add one D0001. Show the result of `preview_order` to the user. After consent, pass its confirmation ID to `place_order`. If the cart changes, obtain a new preview. Each token request creates an isolated user.

The same bearer works with GET /api/restaurants, /api/restaurants/R001/menu, /api/cart and /api/orders. GET /health checks service startup. The app uses SQLite in var/ by default. Set TWIGGY_DB to choose its location.

## Try the catalogue

Use Python 3.12 and install the dependencies in a virtual environment.

```sh
python -m pip install -r requirements.txt
```

From the repository root, run this example in Python to see vegetarian dishes under ₹300 at restaurant R001 that exclude the peanut allergen.

```python
from catalog import Profile, RESTAURANTS, menu

profile = Profile(city="Bengaluru", diet="veg", allergens=["peanut"], budget=300)
result = menu(RESTAURANTS["R001"], profile)
for dish in result.dishes[:5]:
    print(dish.name, dish.price, dish.eta_minutes)
```

The filter also accepts spice bounds and a maximum delivery ETA. ETA combines preparation time with travel at an assumed 24 km/h. Provide latitude and longitude in the profile to estimate from a delivery address, or omit them to use the city centre.

## Accounts and sessions

`storage.py` persists profiles and issues expiring bearer sessions. A guest can register an email and password while keeping the same profile. Registration revokes the previous guest token. Passwords use salted scrypt hashes, and the database stores a digest of each bearer token.

Call `storage.init()` before using the account functions. The default database is `var/twiggy.sqlite3`. Set `TWIGGY_DB` to use another location. Run the storage tests from the repository root:

```sh
python -m unittest discover -s tests -v
```

The tests use a fresh temporary database for each case.

## Carts and checkout

The commerce layer now supports a user-owned cart, priced previews, confirmation expiry, order tracking and cancellation. A cart change invalidates its preview. Above ₹2,000 the first confirmation returns a second challenge. The tests exercise these operations directly against temporary SQLite databases.

Run the milestone suite with `python -m unittest discover -s tests -v`.
