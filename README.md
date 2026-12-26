# Twiggy Genie

Twiggy Genie is a food-ordering project for the India AI Open. The public milestones cover the catalogue, menu filters and SQLite account storage. The catalogue contains the organizers' 120 restaurants and 3,000 dishes across six cities.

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
