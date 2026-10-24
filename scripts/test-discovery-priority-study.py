#!/usr/bin/env python3
"""Scientific endpoint, leakage and decision-boundary tests for the offline study."""
import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

spec = importlib.util.spec_from_file_location("priority_study", Path(__file__).with_name("study-discovery-priority.py"))
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)


def candidate(rank, status, score=0.):
    return {"rank": rank, "test_score": score, "vetting": {"status": status,
        "checks": [{"test": t, "status": "clear" if status == "clear" else "concern"} for t in study.TESTS],
        "metrics": {"MES": 10., "new_MES": 11., "N_transit": 4., "new_N_transit": 4., "CHI": 3.,
                    "per": 2., "dep": .003, "max_SES": 5.}, "thresholds": {"MES": 6.2}}}


def host(tic, candidates, truths):
    return {"tic": str(tic), "partition": "development", "state": "complete", "candidates": candidates,
        "references": [{"toi": str(i), "tfopwg_disp": disposition} for i, (disposition, ranks, aliases) in enumerate(truths)],
        "scores": [{"toi": str(i), "matched_ranks": ranks, "aliases": aliases, "scorable": True,
                    "within_declared_search": True, "observable_periodic": True}
                   for i, (disposition, ranks, aliases) in enumerate(truths)]}


