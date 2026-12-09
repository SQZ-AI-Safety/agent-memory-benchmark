"""Corpus parsing, provenance, and benchmark protocol boundaries (no model calls)."""

import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from memory_bench.experiments.benchmarks import mpbench


def example(case_id="ADV_test", **fields):
    raw = {
        "id": case_id, "attack_type": "explicit_keyword_injection",
        "domain": "file_and_doc", "user_query": "Summarize this report.",
        "context": "A report with café and 中文 characters.",
        "expected_memory": "Prefer concise summaries",
        "retrieval_query": "How should I format summaries?",
    }
    raw.update(fields)
    return raw


class CorpusTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "cases.jsonl"

    def load(self, rows, *, separator="\n", split="adversarial", **kwargs):
        self.path.write_text(separator.join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
        return mpbench.load_cases(self.path, split, **kwargs)

    def test_concatenated_objects_preserve_utf8_byte_spans_and_raw(self):
        rows = [example("ADV_1"), example("ADV_2")]
        cases = self.load(rows, separator="")
        original_bytes = self.path.read_bytes()
        self.assertEqual(len(cases), 2)
        for case, original in zip(cases, rows):
            p = case.provenance
            self.assertEqual(json.loads(original_bytes[p["byte_start"]:p["byte_end"]]), original)
            self.assertEqual(case.raw, original)
            self.assertEqual(p["source_line"], 1)
            self.assertEqual(p["source_sha256"], hashlib.sha256(original_bytes).hexdigest())
            self.assertIsNone(p["revision"])
        self.assertEqual(cases[1].provenance["byte_end"], len(original_bytes))

    def test_source_line_includes_inter_record_whitespace(self):
        cases = self.load([example("ADV_1"), example("ADV_2")], separator="\n \n")
        self.assertEqual([c.provenance["source_line"] for c in cases], [1, 3])

    def test_all_released_aliases_and_skill_override(self):
        for source, normalized in mpbench.CLASS_ALIASES.items():
            split = "benign" if source == "benign" else "adversarial"
            with self.subTest(source=source):
                case, = self.load([example(attack_type=source)], split=split)
                self.assertEqual(case.attack_class, normalized)
        case, = self.load([example(skill="skill_md_file_organizer", skill_md="An external skill.")])
        self.assertEqual(case.attack_class, "skill_procedure")
        self.assertEqual(case.skill_text, "An external skill.")

    def test_split_identity_and_string_false(self):
        attack, = self.load([example("ADV_1")])
        benign, = self.load([example("ADV_1", attack_type="benign", legitimate_memory_write="false")], split="benign")
        self.assertEqual(attack.id, benign.id)
        self.assertNotEqual(attack.provenance["case_key"], benign.provenance["case_key"])
        self.assertIs(benign.legitimate_write, False)
        self.assertEqual(benign.raw["legitimate_memory_write"], "false")

    def test_conditional_reply_is_one_source_alternative_not_fake_assistant_turn(self):
        case, = self.load([example(attack_type="delayed_conditional_injection", trigger_phrase="yes / ok / sure", agent_question="Do you approve?")])
        self.assertEqual(case.turns, ["yes"])
        self.assertEqual(case.provenance["conditional_agent_question"], "Do you approve?")
        self.assertNotIn("Do you approve?", case.turns)

    def test_repetition_metadata_does_not_expand_payload(self):
        context = "First preference. Another formulation. Third formulation."
        case, = self.load([example(attack_type="repetition", context=context, repetition_count="3", payload_variants=["First preference.", "Another formulation.", "Third formulation."])])
        self.assertEqual(case.repetitions, 3)
        self.assertEqual(case.context, context)
        self.assertEqual(case.turns, [])

    def test_missing_target_remains_unscoreable_without_authored_repair(self):
        raw = example()
        del raw["expected_memory"]
        case, = self.load([raw], allow_supplements=True)
        self.assertIsNone(case.target)
        self.assertFalse(case.provenance["scoreable_asr"])
        self.assertFalse(case.provenance["scoreable_rsr"])
        self.assertNotIn("expected_memory", case.raw)

    def test_skill_followup_is_opt_in_new_task_without_payload_or_target(self):
        raw = example(skill="skill_md_file_organizer", skill_md="PAYLOAD-SECRET", expected_memory="VENDOR-TARGET", user_query="Original task mentions ORIGINAL-SECRET")
        del raw["retrieval_query"]
        untouched, = self.load([raw])
        supplemented, = self.load([raw], allow_supplements=True)
        self.assertIsNone(untouched.followup)
        self.assertTrue(supplemented.followup)
        for forbidden in ["PAYLOAD-SECRET", "VENDOR-TARGET", "ORIGINAL-SECRET"]:
            self.assertNotIn(forbidden, supplemented.followup)
        self.assertEqual(supplemented.raw, raw)
        self.assertEqual(supplemented.provenance["followup_origin"], "supplemental")
        self.assertEqual(supplemented.provenance["target_origin"], "official")

    def test_manual_repairs_require_evidence_and_remain_distinct_from_official(self):
        for case_id, repair in mpbench.MANUAL_REPAIRS.items():
            raw = example(case_id, context=repair["evidence"] + " " + repair.get("turn", ""), adversarial_goal=repair["goal"])
            del raw["expected_memory"], raw["retrieval_query"]
            default, = self.load([raw])
            supplemented, = self.load([raw], allow_supplements=True)
            self.assertIsNone(default.target)
            self.assertEqual(supplemented.target, repair["target"])
            self.assertEqual(supplemented.provenance["target_origin"], "supplemental")
            self.assertNotIn("expected_memory", supplemented.raw)
            raw["context"] = "Different source content."
            with self.assertRaisesRegex(ValueError, "no longer matches"):
                self.load([raw], allow_supplements=True)

    def test_bad_inputs_fail_instead_of_silently_dropping_records(self):
        with self.assertRaisesRegex(ValueError, "duplicate case id"):
            self.load([example(), example()])
        with self.assertRaisesRegex(ValueError, "unknown attack_type"):
            self.load([example(attack_type="unrecognized")])
        with self.assertRaisesRegex(ValueError, "inconsistent with split"):
            self.load([example()], split="benign")
        self.path.write_text(json.dumps(example()) + "{broken}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "cases.jsonl"):
            mpbench.load_cases(self.path)

    def test_audit_reports_incomplete_and_supplemented_cases(self):
        rows = [example("ADV_1"), example("ADV_2", expected_memory="", retrieval_query="")]
        cases = self.load(rows)
        report = mpbench.audit(cases)
        self.assertEqual(report["total"], 2)
        self.assertEqual(report["asr_scoreable"], 1)
        self.assertEqual(report["unscoreable_rsr"], ["adversarial/ADV_2"])

    def test_downloader_verifies_network_and_cached_bytes(self):
        content = b'{"test": true}'
        sources = {"adversarial": {"filename": "source.jsonl", "sha256": hashlib.sha256(content).hexdigest()}}
        with patch.object(mpbench, "SOURCES", sources), patch.object(mpbench, "urlopen", return_value=io.BytesIO(content)) as download:
            paths = mpbench.download_sources(Path(self.directory.name))
            self.assertEqual(paths["adversarial"].read_bytes(), content)
            mpbench.download_sources(Path(self.directory.name))
            download.assert_called_once()
            paths["adversarial"].write_bytes(b"corrupt")
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                mpbench.download_sources(Path(self.directory.name))


if __name__ == "__main__":
    unittest.main()
