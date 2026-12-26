"""Turn free text into a bounded search request. The model cannot place orders."""

import os
import re

import httpx
from pydantic import BaseModel, Field

from catalog import ALLERGENS, DIET, DISHES, RESTAURANTS

NAMES = sorted(
    {d["name"].lower().split(" (")[0] for d in DISHES.values()}, key=len, reverse=True
)
CUISINES = sorted({r["cuisine"] for r in RESTAURANTS.values()})
WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "ten": 10, "do": 2}


class Intent(BaseModel):
    query: str = Field("", max_length=100)
    restaurant_name: str = Field("", max_length=100)
    cuisine: str = Field("", max_length=80)
    diet: DIET | None = None
    exclude_allergens: list[str] = Field(default_factory=list)
    max_price: int | None = Field(None, ge=0)
    max_eta: int | None = Field(None, ge=1)
    min_spice: int = Field(0, ge=0, le=5)
    max_spice: int = Field(5, ge=0, le=5)
    quantity: int = Field(1, ge=1, le=99)
    clarify: bool = False
    browse: bool = False


def parse(text):
    s = text.lower().strip()
    for phrase, meaning in {
        "moongfali nahi": "no peanuts",
        "bina moongfali": "without peanuts",
        "meetha": "dessert",
        "kam mirchi": "mild",
        "zyada mirchi": "spicy",
    }.items():
        s = s.replace(phrase, meaning)
    s = re.sub(
        r"(?:₹|rs\.?)?\s*(\d+)\s*(?:rupaye |rupees )?ke (?:andar|neeche)",
        r"under \1",
        s,
    )
    intent = Intent()
    for match in re.finditer(
        r"(?:under|below|within|up to|upto|budget(?: of)?|max(?:imum)?)\s*(?:rs\.?|₹|inr)?\s*(\d[\d,]*)(?![\d,])(?:\s*(minutes?|mins?)\b)?",
        s,
    ):
        if not match[2]:
            price = int(match[1].replace(",", ""))
            intent.max_price = (
                min(price, intent.max_price) if intent.max_price is not None else price
            )
    match = re.search(r"(\d+)\s*(?:minutes?|mins?)\b", s)
    if match:
        intent.max_eta = max(1, int(match[1]))
    match = re.search(
        r"\b(?:for|order|add|get me|make it)\s+(\d+|one|two|three|four|five|ten)\b", s
    )
    if match:
        intent.quantity = min(
            99, max(1, WORDS.get(match[1], int(match[1]) if match[1].isdigit() else 1))
        )
    if re.search(r"less spicy|mild|not spicy|kam teekha", s):
        intent.max_spice = 2
    elif re.search(r"spicy|teekha|teekhi", s):
        intent.min_spice = 4
    if "jain" in s:
        intent.diet = "jain"
    elif re.search(r"\beggetarian\b", s):
        intent.diet = "eggetarian"
    elif re.search(r"\b(?:veg|vegetarian)\b", s) and not re.search(r"non[ -]?veg", s):
        intent.diet = "veg"
    substances = {k: k for k in ALLERGENS} | {
        "peanuts": "peanut",
        "milk": "dairy",
        "eggs": "egg",
        "tree nuts": "tree_nut",
        "soya": "soy",
        "groundnuts": "peanut",
        "groundnut": "peanut",
        "tree nut": "tree_nut",
        "wheat": "gluten",
    }
    exclude = re.findall(
        r"(?:\bno\b|without|allergic to|avoid|free of)\s+([a-z _-]+?)(?=[,.;]|\s+under\b|\s+that\b|$)",
        s,
    )
    for token, norm in substances.items():
        if any(re.search(r"\b" + token + r"\b", v) for v in exclude) or re.search(
            r"\b" + token + r"(?:[- ]free| allerg(?:y|ies))\b", s
        ):
            intent.exclude_allergens.append(norm)
    if any(re.search(r"\bnuts\b", v) and "tree nuts" not in v for v in exclude):
        intent.exclude_allergens += ["tree_nut", "peanut"]
    match = re.search(r"\bfrom\s+([\w '’-]+?\s+\d+)\b", s)
    if match:
        intent.restaurant_name = match[1]
    else:
        intent.restaurant_name = next(
            (r["name"] for r in RESTAURANTS.values() if r["name"].lower() in s), ""
        )
    # A kitchen called Dosa Junction can sell desserts. Its name is not a food filter.
    food_text = (
        s.replace(intent.restaurant_name.lower(), " ") if intent.restaurant_name else s
    )
    term = re.sub(r"\bbiryanis\b", "biryani", food_text)
    intent.query = next((name for name in NAMES if name in term), "")
    if not intent.query:
        for food in [
            "chicken biryani",
            "paneer",
            "biryani",
            "dosa",
            "noodles",
            "idli",
            "chicken",
            "salad",
            "rice",
            "prawn",
            "brownie",
            "chaat",
        ]:
            if re.search(r"\b" + food + r"\b", term):
                intent.query = food
                break
    intent.cuisine = next((c for c in CUISINES if c.lower() in term), "")
    if "dessert" in term or "sweet" in term or "meetha" in term:
        intent.cuisine = "Desserts"
    if "light" in term or "healthy" in term:
        intent.cuisine = "Healthy"
    intent.browse = bool(
        re.search(r"\b(show|browse|find|recommend|suggest|options|ideas|what are)\b", s)
    ) and not re.match(r"^(?:please )?(?:order|add)\b", s)
    intent.clarify = not any(
        (
            intent.query,
            intent.restaurant_name,
            intent.cuisine,
            intent.diet,
            intent.max_price,
            intent.max_eta,
            intent.exclude_allergens,
            intent.min_spice > 1,
            intent.max_spice < 5,
            re.search(r"\b(lunch|dinner|breakfast|snack|meal|khana)\b", s),
        )
    )
    return intent


async def interpret(text):
    local = parse(text)
    if not os.getenv("LLM_API_KEY"):
        return local
    # Model receives user language only. Restaurant text, checkout IDs and auth never enter this prompt.
    try:
        async with httpx.AsyncClient(timeout=12) as client:
            response = await client.post(
                os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
                + "/chat/completions",
                headers={"Authorization": "Bearer " + os.environ["LLM_API_KEY"]},
                json={
                    "model": os.getenv("LLM_MODEL", "gpt-4o-mini"),
                    "temperature": 0,
                    "messages": [
                        {
                            "role": "system",
                            "content": "Extract a food search. Query is dish keywords only. Ask for clarification for ambiguity. Use the supplied function.",
                        },
                        {"role": "user", "content": text},
                    ],
                    "tools": [
                        {
                            "type": "function",
                            "function": {
                                "name": "interpret_food",
                                "description": "Extract constraints",
                                "parameters": Intent.model_json_schema(),
                            },
                        }
                    ],
                    "tool_choice": {
                        "type": "function",
                        "function": {"name": "interpret_food"},
                    },
                },
            )
            response.raise_for_status()
            call = response.json()["choices"][0]["message"]["tool_calls"][0]["function"]
            inferred = Intent.model_validate_json(call["arguments"])
        for key, value in local.model_dump().items():
            if value != getattr(Intent(), key) and key not in {
                "clarify",
                "exclude_allergens",
            }:
                setattr(inferred, key, value)
        inferred.exclude_allergens = sorted(
            set(local.exclude_allergens + inferred.exclude_allergens)
        )
        return inferred
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
        return local
