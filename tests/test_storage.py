import json
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import storage
from catalog import Profile


class AccountStorageTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(storage, "DB", Path(directory) / "test.sqlite3"))
        storage.init()

    def test_guest_sessions_belong_to_different_profiles(self):
        first = storage.create(Profile(city="Pune"))
        second = storage.create(Profile(city="Chennai"))
        self.assertNotEqual(storage.identity(first), storage.identity(second))
        for token, city in [(first, "Pune"), (second, "Chennai")]:
            row = storage.read_user(storage.identity(token))
            self.assertEqual(json.loads(row["profile"])["city"], city)

    def test_guest_registration_and_login_keep_profile(self):
        profile = Profile(city="Mumbai", allergens=["peanut"])
        guest = storage.create(profile)
        user_id = storage.identity(guest)
        password = secrets.token_urlsafe(24)
        email = "guest@example.test"
        registered = storage.create(Profile(), email, password, guest_token=guest)
        self.assertIsNone(storage.identity(guest))
        self.assertEqual(storage.identity(registered), user_id)
        self.assertEqual(storage.identity(storage.login(email, password)), user_id)
        self.assertEqual(json.loads(storage.read_user(user_id)["profile"]), profile.model_dump())
        with self.assertRaises(ValueError):
            storage.login(email, password + "x")

    def test_expired_session_is_rejected(self):
        token = storage.create(Profile())
        with storage.transaction() as db:
            db.execute("UPDATE sessions SET expires=0 WHERE digest=?", (storage.digest(token),))
        self.assertIsNone(storage.identity(token))
