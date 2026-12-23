# Twiggy Genie

Twiggy Genie is a food-ordering project for the India AI Open. This first public milestone contains its Python catalogue and menu filters, seeded with the organizers' 120 restaurants and 3,000 dishes across six cities.

## Try the catalogue

Use Python 3.12 and install the dependency in a virtual environment.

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
