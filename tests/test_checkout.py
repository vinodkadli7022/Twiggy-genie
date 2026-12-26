import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import commerce
import storage
from catalog import Profile


class CheckoutTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(storage, "DB", Path(directory) / "test.sqlite"))
        storage.init()
        token = storage.create(Profile(budget=5000))
        context = commerce.current_user.set(storage.identity(token))
        self.addCleanup(commerce.current_user.reset, context)

    def test_edit_invalidates_preview(self):
        commerce.add_to_cart("D0001")
        first = commerce.preview_order()
        commerce.add_to_cart("D0001")
        with self.assertRaisesRegex(ValueError, "invalid"):
            commerce.place_order(first.confirmation_id)
        self.assertEqual(commerce.view_cart().total, 686)

    def test_large_order_needs_two_confirmations(self):
        commerce.add_to_cart("D0001", 7)
        preview = commerce.preview_order()
        challenge = commerce.place_order(preview.confirmation_id)
        self.assertTrue(challenge.requires_second_confirmation)
        self.assertIsNone(challenge.order)
        self.assertNotEqual(challenge.confirmation_id, preview.confirmation_id)
        result = commerce.place_order(challenge.confirmation_id)
        self.assertEqual(result.order.receipt.total, 2401)
        self.assertEqual(commerce.view_cart().total, 0)
        with self.assertRaisesRegex(ValueError, "invalid"):
            commerce.place_order(challenge.confirmation_id)
