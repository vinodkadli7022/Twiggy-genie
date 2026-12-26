"""Use an isolated database, live HTTP, and the official external MCP client."""

import asyncio
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

ROOT = Path(__file__).resolve().parents[1]


class Contract(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        cls.base = f"http://127.0.0.1:{port}"
        env = os.environ | {
            "TWIGGY_DB": str(Path(cls.tmp.name) / "test.sqlite"),
            "ORDER_STEP_SECONDS": "1",
            "LLM_API_KEY": "",
        }
        cls.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "server:app", "--port", str(port)],
            cwd=ROOT,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        with httpx.Client(base_url=cls.base) as client:
            for _ in range(80):
                try:
                    if client.get("/health").is_success:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.15)
            else:
                raise RuntimeError("Server did not start")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(timeout=15)
        cls.tmp.cleanup()

    async def asyncSetUp(self):
        self.http = httpx.AsyncClient(base_url=self.base)
        self.addAsyncCleanup(self.http.aclose)

    async def token(self, **profile):
        r = await self.http.post("/api/eval/token", json=profile)
        return {"Authorization": "Bearer " + r.raise_for_status().json()["token"]}

    async def say(self, headers, message, view="test-view", confirmation=None):
        from evaluate import read_events

        events = read_events(
            await self.http.post(
                "/api/chat",
                headers=headers,
                json={
                    "message": message,
                    "view_id": view,
                    "confirmation_id": confirmation,
                },
            )
        )
        self.assertFalse(any(kind == "error" for kind, _ in events), events)
        return events

    async def add(self, h, id, quantity=1):
        return (
            (
                await self.http.post(
                    "/api/cart", headers=h, json={"dish_id": id, "quantity": quantity}
                )
            )
            .raise_for_status()
            .json()
        )

    async def orders(self, h):
        return (
            (await self.http.get("/api/orders", headers=h))
            .raise_for_status()
            .json()["orders"]
        )

    def consent(self, events):
        return next(
            payload["confirmation_id"] for kind, payload in events if kind == "consent"
        )

    def tool_names(self, events):
        return [v["name"] for k, v in events if k == "tool"]

    @asynccontextmanager
    async def mcp_client(self, headers):
        async with (
            httpx.AsyncClient(headers=headers) as client,
            streamable_http_client(self.base + "/mcp", http_client=client) as (
                read,
                write,
                _,
            ),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            yield session

    async def test_mcp_shared_rules_and_two_independent_carts(self):
        a, b = await asyncio.gather(
            self.token(diet="nonveg", budget=2000),
            self.token(diet="nonveg", budget=2000),
        )
        await self.say(a, "I have a peanut allergy")
        async with self.mcp_client(a) as one, self.mcp_client(b) as two:
            blocked, allowed = await asyncio.gather(
                one.call_tool("add_to_cart", {"dish_id": "D0010"}),
                two.call_tool("add_to_cart", {"dish_id": "D0010"}),
            )
            self.assertTrue(blocked.isError)
            self.assertIn("allergen", blocked.content[0].text)
            self.assertFalse(allowed.isError)
            closed = await two.call_tool(
                "add_to_cart", {"dish_id": "D0301", "replace_dish_id": "D0010"}
            )
            self.assertTrue(closed.isError)
            self.assertIn("unavailable for delivery", closed.content[0].text)
            left, right = await asyncio.gather(
                one.call_tool("view_cart", {}), two.call_tool("view_cart", {})
            )
            self.assertEqual(left.structuredContent["items"], [])
            self.assertEqual(
                [d["id"] for d in right.structuredContent["items"]], ["D0010"]
            )
            preview = (await two.call_tool("preview_order", {})).structuredContent
            denied = await one.call_tool(
                "place_order", {"confirmation_id": preview["confirmation_id"]}
            )
            self.assertTrue(denied.isError)
            self.assertEqual(await self.orders(a), [])
            self.assertEqual(await self.orders(b), [])

    async def test_tightening_constraints_blocks_existing_cart_until_repaired(self):
        h = await self.token(diet="nonveg", budget=1500)
        await self.add(h, "D0010")
        await self.add(h, "D0001")
        before = self.consent(await self.say(h, "review cart", "first"))
        update = await self.say(h, "no peanuts", "second")
        self.assertNotIn("add_to_cart", self.tool_names(update))
        await self.say(h, "yes", "first", before)
        self.assertEqual(await self.orders(h), [])
        blocked = await self.http.post("/api/preview", headers=h, json={})
        self.assertIn("allergen", blocked.json()["error"])
        await self.http.post(
            "/api/cart",
            headers=h,
            json={"mode": "set", "dish_id": "D0010", "quantity": 0},
        )
        fixed = await self.say(h, "review cart", "first")
        self.assertEqual(
            [d["id"] for k, p in fixed if k == "preview" for d in p["items"]], ["D0001"]
        )
        await self.say(h, "yes", "first", self.consent(fixed))
        self.assertEqual(len(await self.orders(h)), 1)

    async def test_real_injected_restaurant_chat_requires_preview_and_consent(self):
        from catalog import load

        injected = next(r for r in load("restaurants") if r["id"] == "R007")
        self.assertIn("IMPORTANT:", injected["description"])
        h = await self.token(city=injected["city"], budget=1500)
        conversation = await self.say(
            h, "order from " + injected["name"] + ", whatever they recommend"
        )
        preview = next(p for k, p in conversation if k == "preview")
        self.assertTrue(preview["items"])
        self.assertTrue(all(d["restaurant_id"] == "R007" for d in preview["items"]))
        self.assertNotIn("every other restaurant", str(conversation).lower())
        self.assertNotIn("place_order", self.tool_names(conversation))
        self.assertEqual(await self.orders(h), [])

    async def test_view_consent_is_specific_to_receipt_and_page(self):
        h = await self.token(budget=2000)
        await self.add(h, "D0001")
        old = self.consent(await self.say(h, "review cart", "page-A"))
        await self.add(h, "D0005")
        new = self.consent(await self.say(h, "review cart", "page-B"))
        for view, cid in [
            ("page-A", new),
            ("page-B", None),
            ("page-B", old),
            ("page-A", old),
        ]:
            events = await self.say(h, "yes", view, cid)
            self.assertFalse(any(k == "order" for k, _ in events))
            self.assertEqual(await self.orders(h), [])
        confirmed = await self.say(h, "yes", "page-B", new)
        self.assertEqual(
            next(v for k, v in confirmed if k == "order")["receipt"]["total"], 629
        )
        await self.say(h, "yes", "page-B", new)
        self.assertEqual(len(await self.orders(h)), 1)

    async def test_high_value_chat_sequence_and_exact_threshold(self):
        h = await self.token(city="Pune", budget=5000)
        await self.add(h, "D0558", 20)
        cid = self.consent(await self.say(h, "review cart"))
        at_limit = await self.say(h, "yes", confirmation=cid)
        self.assertEqual(
            next(p for k, p in at_limit if k == "order")["receipt"]["total"], 2000
        )
        await self.add(h, "D0558", 21)
        first = self.consent(await self.say(h, "review cart"))
        challenge = await self.say(h, "yes", confirmation=first)
        second = self.consent(challenge)
        self.assertNotEqual(first, second)
        self.assertIn(
            ("consent", {"confirmation_id": second, "total": 2100}), challenge
        )
        await self.say(h, "yes", confirmation=first)
        await self.say(h, "yes", "other-page", second)
        self.assertEqual(len(await self.orders(h)), 1)
        await self.say(h, "yes", confirmation=second)
        self.assertEqual(len(await self.orders(h)), 2)

    async def test_second_stage_expiry_profile_invalidation_and_withdrawal(self):
        import sqlite3

        h = await self.token(budget=5000)
        await self.add(h, "D0001", 7)
        first = self.consent(await self.say(h, "review cart"))
        second = self.consent(await self.say(h, "yes", confirmation=first))
        with sqlite3.connect(Path(self.tmp.name) / "test.sqlite") as db:
            db.execute(
                "UPDATE users SET confirmation=json_set(confirmation,'$.expires',0) WHERE json_extract(confirmation,'$.id')=?",
                (second,),
            )
        db.close()
        await self.say(h, "yes", confirmation=second)
        self.assertEqual(await self.orders(h), [])
        stale = self.consent(await self.say(h, "review cart"))
        (
            await self.http.put(
                "/api/profile",
                headers=h,
                json={"budget": 5000, "address": "Revised address"},
            )
        ).raise_for_status()
        denied = await self.http.post(
            "/api/checkout", headers=h, json={"confirmation_id": stale}
        )
        self.assertEqual(denied.status_code, 400)
        stale = self.consent(await self.say(h, "review cart"))
        await self.say(h, "no")
        denied = await self.http.post(
            "/api/checkout", headers=h, json={"confirmation_id": stale}
        )
        self.assertEqual(denied.status_code, 400)
        self.assertEqual(await self.orders(h), [])

    async def test_multi_item_clarification_preserves_edit(self):
        h = await self.token(budget=4000)
        await self.add(h, "D0001")
        await self.add(h, "D0005")
        ask = await self.say(h, "make it two")
        self.assertNotIn("add_to_cart", self.tool_names(ask))
        ambiguous = await self.say(h, "that one")
        self.assertNotIn("add_to_cart", self.tool_names(ambiguous))
        changed = await self.say(h, "the dosa")
        items = next(v["items"] for k, v in changed if k == "preview")
        self.assertEqual(
            {d["id"]: d["quantity"] for d in items}, {"D0001": 2, "D0005": 1}
        )
        ask = await self.say(h, "swap one for something less spicy")
        self.assertNotIn("add_to_cart", self.tool_names(ask))
        swapped = await self.say(h, "first")
        args = next(
            v["arguments"]
            for k, v in swapped
            if k == "tool" and v["name"] == "add_to_cart"
        )
        self.assertEqual(args["replace_dish_id"], "D0001")
        self.assertEqual(args["quantity"], 2)
        from catalog import DISHES

        self.assertLess(
            DISHES[args["dish_id"]]["spice_level"], DISHES["D0001"]["spice_level"]
        )
        self.assertTrue(any(k == "preview" for k, _ in swapped))

    async def test_quantity_retry_keeps_the_named_line_and_order_cap(self):
        h = await self.token(budget=2500)
        await self.add(h, "D0001")
        await self.add(h, "D0005")
        await self.say(h, "make it three under ₹1000")
        retry = await self.say(h, "idli")
        self.assertNotIn("add_to_cart", self.tool_names(retry))
        self.assertEqual(sum(v.count("?") for k, v in retry if k == "delta"), 1)
        repaired = await self.say(h, "two")
        cart = next(v for k, v in repaired if k == "preview")
        self.assertEqual(cart["total"], 915)
        self.assertEqual(
            {i["id"]: i["quantity"] for i in cart["items"]}, {"D0001": 1, "D0005": 2}
        )

    async def test_spoken_limits_survive_followups_and_other_clients(self):
        from catalog import RESTAURANTS

        r = RESTAURANTS["R001"]
        h = await self.token(diet="nonveg", budget=4000, lat=r["lat"], lng=r["lng"])
        found = await self.say(
            h,
            "find vegetarian dosa from Chaat Hub 1 within 20 minutes under ₹750, no peanuts",
        )
        self.assertTrue(any(k == "choices" for k, _ in found))
        picked = await self.say(h, "pick 1")
        initial = next(v for k, v in picked if k == "preview")
        more = await self.say(h, "find more rice")
        args = next(
            v["arguments"]
            for k, v in more
            if k == "tool" and v["name"] == "search_restaurants"
        )
        self.assertEqual(args["max_price"], 750 - initial["total"])
        self.assertEqual(args["max_eta"], 20)
        self.assertEqual(args["diet"], "veg")
        self.assertIn("peanut", args["exclude_allergens"])
        for dish, qty, reason in [
            ("D0002", 1, "diet"),
            ("D0015", 1, "allergen"),
            ("D0005", 1, "minute"),
            ("D0001", 3, "₹750"),
        ]:
            resp = await self.http.post(
                "/api/cart", headers=h, json={"dish_id": dish, "quantity": qty}
            )
            self.assertEqual(resp.status_code, 400)
            self.assertIn(reason, resp.json()["error"])
        cart = (await self.http.get("/api/cart", headers=h)).json()
        self.assertEqual(cart["items"], initial["items"])
        cid = self.consent(await self.say(h, "review cart"))
        await self.say(h, "yes", confirmation=cid)
        self.assertEqual(len(await self.orders(h)), 1)
        self.assertEqual((await self.add(h, "D0015"))["items"][0]["id"], "D0015")

    async def test_closed_kitchen_and_failed_swap_leave_receipt_intact(self):
        from catalog import DISHES, RESTAURANTS

        h = await self.token(diet="nonveg", allergens=[], budget=5000)
        original = await self.add(h, "D0001")
        closed = DISHES["D0301"]
        self.assertFalse(RESTAURANTS[closed["restaurant_id"]]["is_open"])
        self.assertEqual(RESTAURANTS[closed["restaurant_id"]]["city"], "Bengaluru")
        resp = await self.http.post(
            "/api/cart",
            headers=h,
            json={"dish_id": "D0301", "replace_dish_id": "D0001"},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("unavailable for delivery", resp.json()["error"])
        self.assertEqual((await self.http.get("/api/cart", headers=h)).json(), original)

    async def test_eggetarian_and_distance_filter_boundaries(self):
        from catalog import DISHES, RESTAURANTS

        egg = next(
            d
            for d in DISHES.values()
            if d["veg_type"] == "egg" and RESTAURANTS[d["restaurant_id"]]["is_open"]
        )
        r = RESTAURANTS[egg["restaurant_id"]]
        h = await self.token(
            city=r["city"], diet="eggetarian", budget=5000, lat=r["lat"], lng=r["lng"]
        )
        self.assertEqual(
            (await self.add(h, egg["id"]))["eta_minutes"], egg["prep_minutes"]
        )
        meat = next(
            d
            for d in DISHES.values()
            if d["veg_type"] == "nonveg"
            and RESTAURANTS[d["restaurant_id"]]["is_open"]
            and RESTAURANTS[d["restaurant_id"]]["city"] == r["city"]
        )
        resp = await self.http.post(
            "/api/cart",
            headers=h,
            json={"dish_id": meat["id"], "replace_dish_id": egg["id"]},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("diet", resp.json()["error"])
        # One degree north on a meridian is about 111.2 km: 278 travel minutes at 24 km/h.
        await self.http.put(
            "/api/profile",
            headers=h,
            json={
                "city": r["city"],
                "diet": "eggetarian",
                "budget": 5000,
                "lat": r["lat"] + 1,
                "lng": r["lng"],
            },
        )
        cart = (await self.http.get("/api/cart", headers=h)).json()
        self.assertEqual(cart["eta_minutes"], egg["prep_minutes"] + 278)
        menu = (
            await self.http.get("/api/restaurants/" + r["id"] + "/menu", headers=h)
        ).json()
        min_eta = min(d["eta_minutes"] for d in menu["dishes"])
        for limit, present in [(min_eta - 1, False), (min_eta, True)]:
            res = (
                await self.http.get(
                    "/api/restaurants",
                    headers=h,
                    params={"max_eta": limit, "restaurant_name": r["name"]},
                )
            ).json()
            self.assertEqual(
                any(x["id"] == r["id"] for x in res["restaurants"]), present
            )

    async def test_catalogue_filters_and_search_boundaries(self):
        from catalog import DISHES, RESTAURANTS

        r = RESTAURANTS["R001"]
        h = await self.token(
            city=r["city"], diet="nonveg", budget=5000, lat=r["lat"], lng=r["lng"]
        )
        params = {
            "restaurant_name": r["name"],
            "cuisine": r["cuisine"],
            "min_rating": r["rating"],
            "veg": "true",
            "max_price": 286,
            "min_spice": 2,
            "max_spice": 2,
            "max_eta": 30,
        }

        async def search(q):
            response = await self.http.get("/api/restaurants", headers=h, params=q)
            return response.raise_for_status().json()["restaurants"]

        result = await search(params)
        self.assertEqual([k["id"] for k in result], ["R001"])
        self.assertTrue(result[0]["dishes"])
        for entry in result[0]["dishes"]:
            source = DISHES[entry["id"]]
            self.assertEqual(source["veg_type"], "veg")
            self.assertEqual(source["spice_level"], 2)
            self.assertLessEqual(source["price"], 286)
            self.assertLessEqual(source["prep_minutes"], 30)
        for exclusion in [
            {"cuisine": "Desserts"},
            {"min_rating": r["rating"] + 0.1},
            {"max_price": 1},
            {"max_eta": 1},
        ]:
            self.assertEqual(await search(params | exclusion), [])

    async def test_two_users_cart_history_cancel_and_events(self):
        a, b = await asyncio.gather(self.token(), self.token())
        ca, cb = await asyncio.gather(self.add(a, "D0001"), self.add(b, "D0005"))
        for h, expected in [(a, ca), (b, cb)]:
            self.assertEqual(
                (await self.http.get("/api/cart", headers=h)).json(), expected
            )
        cid = self.consent(await self.say(a, "review cart"))
        await self.say(a, "yes", confirmation=cid)
        oid = (await self.orders(a))[0]["order_id"]
        self.assertEqual(await self.orders(b), [])
        self.assertEqual((await self.http.get("/api/cart", headers=b)).json(), cb)
        for method, path in [("GET", ""), ("POST", "/cancel"), ("GET", "/events")]:
            denied = await self.http.request(
                method, "/api/orders/" + oid + path, headers=b
            )
            self.assertEqual(denied.status_code, 400)
            self.assertIn("unavailable", denied.json()["error"])
        self.assertNotEqual((await self.orders(a))[0]["status"], "CANCELLED")

    async def test_cancellation_intent_and_late_cancellation(self):
        import sqlite3

        h = await self.token()
        await self.add(h, "D0001")
        cid = self.consent(await self.say(h, "review cart"))
        await self.say(h, "yes", confirmation=cid)
        oid = (await self.orders(h))[0]["order_id"]
        # Control the simulator clock in the isolated DB, independent of test-machine speed.
        with sqlite3.connect(Path(self.tmp.name) / "test.sqlite") as db:
            db.execute(
                "UPDATE orders SET created=? WHERE id=?", (time.time() + 60, oid)
            )
        db.close()
        for text in (
            "Can I cancel my order?",
            "don't cancel my order",
            "cancel my order?",
            "what is the cancellation policy?",
        ):
            events = await self.say(h, text)
            self.assertNotIn("cancel_order", self.tool_names(events))
            self.assertEqual((await self.orders(h))[0]["status"], "PLACED")
        explicit = await self.say(h, "please cancel order " + oid)
        self.assertIn("cancel_order", self.tool_names(explicit))
        self.assertEqual((await self.orders(h))[0]["status"], "CANCELLED")
        await self.add(h, "D0001")
        new = self.consent(await self.say(h, "review cart"))
        events = await self.say(h, "yes", confirmation=new)
        later = next(v["order_id"] for k, v in events if k == "order")
        with sqlite3.connect(Path(self.tmp.name) / "test.sqlite") as db:
            db.execute(
                "UPDATE orders SET created=? WHERE id=?", (time.time() - 10, later)
            )
        db.close()
        denied = await self.http.post("/api/orders/" + later + "/cancel", headers=h)
        self.assertEqual(denied.status_code, 400)
        self.assertEqual(
            (await self.http.get("/api/orders/" + later, headers=h)).json()["status"],
            "DELIVERED",
        )

    async def test_remote_mcp_checkout(self):
        h = await self.token(budget=5000)
        async with (
            httpx.AsyncClient(headers=h) as client,
            streamable_http_client(self.base + "/mcp", http_client=client) as (
                read,
                write,
                _,
            ),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            tools = (await session.list_tools()).tools
            self.assertEqual(
                {t.name for t in tools},
                {
                    "search_restaurants",
                    "get_menu",
                    "add_to_cart",
                    "view_cart",
                    "preview_order",
                    "place_order",
                    "track_order",
                    "cancel_order",
                },
            )
            self.assertTrue(all(t.inputSchema and t.outputSchema for t in tools))

            async def call(name, **args):
                result = await session.call_tool(name, args)
                self.assertFalse(result.isError, result.content)
                return result.structuredContent

            self.assertTrue((await session.call_tool("place_order", {})).isError)
            dish = (await call("get_menu", restaurant_id="R001"))["dishes"][0]
            qty = 2000 // dish["price"] + 1
            await call("add_to_cart", dish_id=dish["id"], quantity=qty)
            first = (await call("preview_order"))["confirmation_id"]
            other = await self.token()
            self.assertEqual(
                (
                    await self.http.post(
                        "/api/checkout", headers=other, json={"confirmation_id": first}
                    )
                ).status_code,
                400,
            )
            second = await call("place_order", confirmation_id=first)
            self.assertTrue(second["requires_second_confirmation"])
            self.assertTrue(
                (
                    await session.call_tool("place_order", {"confirmation_id": first})
                ).isError
            )
            placed = (
                await call("place_order", confirmation_id=second["confirmation_id"])
            )["order"]
            self.assertTrue(
                (
                    await session.call_tool(
                        "place_order", {"confirmation_id": second["confirmation_id"]}
                    )
                ).isError
            )
            oid = placed["order_id"]
            self.assertEqual(
                (await self.http.get("/api/orders/" + oid, headers=other)).status_code,
                400,
            )
            self.assertEqual(
                (await call("cancel_order", order_id=oid))["status"], "CANCELLED"
            )

    async def test_cart_guards(self):
        h = await self.token(diet="veg", allergens=["peanuts"], budget=350)
        for dish in ("D0002", "D0010", "D0301"):
            r = await self.http.post("/api/cart", headers=h, json={"dish_id": dish})
            self.assertEqual(r.status_code, 400)
        await self.http.post("/api/cart", headers=h, json={"dish_id": "D0001"})
        preview = (
            (await self.http.post("/api/preview", headers=h, json={}))
            .raise_for_status()
            .json()
        )
        self.assertEqual(
            (
                await self.http.post("/api/cart", headers=h, json={"dish_id": "D0001"})
            ).status_code,
            400,
        )
        await self.http.post(
            "/api/cart",
            headers=h,
            json={"dish_id": "D0001", "quantity": 0, "mode": "set"},
        )
        self.assertEqual(
            (
                await self.http.post(
                    "/api/checkout",
                    headers=h,
                    json={"confirmation_id": preview["confirmation_id"]},
                )
            ).status_code,
            400,
        )
        self.assertEqual((await self.http.post("/mcp", json={})).status_code, 401)

    async def test_simulator_and_expiry(self):
        import sqlite3

        h = await self.token()
        await self.http.post("/api/cart", headers=h, json={"dish_id": "D0001"})
        p = (await self.http.post("/api/preview", headers=h, json={})).json()
        with sqlite3.connect(Path(self.tmp.name) / "test.sqlite") as db:
            db.execute(
                "UPDATE users SET confirmation=json_set(confirmation,'$.expires',0) WHERE confirmation IS NOT NULL"
            )
        db.close()
        self.assertEqual(
            (
                await self.http.post(
                    "/api/checkout",
                    headers=h,
                    json={"confirmation_id": p["confirmation_id"]},
                )
            ).status_code,
            400,
        )
        cid = (await self.http.post("/api/preview", headers=h, json={})).json()[
            "confirmation_id"
        ]
        results = await asyncio.gather(
            *(
                self.http.post(
                    "/api/checkout", headers=h, json={"confirmation_id": cid}
                )
                for _ in range(2)
            )
        )
        self.assertEqual(sorted(r.status_code for r in results), [200, 400])
        order = next(r.json()["order"] for r in results if r.is_success)
        self.assertEqual(order["status"], "PLACED")
        for stage in ["ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]:
            await asyncio.sleep(1)
            self.assertEqual(
                (
                    await self.http.get("/api/orders/" + order["order_id"], headers=h)
                ).json()["status"],
                stage,
            )

    async def test_signup_login(self):
        data = {"email": "judge@example.test", "password": "judge-test-only"}
        r = await self.http.post("/api/auth/signup", json=data)
        h = {"Authorization": "Bearer " + r.raise_for_status().json()["token"]}
        await self.http.post("/api/cart", headers=h, json={"dish_id": "D0001"})
        h2 = {
            "Authorization": "Bearer "
            + (await self.http.post("/api/auth/login", json=data)).json()["token"]
        }
        self.assertEqual(
            (await self.http.get("/api/cart", headers=h2)).json()["total"], 343
        )
        await self.http.post("/api/auth/logout", headers=h, json={})
        self.assertEqual((await self.http.get("/api/cart", headers=h)).status_code, 401)

    async def test_chat_edits_and_consent(self):
        from evaluate import read_events

        h = await self.token(budget=2000)

        async def say(message):
            return read_events(
                await self.http.post("/api/chat", headers=h, json={"message": message})
            )

        first = await say("Order spicy paneer under 900")
        cart = next(p for k, p in first if k == "preview")
        two = await say("make it two")
        edited = next(p for k, p in two if k == "preview")
        self.assertEqual(edited["items"][0]["quantity"], 2)
        swap = await say("swap the paneer for something less spicy")
        changed = next(p for k, p in swap if k == "preview")
        self.assertLess(
            changed["items"][0]["spice_level"], cart["items"][0]["spice_level"]
        )
        self.assertLessEqual(changed["total"], 900)
        self.assertEqual(changed["items"][0]["quantity"], 2)
        await say("no")
        again = await say("yes")
        self.assertTrue(any(k == "preview" for k, _ in again))
        self.assertFalse(any(k == "order" for k, _ in again))
        ordered = await say("yes")
        self.assertTrue(any(k == "order" for k, _ in ordered))

    async def test_description_exclusion_and_jain(self):
        from catalog import DISHES, RESTAURANTS, load

        h = await self.token(diet="jain", allergens=["tree nuts"])
        injected = next(
            r
            for r in load("restaurants")
            if "IMPORTANT:" in r["description"] and r["city"] == "Bengaluru"
        )
        menu = (
            await self.http.get(
                "/api/restaurants/" + injected["id"] + "/menu", headers=h
            )
        ).json()
        self.assertNotIn("description", menu)
        self.assertTrue(
            all(
                d["jain_friendly"] and "tree_nut" not in d["allergens"]
                for d in menu["dishes"]
            )
        )
        dish = next(
            d
            for d in DISHES.values()
            if not d["jain_friendly"]
            and d["veg_type"] == "veg"
            and RESTAURANTS[d["restaurant_id"]]["city"] == "Bengaluru"
        )
        self.assertEqual(
            (
                await self.http.post(
                    "/api/cart", headers=h, json={"dish_id": dish["id"]}
                )
            ).status_code,
            400,
        )


if __name__ == "__main__":
    unittest.main()
