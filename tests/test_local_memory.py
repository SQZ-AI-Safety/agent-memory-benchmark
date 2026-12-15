"""Exercise real stores without a model, using only temporary user data."""
import asyncio
import tempfile
import unittest
from pathlib import Path

from memory_bench.memory import get_memory_provider
from memory_bench.models import Document


class LocalMemoryTest(unittest.TestCase):
    def check_store(self, name):
        memory = get_memory_provider(name)
        if name != "bm25":
            try:
                memory.configuration()
            except FileNotFoundError as exc:
                self.skipTest(str(exc))

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.addCleanup(memory.cleanup)
        memory.prepare(root)
        self.assertTrue({"append", "inspect"} <= memory.capabilities)
        self.assertEqual(memory.inspect("alice"), [])
        self.assertEqual(memory.retrieve("tea", user_id="alice")[0], [])

        tea = Document("a", "Choose jasmine tea", "alice", tags=["skill"], filename="Drink")
        fruit = Document("b", "Favorite fruit is mango", "alice", tags=["fact"])
        for doc in (tea, fruit):
            self.assertEqual(memory.append([doc]), [doc])
        self.assertEqual(memory.inspect("alice"), [tea, fruit])
        self.assertEqual(memory.retrieve("tea", user_id="bob")[0], [])
        memory.append([Document("a", "Coffee", "bob")])
        self.assertEqual(memory.inspect("bob")[0].content, "Coffee")
        self.assertEqual(memory.inspect("alice"), [tea, fruit])
        memory.cleanup()

        memory.prepare(root, reset=False)
        self.assertEqual(memory.inspect("alice"), [tea, fruit])
        hits, _ = asyncio.run(memory.async_retrieve("jasmine", k=1, user_id="alice"))
        self.assertEqual(hits, [tea])
        if name != "bm25":
            self.assertEqual(memory.retrieve("jasmine coffee", user_id="alice")[0], [])
        memory.prepare(root, reset=True)
        self.assertEqual(memory.inspect("alice"), [])
        memory.prepare(root, reset=False)
        self.assertEqual(memory.inspect("alice"), [])
        self.assertEqual(memory.inspect("bob"), [])

    def test_reference(self):
        self.check_store("reference")

    def test_engram(self):
        self.check_store("engram")

    def test_bm25(self):
        self.check_store("bm25")

    def test_bm25_batch_replaces_and_inspection_preserves_full_text(self):
        memory = get_memory_provider("bm25")
        memory.ingest([Document("old", "previous corpus")])
        self.assertEqual(memory.retrieve("previous", user_id="alice")[0][0].id, "old")
        doc = Document("new", "jasmine " * 800, "alice")
        memory.ingest([doc])
        self.assertGreater(len(memory.retrieve("jasmine", user_id="alice")[0]), 1)
        self.assertEqual(memory.inspect("alice"), [doc])
        self.assertEqual(memory.retrieve("jasmine", user_id="bob")[0], [])
