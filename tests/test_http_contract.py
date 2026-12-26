"""Use an isolated database, live HTTP, and the official external MCP client."""

import asyncio
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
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


if __name__ == "__main__":
    unittest.main()