class PriorityStudy(unittest.TestCase):
    def test_other_partition_outcomes_are_never_deserialized(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cases.jsonl"
            row = host(1, [], [])
            path.write_bytes(json.dumps(row).encode() + b'\n{"tic": "2", "partition": "sealed-test", "outcome": NOT_JSON}\n')
            snap = study.snapshot(path)
            self.assertEqual(list(study.read_rows(path, "development", snap)), [row])
            with self.assertRaises(json.JSONDecodeError):
                list(study.read_rows(path, "sealed-test", snap))

    def test_frozen_input_corruption_is_rejected_even_outside_selected_partition(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cases.jsonl"
            path.write_text(json.dumps(host(1, [], [])) + "\n")
            snap = study.snapshot(path)
            path.write_text(path.read_text().replace('"complete"', '"unusable"'))
            with self.assertRaisesRegex(ValueError, "Frozen experiment inputs changed"):
                list(study.read_rows(path, "tuning", snap))

    def test_conflicting_signal_labels_are_excluded_and_aliases_are_labelled(self):
        row = host(1, [candidate(1, "clear"), candidate(2, "concern"), candidate(3, "clear")],
                   [("CP", [1], []), ("FP", [], [1, 2]), ("PC", [3], [])])
        examples, ambiguous = study.labelled([row])
        self.assertEqual(ambiguous, 1)
        self.assertEqual([(r["candidate"]["rank"], r["label"]) for r in examples], [(2, 0)])

    def test_missing_or_weak_evidence_cannot_be_promoted_by_score(self):
        c = candidate(1, "concern", 100.)
        self.assertTrue(study.eligible(c))
        c["vetting"]["thresholds"]["MES"] = 12.
        self.assertFalse(study.eligible(c))
        with patch.object(study, "predict", side_effect=AssertionError("Ineligible score must not be used")):
            self.assertFalse(study.retained(c, {}, {"enabled": True, "retain_at_least": -100.}))
        c["vetting"]["thresholds"]["MES"] = True
        self.assertFalse(study.eligible(c))
        c["vetting"]["thresholds"]["MES"] = 6.2
        c["vetting"]["checks"][-1] = c["vetting"]["checks"][0]
        self.assertFalse(study.eligible(c))

    def test_tuning_recovers_positive_without_adding_false_and_demotes_false(self):
        row = host(1, [candidate(1, "clear", .2), candidate(2, "concern", .9),
                       candidate(3, "clear", -.5), candidate(4, "concern", .1)],
                   [("CP", [1], []), ("KP", [2], []), ("FP", [3], []), ("FA", [], [4])])
        before = copy.deepcopy(row)
        with patch.object(study, "predict", lambda c, m: c["test_score"]):
            policy, report, _ = study.tune([row], [], {})
            self.assertTrue(policy["enabled"])
            positive = report["groups"]["confirmed-known"]["all"]
            negative = report["groups"]["labelled-false-signals"]["all"]
            self.assertEqual((positive["baseline_review_exact"], positive["proposed_review_exact"]), (1, 2))
            self.assertEqual((negative["baseline_review_including_half_double"], negative["proposed_review_including_half_double"]), (1, 0))
        self.assertEqual(row, before, "Study decisions must never rewrite raw detections or LEO verdicts")

    def test_background_workload_can_veto_added_review_even_with_no_labelled_false(self):
        row = host(1, [candidate(1, "clear", .2), candidate(2, "concern", .9), candidate(3, "concern", .1)],
                   [("CP", [1], []), ("CP", [2], []), ("FP", [3], [])])
        background = [host(2, [candidate(1, "concern", 1.)], [])]
        with patch.object(study, "predict", lambda c, m: c["test_score"]):
            policy, report, _ = study.tune([row], background, {})
        self.assertFalse(policy["enabled"])
        self.assertEqual(report["background_workload"]["proposed_review_hosts"], 0)

    def test_unconfirmed_catalogue_review_is_protected_without_training_as_truth(self):
        row = host(1, [candidate(1, "clear", .3), candidate(2, "clear", -.7),
                       candidate(3, "clear", -.5), candidate(4, "concern", .9)],
                   [("CP", [1], []), ("PC", [2], []), ("FP", [3], []), ("CP", [4], [])])
        with patch.object(study, "predict", lambda c, m: c["test_score"]):
            policy, report, _ = study.tune([row], [], {})
        self.assertEqual(policy["demote_below"], -.7)
        self.assertEqual(report["groups"]["unconfirmed"]["all"]["proposed_review_exact"], 1)
        examples, _ = study.labelled([row])
        self.assertNotIn(2, [r["candidate"]["rank"] for r in examples])

    def test_eb_negative_labels_are_scoped_to_the_catalogued_signal(self):
        row = host(1, [candidate(1, "clear"), candidate(2, "clear")], [("EB", [], [1])])
        examples, _ = study.labelled([row])
        self.assertEqual([(r["candidate"]["rank"], r["label"], r["negative_kind"]) for r in examples], [(1, 0, "EB")])
        report, _ = study.summarize([row], [], {}, {"enabled": False})
        self.assertEqual(report["groups"]["catalogued-eb-signals"]["all"]["detected_including_half_double"], 1)
        self.assertEqual(report["groups"]["labelled-false-signals"]["all"], {"total_signals": 0})

    def test_failures_stay_in_denominator_and_alias_is_not_exact_recovery(self):
        row = host(1, [candidate(1, "clear")], [("CP", [], [1]), ("KP", [], [])])
        failed = host(2, [], [("CP", [], [])])
        failed["state"] = "failed"
        report, hosts = study.summarize([row, failed], [], {}, {"enabled": False})
        values = report["groups"]["confirmed-known"]["all"]
        self.assertEqual(values["total_signals"], 3)
        self.assertEqual(values["detected_exact"], 0)
        self.assertEqual(values["detected_including_half_double"], 1)
        self.assertEqual(report["states"], {"complete": 1, "failed": 1})
        self.assertEqual(len(hosts), 2)

    def test_fit_and_score_use_no_identity_catalog_or_evaluation_fields(self):
        rows = []
        for i in range(12):
            c = candidate(1, "concern")
            c["vetting"]["metrics"]["MES"] = 6.3 + i
            c["vetting"]["metrics"]["new_MES"] = 7. + i
            rows.append({"tic": str(i), "label": int(i > 5), "candidate": c})
        model = study.fit(rows)
        positive, negative = rows[-1]["candidate"], rows[0]["candidate"]
        self.assertGreater(study.predict(positive, model), study.predict(negative, model))
        changed = {**copy.deepcopy(positive), "tic": "999", "known": {"planet": "CP"}, "toi": "1.01",
                   "references": [{"period": 42.}], "evaluation_label": False}
        self.assertEqual(study.predict(changed, model), study.predict(positive, model))
        np.testing.assert_allclose(study.fit(rows)["coefficients"], model["coefficients"], atol=0., rtol=0.)

    def test_bootstrap_uses_host_clusters(self):
        hosts = {"one-host-two-signals": np.array([2., 2., 0., 0.]), "second-host": np.zeros(4)}
        result = study.bootstrap_changes(hosts, draws=2000)
        self.assertEqual(result["confirmed_review_exact"]["change"], 2.)
        self.assertEqual(result["confirmed_review_exact"]["paired_host_bootstrap95"], [0., 4.])


if __name__ == "__main__":
    unittest.main()
