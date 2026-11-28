"""Проверки протоколов. Можно запускать напрямую из IDE."""

import threading
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import simulation


class ProtocolTests(unittest.TestCase):
    def test_no_loss_preserves_data_and_needs_no_retries(self):
        for protocol in ("GBN", "SR"):
            for window in (1, 3, 20):
                with self.subTest(protocol=protocol, window=window):
                    result = simulation.simulate(protocol, packet_count=12,
                                                 window_size=window, loss_probability=0,
                                                 timeout=0.5, max_run_seconds=2)
                    self.assertEqual(result["status"], "success")
                    self.assertEqual(result["delivered"], 12)
                    self.assertEqual(result["attempts"], 12)
                    self.assertEqual(result["k"], 1)

    def test_one_missing_packet_distinguishes_protocols(self):
        original = simulation.MsgQueue

        class OneLoss(original):
            def __init__(self, *args):
                super().__init__(*args)
                self.dropped = False

            def send(self, packet):
                if packet.block_id == 1 and not self.dropped:
                    self.dropped = True
                    self.attempts += 1
                    self.losses += 1
                    self.unique_sent.add(packet.block_id)
                else:
                    super().send(packet)

        with patch.object(simulation, "MsgQueue", OneLoss):
            gbn = simulation.simulate("GBN", packet_count=4, window_size=4,
                                      loss_probability=0, timeout=0.05, max_run_seconds=2)
            sr = simulation.simulate("SR", packet_count=4, window_size=4,
                                     loss_probability=0, timeout=0.05, max_run_seconds=2)
        self.assertEqual(gbn["status"], "success")
        self.assertEqual(sr["status"], "success")
        self.assertEqual(gbn["retransmissions"], 3)
        self.assertEqual(sr["retransmissions"], 1)
        self.assertEqual(gbn["losses"], 1)
        self.assertEqual(sr["losses"], 1)

    def test_window_one_matches_stop_and_wait(self):
        results = [simulation.simulate(protocol, packet_count=15, window_size=1,
                                      loss_probability=0.4, seed=8, timeout=0.01,
                                      max_run_seconds=3) for protocol in ("GBN", "SR")]
        self.assertTrue(all(row["status"] == "success" for row in results))
        self.assertEqual(results[0]["attempts"], results[1]["attempts"])
        self.assertEqual(results[0]["losses"], results[1]["losses"])

    def test_total_loss_stops_threads_and_has_no_success_metrics(self):
        for protocol in ("GBN", "SR"):
            result = simulation.simulate(protocol, loss_probability=1, timeout=0.01,
                                         max_run_seconds=0.05)
            self.assertEqual(result["status"], "timeout")
            self.assertEqual(result["delivered"], 0)
            self.assertIsNone(result["k"])
            self.assertIsNone(result["t"])
            self.assertLess(result["duration"], 1)
        self.assertFalse(any(t.name in ("Sender", "Receiver")
                             for t in threading.enumerate()))

    def test_invalid_parameters(self):
        for parameters in ({"protocol": "unknown"}, {"packet_count": 0},
                           {"window_size": 1.5}, {"timeout": 0},
                           {"timeout": float("nan")}, {"max_run_seconds": -1},
                           {"loss_probability": 1.1},
                           {"loss_probability": float("nan")}):
            with self.subTest(parameters=parameters), self.assertRaises(ValueError):
                simulation.simulate(**parameters)


class AnalysisTests(unittest.TestCase):
    def test_uncertainty_rounding_and_matching_mean_precision(self):
        examples = [
            (185.7337654, 40.884, r"$186 \pm 41$"),
            (0.0369424, 0.0082, r"$0{,}0369 \pm 0{,}0082$"),
            (0.00269872, 0.000335856, r"$0{,}00270 \pm 0{,}00034$"),
            (1.2345, 0.0999, r"$1{,}23 \pm 0{,}10$"),
            (1, 0, r"$1 \pm 0$"),
            (1.2345, None, r"$1{,}2$"),
        ]
        for average, margin, expected in examples:
            with self.subTest(average=average, margin=margin):
                self.assertEqual(simulation.format_estimate(average, margin), expected)

    def test_student_interval_against_known_value(self):
        average, margin = simulation.mean_interval([1, 2, 3, 4, 5])
        self.assertEqual(average, 3)
        self.assertAlmostEqual(margin, 1.96324316147756, places=10)

    def test_insufficient_and_constant_samples(self):
        self.assertEqual(simulation.mean_interval([]), (None, None))
        self.assertEqual(simulation.mean_interval([2]), (2, None))
        self.assertEqual(simulation.mean_interval([1] * 5), (1, 0))

    def test_export_excludes_failures_and_preserves_raw_data(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            rows = [{"protocol": "GBN", "window_size": 1, "status": "success",
                     "k": 1 / value, "t": value} for value in range(1, 6)]
            rows.append({"protocol": "GBN", "window_size": 1, "status": "timeout",
                         "k": None, "t": None})
            simulation._write_csv(folder / "runs.csv", rows)
            original = (folder / "runs.csv").read_bytes()
            summary = simulation.export_results(folder, "window_size")
            self.assertEqual(summary[0]["mean_t"], 3)
            self.assertEqual(summary[0]["successes"], 5)
            self.assertEqual(summary[0]["failures"], 1)
            self.assertAlmostEqual(summary[0]["ci95_t"], 1.96324316147756, places=10)
            self.assertEqual(original, (folder / "runs.csv").read_bytes())
            tex = (folder / "summary.tex").read_text(encoding="utf-8")
            self.assertNotIn("n/m", tex)
            self.assertIn(r"\pm", tex)
            for filename in ("k.png", "t.png"):
                self.assertGreater((folder / filename).stat().st_size, 1000)


if __name__ == "__main__":
    unittest.main()
