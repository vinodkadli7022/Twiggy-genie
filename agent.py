"""A turn uses a real MCP ClientSession. Only exact consent can enter checkout."""

import re

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from catalog import OrderLimits
from commerce import history
from planner import WORDS, interpret, parse
from storage import (
    clear_cart_context,
    read_dialogue,
    save_dialogue,
    tighten_limits,
    transaction,
    user,
    withdraw_preview,
)

YES = {
    "yes",
    "y",
    "confirm",
    "yes confirm",
    "confirm order",
    "place it",
    "yes please",
    "haan",
    "ha",
}


def summary(cart):
    lines = ", ".join(f"{i['quantity']} × {i['name']}" for i in cart["items"])
    return f"{lines} from {cart['items'][0]['restaurant_name']}. Total ₹{cart['total']} · {cart['eta_minutes']} min to {cart['address'] or cart['city']}."


def select_line(items, target):
    """Resolve an ID, numbered choice or unambiguous dish name against the displayed lines."""
    target = target.strip().lower()
    ordinal = {"first": 1, "second": 2, "third": 3}
    numbered = re.fullmatch(
        r"(?:the |item |option |#)?(\d+|first|second|third)(?: one)?", target
    )
    if numbered:
        key = numbered[1]
        index = (int(key) if key.isdigit() else ordinal[key]) - 1
        return items[index] if 0 <= index < len(items) else None
    if not target:
        return None
    words = set(re.findall(r"[a-z0-9]+", target)) - {"the", "please", "one", "dish"}
    matches = [
        i
        for i in items
        if i["id"].lower() == target
        or (words and words <= set(re.findall(r"[a-z0-9]+", i["name"].lower())))
    ]
    return matches[0] if len(matches) == 1 else None


async def order_status(uid, text, s, call, emit):
    wants_cancel = (
        bool(
            re.fullmatch(
                r"(?:please )?cancel (?:my |the )?(?:(?:last |latest )?order(?: tg-[a-z0-9]+)?|tg-[a-z0-9]+|it)(?: please)?",
                s,
            )
        )
        and "?" not in text
    )
    if "cancel" in s and not wants_cancel:
        return "An order can be cancelled while placed or accepted. To request cancellation, say ‘cancel order’ followed by its order ID."
    orders = history(uid)
    oid = re.search(r"tg-[a-z0-9]+", s)
    if not oid and not orders:
        return "You don’t have an order to track or cancel yet."
    if (
        wants_cancel
        and not oid
        and len(orders) > 1
        and not re.search(r"\b(last|latest)\b", s)
    ):
        return (
            "Which order should I cancel? Say ‘cancel order’ followed by its order ID."
        )
    o = await call(
        "cancel_order" if wants_cancel else "track_order",
        {"order_id": oid[0].upper() if oid else orders[0]["order_id"]},
    )
    await emit("order", o)
    return f"Order {o['order_id']} is {o['status'].replace('_', ' ').lower()}."


