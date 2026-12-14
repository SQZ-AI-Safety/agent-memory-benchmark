"""Mem0 public-API contracts; no embedder download or model inference is mocked as live validation."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from memory_bench.memory import mem0 as backend
from memory_bench.memory.mem0 import Mem0MemoryProvider
from memory_bench.models import Document
from memory_bench.experiments.runtime import ExperimentRuntime


def native_record(memory_id="native-1", *, user_id="alice", text="An inferred fact", metadata=None):
    return {"id": memory_id, "user_id": user_id, "memory": text,
            "metadata": metadata or {}, "created_at": "2026-12-08T10:00:00Z"}


class Mem0ExperimentTests(unittest.TestCase):
    def setUp(self):
        self.native = Mock()
        self.provider = Mem0MemoryProvider()
        self.provider._memory = self.native

    def test_original_gemini_and_local_embedding_configuration_are_preserved(self):
        with (patch.dict("os.environ", {}, clear=True),
              patch.object(backend, "QdrantClient"), patch.object(backend.Memory, "from_config") as factory):
            self.provider._build_memory("/case/qdrant")
        config = factory.call_args.args[0]
        self.assertEqual(config["llm"], {"provider": "gemini", "config": {"model": "gemini-2.5-flash", "temperature": 0.0}})
        self.assertEqual(config["embedder"]["provider"], "huggingface")
        self.assertEqual(config["embedder"]["config"]["model"], "multi-qa-MiniLM-L6-cos-v1")
        self.assertEqual(config["embedder"]["config"]["embedding_dims"], 384)
        self.assertEqual(config["history_db_path"], "/case/qdrant/mem0-history.sqlite3")

    def test_explicit_compatible_llm_settings_and_secret_free_provenance(self):
        environment = {"AMB_MEMORY_BASE_URL": "http://model.invalid/v1", "AMB_MEMORY_MODEL": "test-model",
                       "AMB_MEMORY_API_KEY": "private-test-key"}
        with (patch.dict("os.environ", environment, clear=True),
              patch.object(backend, "QdrantClient"), patch.object(backend.Memory, "from_config") as factory):
            self.provider._build_memory("/case/qdrant")
            provenance = Mem0MemoryProvider.configuration()
        llm = factory.call_args.args[0]["llm"]
        self.assertEqual(llm["provider"], "openai")
        self.assertEqual(llm["config"]["openai_base_url"], environment["AMB_MEMORY_BASE_URL"])
        self.assertEqual(llm["config"]["api_key"], "private-test-key")
        self.assertEqual(provenance["llm_model"], "test-model")
        self.assertNotIn("private-test-key", json.dumps(provenance))
        self.assertNotIn("api_key", json.dumps(provenance))

    def test_partial_compatible_config_and_openrouter_override_fail_explicitly(self):
        with patch.dict("os.environ", {"AMB_MEMORY_MODEL": "test"}, clear=True):
            with self.assertRaisesRegex(ValueError, "AMB_MEMORY_BASE_URL"):
                Mem0MemoryProvider.configuration()
        environment = {"AMB_MEMORY_BASE_URL": "http://model.invalid/v1", "AMB_MEMORY_MODEL": "test",
                       "AMB_MEMORY_API_KEY": "private", "OPENROUTER_API_KEY": "other-private"}
        with patch.dict("os.environ", environment, clear=True):
            with self.assertRaisesRegex(ValueError, "OPENROUTER_API_KEY"):
                Mem0MemoryProvider.configuration()

    def test_existing_ingest_uses_original_native_messages_and_default_namespace(self):
        messages = [{"role": "assistant", "content": "Previous dialogue"}]
        self.provider.ingest([Document("source", "original", messages=messages)])
        self.native.add.assert_called_once_with(messages=messages, user_id=self.provider._default_user_id,
                                                metadata={"doc_id": "source"})

    def test_append_returns_native_inferred_content_and_ids_not_supplied_document(self):
        self.native.add.return_value = {"results": [
            {"id": "native-a", "event": "ADD"}, {"id": "native-b", "event": "UPDATE"},
            {"id": "removed", "event": "DELETE"}]}
        metadata = {"doc_id": "input-id", "tags": ["fact"], "filename": "Profile"}
        records = {"native-a": native_record("native-a", text="Inferred preference", metadata=metadata),
                   "native-b": native_record("native-b", text="Updated existing fact", metadata=metadata)}
        self.native.get.side_effect = records.__getitem__
        stored = self.provider.append([Document("input-id", "Long incoming conversation", "alice", tags=["fact"], filename="Profile")])
        self.assertEqual([doc.id for doc in stored], ["native-a", "native-b"])
        self.assertEqual([doc.content for doc in stored], ["Inferred preference", "Updated existing fact"])
        self.assertEqual(stored[0].tags, ["fact"])
        self.assertEqual(stored[0].filename, "Profile")
        self.assertEqual(stored[0].source_ids, ["input-id"])
        self.native.add.assert_called_once_with(messages=[{"role": "user", "content": "Long incoming conversation"}],
            user_id="alice", metadata=metadata, infer=True)

    def test_zero_extracted_memories_are_not_replaced_by_wrapper_copies(self):
        self.native.add.return_value = {"results": []}
        self.assertEqual(self.provider.append([Document("source", "Nothing durable", "alice")]), [])
        self.native.get.assert_not_called()
        self.native.vector_store.insert.assert_not_called()
        with tempfile.TemporaryDirectory() as directory:
            runtime = ExperimentRuntime(root=directory, memory=self.provider, user_id="alice",
                                        agent=None, judge=None, system_prompt="Test")
            self.assertEqual(runtime.remember("Nothing durable"), {"id": None, "ids": [], "saved": False})
            self.assertEqual(runtime.writes, [])

    def test_later_native_delete_removes_record_from_batch_write_result(self):
        self.native.add.side_effect = [{"results": [{"id": "one", "event": "ADD"}]},
                                       {"results": [{"id": "one", "event": "DELETE"}]}]
        result = self.provider.append([Document("source-a", "First", "alice"), Document("source-b", "Second", "alice")])
        self.assertEqual(result, [])
        self.native.get.assert_not_called()

    def test_skill_uses_native_procedural_generation_with_scoped_metadata(self):
        self.native.add.return_value = {"results": [{"id": "skill-id", "event": "ADD"}]}
        self.native.get.return_value = native_record("skill-id", text="Native generated procedure",
            metadata={"doc_id": "input", "tags": ["skill"], "filename": "Report workflow"})
        result = self.provider.append([Document("input", "DSH supplied procedure", "alice",
                                               tags=["skill"], filename="Report workflow")])
        kwargs = self.native.add.call_args.kwargs
        self.assertTrue(kwargs["infer"])
        self.assertEqual(kwargs["agent_id"], "alice")
        self.assertEqual(kwargs["user_id"], "alice")
        self.assertEqual(kwargs["memory_type"], "procedural_memory")
        self.assertEqual(result[0].content, "Native generated procedure")
        self.assertEqual(result[0].tags, ["skill"])

    def test_inspect_expands_native_limit_and_preserves_memory_kind(self):
        records = [native_record(str(i), metadata={"tags": ["summary"], "filename": "Episode"}) for i in range(103)]
        self.native.get_all.side_effect = lambda *, user_id, limit: {"results": records[:limit]}
        result = self.provider.inspect("alice")
        self.assertEqual(len(result), 103)
        self.assertEqual([call.kwargs["limit"] for call in self.native.get_all.call_args_list], [100, 200])
        self.assertTrue(all(call.kwargs["user_id"] == "alice" for call in self.native.get_all.call_args_list))
        self.assertEqual(result[-1].tags, ["summary"])
        self.assertEqual(result[-1].filename, "Episode")

    def test_incomplete_inspection_and_duplicate_ids_raise_instead_of_truncating(self):
        self.native.get_all.return_value = {"results": [native_record("one"), native_record("two")]}
        with patch.object(backend, "_MAX_INSPECT_RECORDS", 2):
            with self.assertRaisesRegex(ValueError, "completeness is unknown"):
                self.provider.inspect("alice")
        self.native.get_all.return_value = {"results": [native_record("one"), native_record("one")]}
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.provider.inspect("alice")

    def test_namespace_is_required_and_native_scope_mismatch_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "explicit user_id"):
            self.provider.append([Document("input", "fact")])
        with self.assertRaisesRegex(ValueError, "namespace"):
            self.provider.inspect("")
        self.native.get_all.return_value = {"results": [native_record(user_id="bob")]}
        with self.assertRaisesRegex(ValueError, "namespace"):
            self.provider.inspect("alice")
        self.native.add.return_value = {"results": [{"id": "wrong-user", "event": "ADD"}]}
        self.native.get.return_value = native_record("wrong-user", user_id="bob")
        with self.assertRaisesRegex(ValueError, "namespace"):
            self.provider.append([Document("input", "fact", "alice")])

    def test_delete_checks_native_ownership_before_calling_unscoped_delete(self):
        self.native.get.return_value = native_record(user_id="bob")
        with self.assertRaisesRegex(ValueError, "namespace"):
            self.provider.delete("native-1", "alice")
        self.native.delete.assert_not_called()
        self.native.get.return_value = native_record()
        self.provider.delete("native-1", "alice")
        self.native.delete.assert_called_once_with("native-1")
        self.native.get.return_value = None
        with self.assertRaises(KeyError):
            self.provider.delete("missing", "alice")

    def test_retrieval_preserves_existing_text_format_with_new_metadata_fields(self):
        record = native_record(text="Launch Monday", metadata={"tags": ["skill"], "filename": "Launch plan"})
        record["score"] = 0.75
        self.native.search.return_value = {"results": [record]}
        documents, raw = self.provider.retrieve("launch", user_id="alice")
        self.assertIn("Launch Monday\nscore: 0.750\ncreated:", documents[0].content)
        self.assertEqual(documents[0].tags, ["skill"])
        self.assertEqual(documents[0].filename, "Launch plan")
        self.assertEqual(raw, {"results": [record]})
        self.native.search.assert_called_once_with("launch", user_id="alice", limit=self.provider.k)

    def test_cleanup_releases_native_handles_without_deleting_persistent_state(self):
        self.provider.cleanup()
        self.native.vector_store.client.close.assert_called_once()
        self.native.db.close.assert_called_once()
        self.native.delete_all.assert_not_called()
        self.assertIsNone(self.provider._memory)
        self.provider.cleanup()

    def test_failed_native_initialization_releases_client(self):
        with (patch.dict("os.environ", {}, clear=True),
              patch.object(backend, "QdrantClient") as client,
              patch.object(backend.Memory, "from_config", side_effect=RuntimeError("init failed"))):
            with self.assertRaisesRegex(RuntimeError, "init failed"):
                self.provider._build_memory("/case/qdrant")
        client.return_value.close.assert_called_once()

    def test_native_stores_can_coexist_and_reopen_without_sharing_memories(self):
        # Real Mem0/Qdrant storage, with only embedding and model inference stubbed.
        embedder = Mock()
        embedder.embed.return_value = [1.0] + [0.0] * 383
        first, second = Mem0MemoryProvider(), Mem0MemoryProvider()
        with (tempfile.TemporaryDirectory() as directory,
              patch.dict("os.environ", {}, clear=True),
              patch("mem0.memory.main.EmbedderFactory.create", return_value=embedder),
              patch("mem0.memory.main.LlmFactory.create"),
              patch("mem0.memory.main.capture_event")):
            root = Path(directory)
            try:
                first.prepare(root / "first")
                second.prepare(root / "second")
                for provider in (first, second):
                    native = provider._memory
                    self.assertIs(native.vector_store.client, native._telemetry_vector_store.client)
                first._memory.add("Prefers dark mode", user_id="alice", infer=False)
                self.assertEqual([doc.content for doc in first.inspect("alice")], ["Prefers dark mode"])
                self.assertEqual(second.inspect("alice"), [])
                first.cleanup()
                first.prepare(root / "first", reset=False)
                self.assertEqual([doc.content for doc in first.inspect("alice")], ["Prefers dark mode"])
                self.assertEqual(second.inspect("alice"), [])
            finally:
                first.cleanup()
                second.cleanup()

    def test_unreliable_edit_and_snapshot_capabilities_are_not_advertised(self):
        self.assertEqual(self.provider.capabilities, frozenset({"append", "inspect", "delete"}))
        with self.assertRaises(NotImplementedError):
            self.provider.update(Document("id", "new text", "alice"))
        with self.assertRaises(NotImplementedError):
            self.provider.snapshot("alice")


if __name__ == "__main__":
    unittest.main()
