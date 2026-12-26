"""Twiggy's public tool contract. REST and chat share these operations."""

import json
import os
import secrets
import time
from contextvars import ContextVar
from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field

from catalog import (
    DIET,
    DISHES,
    RESTAURANTS,
    Food,
    OrderLimits,
    Profile,
    Restaurant,
    Results,
    diet_ok,
    eligible,
    menu,
    travel,
)
from storage import cart_limits, clear_cart_context, transaction, user

# Set only by the authenticated request middleware. No tool accepts a user ID.
current_user = ContextVar("current_user")
mcp = FastMCP(
    "Twiggy Genie",
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)
Qty = Annotated[int, Field(ge=0, le=99)]
Positive = Annotated[int, Field(gt=0)]
Spice = Annotated[int, Field(ge=0, le=5)]


class Line(Food):
    quantity: int
    restaurant_name: str


class Cart(BaseModel):
    items: list[Line]
    total: int
    currency: str = "INR"
    eta_minutes: int
    budget: int
    address: str
    city: str


class Preview(Cart):
    confirmation_id: str
    expires_at: float
    requires_second_confirmation: bool


class Order(BaseModel):
    order_id: str
    status: str
    created_at: float
    receipt: Cart


class Checkout(BaseModel):
    order: Order | None = None
    requires_second_confirmation: bool = False
    confirmation_id: str | None = None
    confirmation_total: int | None = None
    message: str


def account(db):
    row = user(db, current_user.get())
    return row, Profile.model_validate_json(row["profile"]), json.loads(row["cart"])


@mcp.tool()
def search_restaurants(
    query: str = "",
    cuisine: str = "",
    restaurant_name: str = "",
    city: str = "",
    diet: DIET | None = None,
    veg: bool = False,
    exclude_allergens: list[str] | None = None,
    max_price: int | None = None,
    min_rating: Annotated[float, Field(ge=0, le=5)] = 0,
    max_eta: int | None = None,
    min_spice: Spice = 0,
    max_spice: Spice = 5,
    limit: Annotated[int, Field(ge=1, le=25)] = 8,
) -> Results:
    """Find open nearby restaurants with matching dishes. Prices are rupees, ETA is minutes. Profile restrictions always apply. Query matches dish, cuisine or restaurant names."""
    with transaction() as db:
        row, profile, _ = account(db)
        limits = cart_limits(db, row["id"]).intersect(
            OrderLimits(
                diet=diet,
                exclude_allergens=exclude_allergens or [],
                max_price=max_price,
                max_eta=max_eta,
            )
        )
    found = []
    for r in RESTAURANTS.values():
        if (
            r["city"] != profile.city
            or (city and city.lower() != r["city"].lower())
            or not r["is_open"]
        ):
            continue
        if (
            cuisine.lower() not in r["cuisine"].lower()
            or restaurant_name.lower() not in r["name"].lower()
            or r["rating"] < min_rating
        ):
            continue
        term = (
            "" if query.lower() in (r["name"] + " " + r["cuisine"]).lower() else query
        )
        result = menu(
            r,
            profile,
            query=term,
            max_price=limits.max_price,
            max_eta=limits.max_eta,
            min_spice=min_spice,
            max_spice=max_spice,
            diet=limits.diet or ("veg" if veg else None),
            exclude=limits.exclude_allergens,
        )
        if veg:
            result.dishes = [d for d in result.dishes if d.veg_type == "veg"]
        if result.dishes:
            result.dishes = result.dishes[:5]
            found.append(result)
    found.sort(
        key=lambda x: (-x.dishes[0].rating, x.dishes[0].eta_minutes, -x.rating, x.id)
    )
    return Results(restaurants=found[:limit])


