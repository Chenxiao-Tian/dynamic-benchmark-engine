"""Finite workflow/security regressions, not independent human review evidence."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from totem_bench import temporal_review as review
from totem_bench.temporal_context import respond
from totem_bench.temporal_fixtures import load_fixtures
from totem_bench.temporal_protocol import visible


class TemporalReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.episode = load_fixtures()["episodes"][0]
        self.session = self.root / "private-session"
        result = review.create_session(self.session, self.episode["public_id"], reviewer_id="automated-test",
                                       reviewer_kind="automated", prior_exposure="Test uses public reference reducer")
        self.anchor = result["session_sha256"]
        self.last = None

    def packet(self, index=0, out=None):
        out = out or self.root / f"packet-{index}"
        review.export_packet(self.session, self.anchor, out, index, last_receipt_sha256=self.last)
        return out, json.loads((out / "request.json").read_text())

    def answer(self, packet, request, output=None):
        answer = json.loads((packet / "answer-template.json").read_text())
        answer.update(output or respond(request))
        path = self.root / f"answer-{request['checkpoint_index']}.json"
        path.write_text(json.dumps(answer, ensure_ascii=False, indent=4) + "\n")
        return path

    def finish(self):
        receipts = []
        for index in range(len(self.episode["checkpoints"])):
            packet, request = self.packet(index)
            path = self.answer(packet, request)
            raw = path.read_bytes()
            receipt = review.submit_answer(self.session, self.anchor, path, last_receipt_sha256=self.last)
            self.last = receipt["receipt_sha256"]
            self.assertEqual((self.session / "responses" / f"{index:03d}.json").read_bytes(), raw)
            self.assertEqual(receipt["response_sha256"], hashlib.sha256(raw).hexdigest())
            receipts.append(receipt)
        return receipts

    def test_full_sequential_workflow_preserves_answers_and_delays_reveal(self):
        receipts = self.finish()
        for left, right in zip(receipts, receipts[1:]):
            self.assertEqual(right["previous_receipt_sha256"], left["receipt_sha256"])
            self.assertLessEqual(left["sealed_at"], right["sealed_at"])
        verified = review.verify_session(self.session, self.anchor, last_receipt_sha256=self.last)
        self.assertEqual(verified["submitted_checkpoints"], 3)
        self.assertEqual(verified["latest_receipt_sha256"], receipts[-1]["receipt_sha256"])
        self.assertIsNone(verified["next_checkpoint"])
        self.assertFalse(verified["revealed"])
        result = review.reveal(self.session, self.anchor, self.root / "stage-B", last_receipt_sha256=self.last)
        self.assertEqual(result["G1"], "pending")
        self.assertEqual(result["independent_human_reviews"], 0)
        self.assertFalse(result["human_identity_verified"])
        grade = json.loads((self.root / "stage-B/assessments.private.json").read_text())
        self.assertTrue(grade["all_checkpoints_passed"])
        self.assertTrue(review.verify_session(self.session, self.anchor, last_receipt_sha256=self.last)["revealed"])
        with self.assertRaises(ValueError):
            review.reveal(self.session, self.anchor, self.root / "second-reveal", last_receipt_sha256=self.last)

    def test_all_ten_episodes_project_only_current_delta_and_own_memory(self):
        for episode in load_fixtures()["episodes"]:
            session = self.root / episode["public_id"]
            anchor = review.create_session(session, episode["public_id"], reviewer_kind="automated")["session_sha256"]
            delivered, memory, last = set(), {}, None
            for index, checkpoint in enumerate(episode["checkpoints"]):
                packet = self.root / f"{episode['public_id']}-packet-{index}"
                review.export_packet(session, anchor, packet, index, last_receipt_sha256=last)
                request = json.loads((packet / "request.json").read_text())
                self.assertEqual(set(request), {"protocol", "episode_id", "checkpoint_index", "as_of", "brief", "delta", "memory"})
                self.assertEqual(request["memory"], memory)
                expected = [e for e in episode["events"] if visible(e, checkpoint["as_of"]) and e["id"] not in delivered]
                self.assertEqual(request["delta"], expected)
                delivered.update(e["id"] for e in request["delta"])
                manifest = json.loads((packet / "manifest.json").read_text())
                self.assertEqual({x.name for x in packet.iterdir()}, {"request.json", "answer-template.json", "README.md", "manifest.json"})
                for name, digest in manifest["files"].items():
                    self.assertEqual(hashlib.sha256((packet / name).read_bytes()).hexdigest(), digest)
                output = respond(request)
                memory = output["memory"]
                answer = json.loads((packet / "answer-template.json").read_text())
                answer.update(output)
                response = self.root / "response.json"
                response.write_text(json.dumps(answer))
                last = review.submit_answer(session, anchor, response, last_receipt_sha256=last)["receipt_sha256"]
            revealed = self.root / f"{episode['public_id']}-B"
            review.reveal(session, anchor, revealed, last_receipt_sha256=last)
            grade = json.loads((revealed / "assessments.private.json").read_text())
            self.assertTrue(grade["all_checkpoints_passed"])

    def test_memory_is_reviewers_opaque_object_without_reference_repair(self):
        packet, request = self.packet()
        output = respond(request)
        output["memory"] = {"reviewer_note": "I deliberately retain only this"}
        self.last = review.submit_answer(self.session, self.anchor, self.answer(packet, request, output))["receipt_sha256"]
        _, second = self.packet(1)
        self.assertEqual(second["memory"], output["memory"])
        self.assertNotIn("events", second["memory"])

    def test_skipping_early_reveal_duplicate_and_overwrite_are_rejected(self):
        with self.assertRaises(ValueError):
            review.export_packet(self.session, self.anchor, self.root / "skip", 1)
        with self.assertRaises(ValueError):
            review.reveal(self.session, self.anchor, self.root / "early")
        packet, request = self.packet()
        with self.assertRaises(ValueError):
            review.export_packet(self.session, self.anchor, packet, 0)
        with self.assertRaises(ValueError):
            review.export_packet(self.session, self.anchor, self.root / "too-soon", 1)
        answer = self.answer(packet, request)
        self.last = review.submit_answer(self.session, self.anchor, answer)["receipt_sha256"]
        with self.assertRaises(ValueError):
            self.last = review.submit_answer(self.session, self.anchor, answer)["receipt_sha256"]
        with self.assertRaises(ValueError):
            review.create_session(self.session, self.episode["public_id"])

    def test_wrong_request_binding_and_noncanonical_types_are_rejected(self):
        packet, request = self.packet()
        path = self.answer(packet, request)
        original = json.loads(path.read_text())
        for changes in ({"request_sha256": "0" * 64}, {"episode_id": "other"}, {"checkpoint_index": False},
                        {"memory": []}, {"memory": {"large": "x" * 1_048_576}}, {"notes": {}}, {"gold": {}}):
            with self.subTest(changes=list(changes)):
                candidate = deepcopy(original)
                candidate.update(changes)
                path.write_text(json.dumps(candidate))
                with self.assertRaises(ValueError):
                    review.submit_answer(self.session, self.anchor, path)
        self.assertEqual(list((self.session / "responses").iterdir()), [])

    def test_duplicate_json_nonfinite_and_oversized_answer_rejected(self):
        self.packet()
        path = self.root / "invalid.json"
        for raw in (b'{"a":1,"a":2}', b'{"memory":NaN}', b'x' * (review.MAX_ANSWER_BYTES + 1)):
            path.write_bytes(raw)
            with self.assertRaises(ValueError):
                review.submit_answer(self.session, self.anchor, path)

    def test_exponent_overflow_and_deep_json_rejected_before_sealing(self):
        packet, request = self.packet()
        path = self.answer(packet, request)
        answer = json.loads(path.read_text())
        answer["context"] = {"status": "OVERFLOW"}
        serialized = json.dumps(answer)
        for number in ("1e999", "-1e999"):
            path.write_text(serialized.replace('"OVERFLOW"', number))
            with self.assertRaisesRegex(ValueError, "Non-finite JSON"):
                review.submit_answer(self.session, self.anchor, path)
        for depth in (130, 1500):
            nested = "[" * depth + "0" + "]" * depth
            path.write_text(serialized.replace('"OVERFLOW"', nested))
            with self.assertRaisesRegex(ValueError, "depth limit"):
                review.submit_answer(self.session, self.anchor, path)
        self.assertEqual(list((self.session / "responses").iterdir()), [])
        self.assertEqual(list((self.session / "receipts").iterdir()), [])
        self.assertEqual(review.verify_session(self.session, self.anchor)["submitted_checkpoints"], 0)

    def test_invalid_context_is_sealed_without_correction(self):
        for index in range(3):
            packet, request = self.packet(index)
            path = self.answer(packet, request, {"context": {"wrong": "keep raw"}, "memory": {}})
            receipt = review.submit_answer(self.session, self.anchor, path, last_receipt_sha256=self.last)
            self.last = receipt["receipt_sha256"]
            self.assertIsNotNone(receipt["context_validation_error"])
        review.reveal(self.session, self.anchor, self.root / "stage-B", last_receipt_sha256=self.last)
        grade = json.loads((self.root / "stage-B/assessments.private.json").read_text())
        self.assertFalse(grade["all_checkpoints_passed"])
        self.assertTrue(all(row["evaluation_status"] == "invalid_output" for row in grade["assessments"]))

    def test_fixture_descriptor_and_code_drift_rejected(self):
        fixture = self.session / "fixtures.private.json"
        original = fixture.read_bytes()
        fixture.write_bytes(original + b"\n")
        with self.assertRaisesRegex(ValueError, "fixture changed"):
            review.verify_session(self.session, self.anchor, last_receipt_sha256=self.last)
        fixture.write_bytes(original)
        with patch.object(review, "_sources", return_value={}):
            with self.assertRaisesRegex(ValueError, "implementation changed"):
                review.verify_session(self.session, self.anchor, last_receipt_sha256=self.last)
        descriptor = self.session / "session.json"
        descriptor.write_bytes(descriptor.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "retained anchor"):
            review.verify_session(self.session, self.anchor, last_receipt_sha256=self.last)

    def test_request_tampering_and_answer_tampering_rejected(self):
        packet, request = self.packet()
        internal = self.session / "requests/000.json"
        original_request = internal.read_bytes()
        forged = deepcopy(request)
        forged["memory"] = {"future_state": "leaked"}
        internal.write_text(json.dumps(forged))
        with self.assertRaisesRegex(ValueError, "foreign/future memory"):
            review.verify_session(self.session, self.anchor, last_receipt_sha256=self.last)
        internal.write_bytes(original_request)
        self.last = review.submit_answer(self.session, self.anchor, self.answer(packet, request))["receipt_sha256"]
        response = self.session / "responses/000.json"
        response.write_bytes(response.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "response/receipt changed"):
            review.verify_session(self.session, self.anchor, last_receipt_sha256=self.last)

    def test_receipt_chain_and_reveal_claims_cannot_be_changed(self):
        self.finish()
        receipt = self.session / "receipts/001.json"
        original = receipt.read_bytes()
        forged = json.loads(original)
        forged["previous_receipt_sha256"] = "0" * 64
        receipt.write_text(json.dumps(forged))
        with self.assertRaisesRegex(ValueError, "response/receipt changed"):
            review.verify_session(self.session, self.anchor, last_receipt_sha256=self.last)
        receipt.write_bytes(original)
        review.reveal(self.session, self.anchor, self.root / "stage-B", last_receipt_sha256=self.last)
        reveal_receipt = self.session / "reveal-receipt.json"
        forged = json.loads(reveal_receipt.read_text())
        forged["G1"] = "passed"
        reveal_receipt.write_text(json.dumps(forged))
        with self.assertRaisesRegex(ValueError, "reveal receipt"):
            review.verify_session(self.session, self.anchor, last_receipt_sha256=self.last)

    def test_external_receipt_anchor_rejects_rewritten_answer_and_rehashed_receipt(self):
        packet, request = self.packet()
        response = self.answer(packet, request)
        receipt = review.submit_answer(self.session, self.anchor, response)
        self.last = receipt["receipt_sha256"]
        with self.assertRaisesRegex(ValueError, "retained digest"):
            review.export_packet(self.session, self.anchor, self.root / "missing-anchor", 1)
        internal = self.session / "responses/000.json"
        answer = json.loads(internal.read_text())
        answer["notes"] = "Edited after sealing"
        internal.write_text(json.dumps(answer))
        internal_receipt = self.session / "receipts/000.json"
        forged = json.loads(internal_receipt.read_text())
        forged["response_sha256"] = hashlib.sha256(internal.read_bytes()).hexdigest()
        internal_receipt.write_text(json.dumps(forged))
        with self.assertRaisesRegex(ValueError, "retained digest"):
            review.verify_session(self.session, self.anchor, last_receipt_sha256=self.last)

    def test_paths_symlinks_unexpected_files_and_concurrent_work_fail_closed(self):
        with self.assertRaises(ValueError):
            review.export_packet(self.session, self.anchor, self.session / "leak", 0)
        symlink = self.root / "alias"
        symlink.symlink_to(self.session, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "Symlinks"):
            review.verify_session(symlink, self.anchor)
        (self.session / "unexpected.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            review.verify_session(self.session, self.anchor, last_receipt_sha256=self.last)
        (self.session / "unexpected.json").unlink()
        lock = self.session / "operation.lock"
        lock.write_text("interrupted")
        with self.assertRaisesRegex(ValueError, "locked"):
            review.verify_session(self.session, self.anchor, last_receipt_sha256=self.last)
        self.assertTrue(lock.exists())

    def test_reexport_pending_request_has_identical_bytes(self):
        packet, request = self.packet()
        again = self.root / "redistribution"
        review.export_packet(self.session, self.anchor, again, 0)
        self.assertEqual((packet / "request.json").read_bytes(), (again / "request.json").read_bytes())
        self.assertEqual(review.verify_session(self.session, self.anchor, last_receipt_sha256=self.last)["submitted_checkpoints"], 0)


if __name__ == "__main__":
    unittest.main()