async def decide(uid, text, call, emit, view_id=None, presented_id=None):
    state = read_dialogue(uid, view_id)
    s = text.lower().strip().rstrip(".!?").strip()

    def save():
        save_dialogue(uid, state, view_id)

    async def request_consent(cid, total):
        state["confirmation"] = cid
        save()
        if view_id is not None:
            await emit("consent", {"confirmation_id": cid, "total": total})

    async def preview():
        p = await call("preview_order", {})
        await emit("preview", {k: v for k, v in p.items() if k != "confirmation_id"})
        await request_consent(p["confirmation_id"], p["total"])
        return summary(p) + " Shall I place this order?"

    if s in YES:
        if view_id is not None and presented_id != state.get("confirmation"):
            return "That confirmation does not match this view. Review your cart for a fresh preview."
        cid = state.pop("confirmation", None)
        usual = state.pop("usual", None)
        save()
        if not cid:
            if usual:
                await call("add_to_cart", {"dish_id": usual})
                return await preview()
            return "I need to show you a current preview first. " + (
                await preview()
                if (await call("view_cart", {}))["items"]
                else "What would you like to order?"
            )
        placed = await call("place_order", {"confirmation_id": cid})
        if placed["requires_second_confirmation"]:
            await request_consent(
                placed["confirmation_id"], placed["confirmation_total"]
            )
            return placed["message"]
        await emit("order", placed["order"])
        return f"Order {placed['order']['order_id']} is placed. I’ll keep its kitchen updates here."
    # Any intervening message ends the previous consent flow.
    old_confirmation = state.pop("confirmation", None)
    if old_confirmation:
        withdraw_preview(uid, old_confirmation)
    state.pop("usual", None)
    save()
    if s in {"no", "no thanks", "stop", "never mind", "nevermind"}:
        for key in ("edit", "choices", "awaiting", "amount_request"):
            state.pop(key, None)
        save()
        return "Okay. Your cart is saved."
    if s in {"start over", "new order", "start a new order"}:
        with transaction() as db:
            if user(db, uid)["cart"] != "{}":
                return "Empty your current cart first to start a new order."
            clear_cart_context(db, uid)
        return "Starting a fresh order. What would you like?"
    if re.search(r"\b(track|status|cancel\w*)\b", s):
        return await order_status(uid, text, s, call, emit)
    if re.search(r"\b(vegan|halal|kosher|sesame|mustard|celery|sulphites?|lupin)\b", s):
        return "The catalogue can’t verify that dietary requirement. I’ll leave your cart as it is."
    spoken = parse(text)
    explicit = OrderLimits.model_validate(spoken.model_dump())
    limits = tighten_limits(uid, explicit)
    if s in {
        "preview",
        "checkout",
        "check out",
        "place order",
        "review cart",
        "view cart",
        "my cart",
        "order now",
    }:
        cart = await call("view_cart", {})
        return (
            await preview()
            if cart["items"]
            else "Your cart is empty. What sounds good?"
        )
    if "usual" in s or "last order" in s:
        named = re.search(r"\bfrom\s+(.+?)(?:\?|$)", s)
        recent = next(
            (
                o
                for o in history(uid)
                if o["status"] != "CANCELLED"
                and (
                    not named
                    or named[1] in o["receipt"]["items"][0]["restaurant_name"].lower()
                )
            ),
            None,
        )
        if not recent:
            return "I couldn’t find a previous order matching that request. What would you like today?"
        line = recent["receipt"]["items"][0]
        current_menu = await call("get_menu", {"restaurant_id": line["restaurant_id"]})
        if not current_menu["is_open"] or not any(
            d["id"] == line["id"] for d in current_menu["dishes"]
        ):
            return "That previous dish is unavailable with your current preferences. What else sounds good?"
        state["choices"] = [line]
        state["usual"] = line["id"]
        state["choice_qty"] = 1
        save()
        await emit("choices", [line])
        return f"Last time you had {line['name']} from {line['restaurant_name']}. Add that dish again?"
    picked = re.fullmatch(r"(?:pick|choose|add option)\s+(\d+)", s)
    if picked:
        choices = state.get("choices", [])
        index = int(picked[1]) - 1
        if not 0 <= index < len(choices):
            return "Which of the displayed options would you like?"
        selected = choices[index]
        cart = await call("view_cart", {})
        quantity = state.get("choice_qty", 1)
        cap = state.get("constraints", {}).get("max_price", cart["budget"])
        if cart["total"] + selected["price"] * quantity > cap:
            return f"Adding that dish would exceed your ₹{cap} limit. Would you like to change your cart?"
        await call("add_to_cart", {"dish_id": selected["id"], "quantity": quantity})
        state.pop("choices", None)
        return await preview()
    cart = await call("view_cart", {})
    state.pop("choices", None)
    edit = state.pop("edit", None)
    amount_request = state.pop("amount_request", None)
    retry_qty = None
    if amount_request:
        amount = re.fullmatch(
            r"(?:make it |just )?(\d+|one|two|three|four|five|ten)(?: portions?)?", s
        )
        if amount:
            retry_qty = int(amount[1]) if amount[1].isdigit() else WORDS[amount[1]]
            text = amount_request
            s = text.lower().strip()
    if edit and not amount_request and re.match(r"^(?:add|order|find|show)\b", s):
        edit = None
    save()
    edit_text = re.split(
        r",|\s+(?:but\s+)?(?:under|within|without|no |below|in under)\b", s, maxsplit=1
    )[0].strip()
    match = re.fullmatch(
        r"(?:make it|change (?:it|quantity) to)\s+(\d+|one|two|three|four|five|ten)",
        edit_text,
    )
    swap = bool(re.search(r"\b(swap|replace|less spicy|milder)\b", s))
    target = ""
    revising = edit and edit["kind"] == "quantity" and edit["quantity"] is None
    if revising and not swap:
        number = match or re.fullmatch(r"(\d+|one|two|three|four|five|ten)", edit_text)
        if number is None:
            state["edit"] = edit
            save()
            return "How many portions would you like for that dish?"
        edit["quantity"] = int(number[1]) if number[1].isdigit() else WORDS[number[1]]
        target = edit["ids"][0]
    elif match or swap:
        edit = {
            "kind": "swap" if swap else "quantity",
            "text": text,
            "ids": [i["id"] for i in cart["items"]],
        }
        if match:
            edit["quantity"] = int(match[1]) if match[1].isdigit() else WORDS[match[1]]
        else:
            target = re.split(
                r"\b(?:for|with)\b",
                re.sub(r"^(?:please )?(?:swap|replace)\s*", "", s),
                maxsplit=1,
            )[0]
    elif edit:
        target = edit_text
    prev = None
    requested_qty = retry_qty
    if edit:
        by_id = {i["id"]: i for i in cart["items"]}
        if any(i not in by_id for i in edit["ids"]):
            save()
            return "Your cart changed. Which edit would you like to make now?"
        candidates = [by_id[i] for i in edit["ids"]]
        if not candidates and edit["kind"] == "swap":
            return "Your cart is empty. What would you like to add?"
        prev = select_line(candidates, target)
        if (
            len(candidates) == 1
            and (match or swap)
            and (
                not target
                or target
                in {
                    "it",
                    "one",
                    "less spicy",
                    "milder",
                    "make it less spicy",
                    "make it milder",
                }
            )
        ):
            prev = candidates[0]
        if not prev and not candidates and edit["kind"] == "quantity" and target:
            requested_qty = edit["quantity"]
        elif not prev:
            state["edit"] = edit
            save()
            names = ", ".join(f"{n}. {i['name']}" for n, i in enumerate(candidates, 1))
            return "Which dish would you like to change?" + (
                " " + names if names else ""
            )
        save()
        swap = edit["kind"] == "swap"
        if swap:
            text = edit["text"]
            s = text.lower().strip()
    if prev and edit["kind"] == "quantity":
        qty = edit["quantity"]
        cap = min(
            cart["budget"],
            limits.max_price if limits.max_price is not None else cart["budget"],
        )
        total = cart["total"] + (qty - prev["quantity"]) * prev["price"]
        if qty > 99 or (qty > prev["quantity"] and total > cap):
            state["edit"] = {
                "kind": "quantity",
                "ids": [prev["id"]],
                "quantity": None,
                "text": text,
            }
            save()
            return f"That quantity exceeds the portion or ₹{cap} order limit. How many portions of {prev['name']} would you like?"
        await call(
            "add_to_cart",
            {"dish_id": prev["id"], "quantity": qty, "mode": "set"},
        )
        return (
            await preview()
            if qty or len(cart["items"]) > 1
            else "Removed the item. Your cart is empty."
        )
    followup = state.pop("awaiting", None)
    intent = await interpret((followup + " " + text) if followup else text)
    if (
        not swap
        and explicit != OrderLimits()
        and not (
            intent.query
            or intent.cuisine
            or intent.restaurant_name
            or re.search(
                r"\b(order|add|find|get|show|want|something|food|snack|lunch|dinner|breakfast|meal|khana)\b",
                s,
            )
        )
    ):
        return "I’ll apply those limits to this order. Which dish would you like?"
    if intent.clarify and not swap:
        state["awaiting"] = text[:400]
        save()
        return "What dish or cuisine are you in the mood for?"
    filters = intent.model_dump(
        exclude={"quantity", "clarify", "browse"}, exclude_none=True
    )
    interpreted_limits = OrderLimits.model_validate(filters)
    if interpreted_limits != explicit:
        limits = tighten_limits(uid, interpreted_limits)
    filters.update(limits.model_dump(exclude_none=True))
    earlier = state.get("constraints", {})
    if intent.min_spice == 0 and intent.max_spice == 5:
        filters.update(
            {k: earlier[k] for k in ("min_spice", "max_spice") if k in earlier}
        )
    qty = requested_qty if requested_qty is not None else intent.quantity
    if not 1 <= qty <= 99:
        return "Choose between 1 and 99 portions to add."
    if swap:
        replacement = re.split(r"\b(?:for|with)\b", s, maxsplit=1)
        if "less spicy" in s or "milder" in s:
            requested_dish = (
                parse(replacement[1]).query if len(replacement) == 2 else ""
            )
            filters.update(
                query=requested_dish, min_spice=0, max_spice=prev["spice_level"] - 1
            )
            if filters["max_spice"] < 0:
                return "This dish is already at the mildest spice level. Would you like a different dish?"
        elif len(replacement) == 2:
            term = (await interpret(replacement[1])).query
            filters["query"] = term or replacement[1].strip()
        qty = prev["quantity"]
    if cart["items"]:
        kitchen = cart["items"][0]["restaurant_name"]
        if (
            filters.get("restaurant_name")
            and filters["restaurant_name"].casefold() not in kitchen.casefold()
        ):
            return f"Your cart is from {kitchen}. Empty it first to order from another kitchen."
        filters["restaurant_name"] = kitchen
    total_cap = min(cart["budget"], filters.get("max_price", cart["budget"]))
    remaining = total_cap - cart["total"] + (prev["price"] * qty if prev else 0)
    lookup = filters | {"max_price": max(0, remaining // qty)}
    result = await call("search_restaurants", lookup)
    choices = [
        d | {"restaurant_name": r["name"]}
        for r in result["restaurants"]
        for d in r["dishes"]
        if not prev or d["id"] != prev["id"]
    ]
    choices.sort(key=lambda d: (-d["rating"], d["eta_minutes"], d["price"]))
    if not choices:
        if qty > 1 and not swap:
            sample = await call("search_restaurants", filters | {"limit": 1})
            if sample["restaurants"]:
                state["amount_request"] = text
                save()
                amount = (
                    cart["total"] + sample["restaurants"][0]["dishes"][0]["price"] * qty
                )
                return (
                    f"With {qty} portions your cart would total ₹{amount}, above your ₹{total_cap} limit. Would you like fewer portions?"
                    + (
                        " Orders above ₹2,000 also need a second confirmation."
                        if amount > 2000
                        else ""
                    )
                )
        # Broaden only the food name and cuisine. Alternatives still respect the hard constraints.
        if (
            not swap
            and not filters.get("restaurant_name")
            and (filters.get("query") or filters.get("cuisine"))
        ):
            alternatives = await call(
                "search_restaurants", lookup | {"query": "", "cuisine": "", "limit": 3}
            )
            options = [
                r["dishes"][0] | {"restaurant_name": r["name"]}
                for r in alternatives["restaurants"]
            ]
            if options:
                state.update(choices=options, choice_qty=qty, constraints=filters)
                save()
                await emit("choices", options)
                requested = filters["query"] or filters["cuisine"]
                return f"I couldn’t find {requested} within your filters in {cart['city']}. Would you like one of these alternatives?"
        wanted = (
            filters.get("restaurant_name")
            or filters.get("query")
            or filters.get("cuisine")
            or "a matching meal"
        )
        portions = "portion" if qty == 1 else "portions"
        return f"I couldn’t find {wanted} in {cart['city']} within your ₹{total_cap} limit for {qty} {portions}. Would you like to try another dish?"
    state["constraints"] = filters
    if intent.browse and not swap:
        state["choices"], state["choice_qty"] = choices[:3], qty
        save()
        await emit("choices", choices[:3])
        return "These dishes match your request. Which would you like?"
    action = {"dish_id": choices[0]["id"], "quantity": qty}
    if prev:
        action["replace_dish_id"] = prev["id"]
    await call("add_to_cart", action)
    return await preview()


async def turn(app, uid, token, text, emit, view_id=None, presented_id=None):
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(
            transport=transport, headers={"Authorization": "Bearer " + token}
        ) as http,
        streamable_http_client("http://twiggy.internal/mcp", http_client=http) as (
            read,
            write,
            _,
        ),
        ClientSession(read, write) as session,
    ):
        await session.initialize()

        async def call(name, args):
            safe = {k: v for k, v in args.items() if k != "confirmation_id"}
            await emit("tool", {"name": name, "arguments": safe})
            reply = await session.call_tool(name, args)
            if reply.isError:
                detail = reply.content[0].text.split(
                    "Error executing tool " + name + ": "
                )[-1]
                raise ValueError(detail)
            data = reply.structuredContent
            if "restaurants" in data:
                detail = f"{len(data['restaurants'])} matching kitchens"
            elif "items" in data:
                detail = f"{sum(i['quantity'] for i in data['items'])} portions · ₹{data['total']}"
            else:
                detail = data.get("message") or data.get("status") or "Completed"
            await emit("tool_result", detail)
            return data

        try:
            return await decide(uid, text, call, emit, view_id, presented_id)
        except ValueError as exc:
            return str(exc)