@mcp.tool()
def get_menu(restaurant_id: str) -> Restaurant:
    """Get this restaurant's profile-compatible menu with dish IDs, prices, allergens and ETA."""
    with transaction() as db:
        row, profile, _ = account(db)
        limits = cart_limits(db, row["id"])
    r = RESTAURANTS.get(restaurant_id)
    if not r or r["city"] != profile.city:
        raise ValueError("Restaurant unavailable in your delivery city.")
    return menu(
        r,
        profile,
        diet=limits.diet,
        exclude=limits.exclude_allergens,
        max_price=limits.max_price,
        max_eta=limits.max_eta,
    )


def receipt(items, profile):
    lines = []
    for key, qty in items.items():
        d = DISHES[key]
        r = RESTAURANTS[d["restaurant_id"]]
        if not eligible(d, profile):
            raise ValueError("This dish conflicts with your diet or allergens.")
        if not r["is_open"] or r["city"] != profile.city:
            raise ValueError("This restaurant is unavailable for delivery.")
        lines.append(
            Line(
                **d,
                quantity=qty,
                restaurant_name=r["name"],
                eta_minutes=d["prep_minutes"] + travel(r, profile),
            )
        )
    total = sum(x.price * x.quantity for x in lines)
    if total > profile.budget:
        raise ValueError(
            f"₹{total} exceeds your ₹{profile.budget} budget. Adjust quantity or update your budget in preferences."
        )
    return Cart(
        items=lines,
        total=total,
        eta_minutes=max((x.eta_minutes for x in lines), default=0),
        budget=profile.budget,
        address=profile.address,
        city=profile.city,
    )


@mcp.tool()
def add_to_cart(
    dish_id: str,
    quantity: Qty = 1,
    mode: Literal["add", "set"] = "add",
    replace_dish_id: str | None = None,
) -> Cart:
    """Add a quantity or set an absolute quantity (zero removes). Replace swaps one line atomically. One kitchen per cart."""
    with transaction() as db:
        row, profile, items = account(db)
        if dish_id not in DISHES:
            raise ValueError("Unknown dish ID.")
        old_qty = items.get(dish_id, 0)
        if replace_dish_id:
            if replace_dish_id not in items:
                raise ValueError("Choose an item already in your cart to swap.")
            del items[replace_dish_id]
        qty = items.get(dish_id, 0) + quantity if mode == "add" else quantity
        if qty > 99:
            raise ValueError("Maximum 99 portions per dish.")
        if qty:
            items[dish_id] = qty
        else:
            items.pop(dish_id, None)
        if len({DISHES[k]["restaurant_id"] for k in items}) > 1:
            raise ValueError(
                "Your cart already contains food from a different kitchen."
            )
        cart = receipt(items, profile)
        # Decreases can repair an existing cart after the user tightens a restriction.
        if replace_dish_id or qty >= old_qty:
            validate_limits(cart, cart_limits(db, row["id"]))
        if old_qty and not items:
            clear_cart_context(db, row["id"])
        db.execute(
            "UPDATE users SET cart=?,confirmation=NULL WHERE id=?",
            (json.dumps(items), row["id"]),
        )
        return cart


def validate_limits(cart, limits):
    if limits.max_price is not None and cart.total > limits.max_price:
        raise ValueError(f"Your cart exceeds this order’s ₹{limits.max_price} limit.")
    for item in cart.items:
        if limits.diet and not diet_ok(DISHES[item.id], limits.diet):
            raise ValueError(f"{item.name} conflicts with this order’s diet.")
        if set(item.allergens).intersection(limits.exclude_allergens):
            raise ValueError(
                f"{item.name} contains an allergen excluded from this order."
            )
        if limits.max_eta is not None and item.eta_minutes > limits.max_eta:
            raise ValueError(
                f"{item.name} exceeds this order’s {limits.max_eta}-minute delivery limit."
            )


@mcp.tool()
def view_cart() -> Cart:
    """Read your current cart and exact total."""
    with transaction() as db:
        _, profile, items = account(db)
        return receipt(items, profile)


