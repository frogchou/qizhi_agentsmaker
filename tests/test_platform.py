import tempfile
import unittest
from pathlib import Path
from studio import Store, ApiError


class StoreTests(unittest.TestCase):
    def test_archive_does_not_erase_candidate_history(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(Path(root))
            store.create({"agentId":"quote-check","displayName":"报价","version":"1.0.0","description":"核对报价"})
            self.assertEqual(store.list()[0]["displayName"], "报价")
            store.archive("quote-check")
            self.assertEqual(store.list(), [])
            with self.assertRaises(ApiError):
                store.create({"agentId":"quote-check","displayName":"另一项目","version":"1.0.0","description":"检查"})
