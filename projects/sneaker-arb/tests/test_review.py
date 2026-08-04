import unittest

from sneakerarb import db
from sneakerarb.review import REJECT_REASONS, ReviewService
from sneakerarb.sizes import CanonicalSize, Category


class ReviewTestCase(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.init_schema(self.conn)
        self.conn.execute(
            "INSERT INTO merchant (id, name, domain, return_window_days) "
            "VALUES (1, 'boutique', 'x.fr', 60)"
        )
        db.upsert_sku(self.conn, "FD1437-100", "Nike", "nike", model="Air Max 1")
        self.variant = db.upsert_variant(
            self.conn, "FD1437-100", CanonicalSize(Category.MEN, 9.0)
        )
        self.conn.commit()
        self.service = ReviewService(self.conn)

    def tearDown(self):
        self.conn.close()

    def candidate(self, ev=35.0, confidence=0.9):
        cur = self.conn.execute(
            """
            INSERT INTO candidate
                (variant_id, merchant_id, landed_cost, exit_platform, exit_price,
                 exit_basis, net_payout, edge, expected_value, sell_probability,
                 decision, match_confidence)
            VALUES (?, 1, 120, 'stockx_l1', 200, 'recent_sales_median', 171, 51, ?, 0.8,
                    'buy', ?)
            """,
            (self.variant, ev, confidence),
        )
        self.conn.commit()
        return int(cur.lastrowid)


class TestQueue(ReviewTestCase):
    def test_queue_is_sorted_by_expected_value(self):
        for ev in (12.0, 48.0, 30.0):
            self.candidate(ev=ev)
        self.assertEqual(
            [item["expected_value"] for item in self.service.queue()], [48.0, 30.0, 12.0]
        )

    def test_queue_carries_what_a_decision_needs(self):
        self.candidate()
        item = self.service.queue()[0]
        for key in (
            "style_code", "size_key", "merchant", "return_window_days",
            "landed_cost", "exit_price", "edge", "expected_value",
            "sell_probability", "match_confidence",
        ):
            self.assertIn(key, item)

    def test_decided_candidates_leave_the_queue(self):
        candidate_id = self.candidate()
        self.service.decide(candidate_id, "accept")
        self.assertEqual(self.service.queue(), [])

    def test_limit(self):
        for _ in range(5):
            self.candidate()
        self.assertEqual(len(self.service.queue(limit=2)), 2)


class TestDecide(ReviewTestCase):
    def test_accept_marks_validated(self):
        candidate_id = self.candidate()
        self.service.decide(candidate_id, "accept", seconds=4.2)
        row = self.conn.execute(
            "SELECT status FROM candidate WHERE id = ?", (candidate_id,)
        ).fetchone()
        self.assertEqual(row["status"], "validated")

    def test_reject_stores_the_reason(self):
        candidate_id = self.candidate()
        self.service.decide(candidate_id, "reject", reason="wrong_size", seconds=3.0)
        row = self.conn.execute("SELECT * FROM validation").fetchone()
        self.assertEqual(row["verdict"], "reject")
        self.assertEqual(row["reject_reason"], "wrong_size")
        self.assertEqual(row["seconds_spent"], 3.0)

    def test_decision_is_a_label_not_a_log(self):
        # Une ligne de validation par decision, exploitable pour mesurer la precision.
        candidate_id = self.candidate()
        self.service.decide(candidate_id, "accept")
        count = self.conn.execute("SELECT COUNT(*) AS n FROM validation").fetchone()
        self.assertEqual(count["n"], 1)

    def test_invalid_verdict(self):
        candidate_id = self.candidate()
        with self.assertRaises(ValueError):
            self.service.decide(candidate_id, "peut-etre")

    def test_unknown_candidate(self):
        with self.assertRaises(ValueError):
            self.service.decide(9999, "accept")

    def test_counts_track_progress(self):
        first, second = self.candidate(), self.candidate()
        self.service.decide(first, "accept")
        self.service.decide(second, "reject", reason="wrong_sku")
        self.assertEqual(
            self.service.counts(), {"pending": 0, "validated": 1, "rejected": 1}
        )

    def test_reject_reasons_map_to_schema_values(self):
        candidate_id = self.candidate()
        for _, (value, _label) in REJECT_REASONS.items():
            self.assertIsInstance(value, str)
        self.service.decide(candidate_id, "reject", reason=REJECT_REASONS["2"][0])
        row = self.conn.execute("SELECT reject_reason FROM validation").fetchone()
        self.assertEqual(row["reject_reason"], "wrong_size")


class TestUndo(ReviewTestCase):
    def test_undo_puts_the_candidate_back(self):
        candidate_id = self.candidate()
        self.service.decide(candidate_id, "reject", reason="wrong_sku")
        self.service.undo(candidate_id)
        self.assertEqual(len(self.service.queue()), 1)
        self.assertEqual(self.service.counts()["pending"], 1)

    def test_undo_removes_the_label(self):
        # Sinon la precision serait calculee sur une decision annulee.
        candidate_id = self.candidate()
        self.service.decide(candidate_id, "reject", reason="wrong_sku")
        self.service.undo(candidate_id)
        count = self.conn.execute("SELECT COUNT(*) AS n FROM validation").fetchone()
        self.assertEqual(count["n"], 0)

    def test_undo_takes_the_most_recent_decision(self):
        candidate_id = self.candidate()
        self.service.decide(candidate_id, "accept")
        self.service.undo(candidate_id)
        self.service.decide(candidate_id, "reject", reason="wrong_size")
        self.service.undo(candidate_id)
        self.assertEqual(self.service.counts()["pending"], 1)

    def test_undo_without_a_decision(self):
        with self.assertRaises(ValueError):
            self.service.undo(self.candidate())


class TestStats(ReviewTestCase):
    def test_average_time_per_item(self):
        for seconds in (4.0, 6.0):
            self.service.decide(self.candidate(), "accept", seconds=seconds)
        stats = self.service.stats()
        self.assertEqual(stats["decisions"], 2)
        self.assertEqual(stats["avg_seconds"], 5.0)

    def test_precision_by_confidence_bucket(self):
        for _ in range(3):
            self.service.decide(self.candidate(confidence=0.95), "accept")
        self.service.decide(self.candidate(confidence=0.65), "reject", reason="wrong_sku")
        buckets = {b["confidence_from"]: b for b in self.service.stats()["precision"]}
        self.assertEqual(buckets[0.8]["precision"], 1.0)
        self.assertEqual(buckets[0.6]["precision"], 0.0)


class TestAutoApproveThreshold(unittest.TestCase):
    def test_needs_a_flawless_bucket_with_enough_samples(self):
        precision = [{"confidence_from": 0.8, "n": 40, "precision": 1.0}]
        self.assertEqual(ReviewService.auto_approve_threshold(precision), 0.8)

    def test_small_sample_is_not_enough(self):
        # Relever le seuil sur trois validations reviendrait a automatiser une intuition.
        precision = [{"confidence_from": 0.8, "n": 3, "precision": 1.0}]
        self.assertIsNone(ReviewService.auto_approve_threshold(precision))

    def test_a_single_rejection_disqualifies_the_bucket(self):
        precision = [{"confidence_from": 0.8, "n": 100, "precision": 0.99}]
        self.assertIsNone(ReviewService.auto_approve_threshold(precision))

    def test_lowest_qualifying_bucket_wins(self):
        precision = [
            {"confidence_from": 0.8, "n": 50, "precision": 1.0},
            {"confidence_from": 0.6, "n": 50, "precision": 1.0},
        ]
        self.assertEqual(ReviewService.auto_approve_threshold(precision), 0.6)

    def test_no_data(self):
        self.assertIsNone(ReviewService.auto_approve_threshold([]))


if __name__ == "__main__":
    unittest.main()