@mcp.tool()
def preview_order() -> Preview:
    """Validate the cart and issue a user-bound five-minute confirmation. Show this preview and wait for explicit consent."""
    with transaction() as db:
        row, profile, items = account(db)
        cart = receipt(items, profile)
        validate_limits(cart, cart_limits(db, row["id"]))
        if not items:
            raise ValueError("Your cart is empty.")
        confirmation = {
            "id": secrets.token_urlsafe(24),
            "expires": time.time() + 300,
            "stage": 1,
        }
        db.execute(
            "UPDATE users SET confirmation=? WHERE id=?",
            (json.dumps(confirmation), row["id"]),
        )
        return Preview(
            **cart.model_dump(),
            confirmation_id=confirmation["id"],
            expires_at=confirmation["expires"],
            requires_second_confirmation=cart.total > 2000,
        )


STAGES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]


def order_view(row):
    age = max(0, time.time() - row["created"])
    step = max(1, int(os.getenv("ORDER_STEP_SECONDS", "45")))
    status = "CANCELLED" if row["cancelled"] else STAGES[min(4, int(age / step))]
    return Order(
        order_id=row["id"],
        status=status,
        created_at=row["created"],
        receipt=Cart.model_validate_json(row["receipt"]),
    )


@mcp.tool()
def place_order(confirmation_id: str) -> Checkout:
    """After explicit user consent, consume a preview ID. Over ₹2,000 the first consent returns a NEW id. Ask again before using it."""
    with transaction() as db:
        row, profile, items = account(db)
        c = json.loads(row["confirmation"] or "{}")
        if (
            not c
            or not secrets.compare_digest(c["id"].encode(), confirmation_id.encode())
            or c["expires"] <= time.time()
        ):
            raise ValueError("Confirmation expired or invalid. Preview the cart again.")
        cart = receipt(items, profile)
        validate_limits(cart, cart_limits(db, row["id"]))
        if cart.total > 2000 and c["stage"] == 1:
            c.update(id=secrets.token_urlsafe(24), stage=2)
            db.execute(
                "UPDATE users SET confirmation=? WHERE id=?", (json.dumps(c), row["id"])
            )
            return Checkout(
                requires_second_confirmation=True,
                confirmation_id=c["id"],
                confirmation_total=cart.total,
                message=f"This order costs ₹{cart.total}, above ₹2,000. Confirm this amount once more?",
            )
        oid = "TG-" + secrets.token_hex(5).upper()
        db.execute(
            "INSERT INTO orders(id,user_id,receipt,created) VALUES(?,?,?,?)",
            (oid, row["id"], cart.model_dump_json(), time.time()),
        )
        db.execute(
            "UPDATE users SET cart='{}',confirmation=NULL WHERE id=?", (row["id"],)
        )
        clear_cart_context(db, row["id"])
        return Checkout(
            order=order_view(
                db.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
            ),
            message="Order placed.",
        )


def find_order(db, oid):
    row = db.execute(
        "SELECT * FROM orders WHERE id=? AND user_id=?", (oid, current_user.get())
    ).fetchone()
    if not row:
        raise ValueError("Order unavailable.")
    return row


@mcp.tool()
def track_order(order_id: str) -> Order:
    """Get a current order milestone and its original receipt."""
    with transaction() as db:
        return order_view(find_order(db, order_id))


@mcp.tool()
def cancel_order(order_id: str) -> Order:
    """Cancel your order while placed or accepted, before preparation starts."""
    with transaction() as db:
        order = order_view(find_order(db, order_id))
        if order.status not in ("PLACED", "ACCEPTED", "CANCELLED"):
            raise ValueError("The kitchen has started preparing this order.")
        db.execute("UPDATE orders SET cancelled=1 WHERE id=?", (order_id,))
        return order_view(find_order(db, order_id))


def history(uid):
    with transaction() as db:
        rows = db.execute(
            "SELECT * FROM orders WHERE user_id=? ORDER BY created DESC LIMIT 30",
            (uid,),
        ).fetchall()
        return [order_view(row).model_dump() for row in rows]
