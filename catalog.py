"""Read-only catalogue and deterministic eligibility checks."""

import json
import math
import re
from collections import defaultdict
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ROOT = Path(__file__).resolve().parent


def load(name):
    return json.loads((ROOT / "data" / f"{name}.json").read_text(encoding="utf8"))


RESTAURANTS = {
    r["id"]: {k: v for k, v in r.items() if k != "description"}
    for r in load("restaurants")
}
DISHES = {d["id"]: d for d in load("dishes")}
MENUS = defaultdict(list)
for dish in DISHES.values():
    MENUS[dish["restaurant_id"]].append(dish)
CENTRES = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.076, 72.8777),
    "Delhi": (28.6139, 77.209),
    "Hyderabad": (17.385, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}
DIET = Literal["veg", "jain", "eggetarian", "nonveg"]
ALLERGENS = {"dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"}
ALIASES = {
    "eggs": "egg",
    "peanuts": "peanut",
    "milk": "dairy",
    "tree_nuts": "tree_nut",
    "nuts": "nuts",
    "soya": "soy",
    "wheat": "gluten",
    "groundnuts": "peanut",
}


def allergens(values):
    result = set()
    for value in values:
        word = re.sub(r"[ -]+", "_", value.strip().lower())
        word = ALIASES.get(word, word)
        if word == "nuts":
            result.update(["peanut", "tree_nut"])
        elif word in ALLERGENS:
            result.add(word)
        else:
            raise ValueError(
                f"Unsupported allergen: {value}. Please check the supported list."
            )
    return sorted(result)


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    city: str = "Bengaluru"
    address: str = Field("", max_length=240)
    lat: float | None = Field(None, ge=-90, le=90)
    lng: float | None = Field(None, ge=-180, le=180)
    diet: DIET = "veg"
    allergens: list[str] = Field(default_factory=list)
    budget: int = Field(500, gt=0, le=100000)

    @field_validator("city")
    @classmethod
    def city_name(cls, value):
        names = {x.lower(): x for x in CENTRES} | {
            "bangalore": "Bengaluru",
            "new delhi": "Delhi",
        }
        if value.strip().lower() not in names:
            raise ValueError("Choose one of Twiggy's six cities.")
        return names[value.strip().lower()]

    @field_validator("allergens")
    @classmethod
    def known(cls, value):
        return allergens(value)

    @model_validator(mode="after")
    def coords(self):
        if (self.lat is None) != (self.lng is None):
            raise ValueError("Supply both latitude and longitude.")
        return self


def diet_ok(d, diet):
    if diet == "jain":
        return d["jain_friendly"] and d["veg_type"] == "veg"
    if diet == "veg":
        return d["veg_type"] == "veg"
    return diet == "nonveg" or d["veg_type"] != "nonveg"


def eligible(d, p):
    return diet_ok(d, p.diet) and not set(p.allergens).intersection(d["allergens"])


class OrderLimits(BaseModel):
    """Explicit restrictions for the shared cart, separate from permanent preferences."""

    diet: DIET | None = None
    exclude_allergens: list[str] = Field(default_factory=list)
    max_price: int | None = Field(None, ge=0)
    max_eta: int | None = Field(None, ge=1)

    @field_validator("exclude_allergens")
    @classmethod
    def known(cls, values):
        return allergens(values)

    def intersect(self, other):
        diets = [
            d
            for d in ("jain", "veg", "eggetarian", "nonveg")
            if d in (self.diet, other.diet)
        ]

        def lower(a, b):
            return min((v for v in (a, b) if v is not None), default=None)

        return OrderLimits(
            diet=next(iter(diets), None),
            exclude_allergens=sorted(
                set(self.exclude_allergens + other.exclude_allergens)
            ),
            max_price=lower(self.max_price, other.max_price),
            max_eta=lower(self.max_eta, other.max_eta),
        )


def travel(r, p):
    lat, lng = CENTRES[p.city] if p.lat is None else (p.lat, p.lng)
    phi, psi = math.radians(lat), math.radians(r["lat"])
    a = (
        math.sin((psi - phi) / 2) ** 2
        + math.cos(phi)
        * math.cos(psi)
        * math.sin(math.radians(r["lng"] - lng) / 2) ** 2
    )
    distance = 12742 * math.asin(min(1, math.sqrt(a)))
    return math.ceil(distance / 24 * 60)


class Food(BaseModel):
    id: str
    restaurant_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    rating: float
    eta_minutes: int


class Restaurant(BaseModel):
    id: str
    name: str
    cuisine: str
    city: str
    is_open: bool
    rating: float
    dishes: list[Food]


class Results(BaseModel):
    restaurants: list[Restaurant]


def matches(d, query):
    terms = re.findall(r"[a-z0-9]+", query.lower())
    return all(term in d["name"].lower() for term in terms)


def menu(
    r,
    p,
    *,
    query="",
    max_price=None,
    max_eta=None,
    min_spice=0,
    max_spice=5,
    diet=None,
    exclude=(),
):
    minutes = travel(r, p)
    foods = [
        Food(**d, eta_minutes=d["prep_minutes"] + minutes)
        for d in MENUS[r["id"]]
        if eligible(d, p)
        and (not diet or diet_ok(d, diet))
        and not set(exclude).intersection(d["allergens"])
        and d["price"]
        <= min(p.budget, max_price if max_price is not None else p.budget)
        and (max_eta is None or d["prep_minutes"] + minutes <= max_eta)
        and min_spice <= d["spice_level"] <= max_spice
        and matches(d, query)
    ]
    return Restaurant(
        **r,
        dishes=sorted(foods, key=lambda d: (-d.rating, d.eta_minutes, d.price, d.id)),
    )
