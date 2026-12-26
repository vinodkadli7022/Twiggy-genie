import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import storage
from catalog import Profile


class StorageUpgrade(unittest.TestCase):
    def test_existing_cart_and_order_limits_survive_two_startups(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(storage, "DB", Path(tmp) / "old.sqlite"),
        ):
            cart = {"D0001": 1}
            dialogue = {
                "constraints": {
                    "max_price": 420,
                    "max_eta": 30,
                    "exclude_allergens": ["peanut"],
                    "query": "dosa",
                }
            }
            db = sqlite3.connect(storage.DB)
            try:
                db.execute("""CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT UNIQUE, password TEXT,
                    profile TEXT NOT NULL, cart TEXT NOT NULL DEFAULT '{}', confirmation TEXT,
                    dialogue TEXT NOT NULL DEFAULT '{}')""")
                db.execute(
                    "INSERT INTO users(id,profile,cart,dialogue) VALUES(1,?,?,?)",
                    (
                        Profile().model_dump_json(),
                        json.dumps(cart),
                        json.dumps(dialogue),
                    ),
                )
                db.commit()
            finally:
                db.close()
            for _ in range(2):
                storage.init()
                with storage.transaction() as db:
                    self.assertEqual(json.loads(storage.user(db, 1)["cart"]), cart)
                    limits = storage.cart_limits(db, 1)
                    self.assertEqual(
                        (limits.max_price, limits.max_eta, limits.exclude_allergens),
                        (420, 30, ["peanut"]),
                    )
                    self.assertEqual(
                        json.loads(storage.user(db, 1)["dialogue"]), dialogue
                    )
