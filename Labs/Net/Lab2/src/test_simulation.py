"""Проверки модели; запускать файл напрямую в IDE или через unittest."""

import unittest
import math
from unittest.mock import patch

import experiment_failures
from analysis import format_estimate, mean_ci
from experiment_failures import failure_schedule
from simulation import LSA, Route, Simulation


class RoutingTests(unittest.TestCase):
    def test_initial_convergence_and_data_on_every_topology(self):
        for topology in ("line", "ring", "star"):
            with self.subTest(topology=topology):
                sim = Simulation(topology, node_count=8)
                sim.settle(6)
                self.assertTrue(sim.converged)
                for source in range(8):
                    for destination in range(8):
                        if source != destination:
                            sim.generate_data(source, destination)
                sim.drain_data()
                self.assertTrue(all(row["status"] == "delivered" for row in sim.results.values()))
                self.assertTrue(all(row["cost"] == sim.oracle()[row["source"]][row["destination"]]
                                    for row in sim.results.values()))

    def test_weighted_routes_and_equal_cost_tie_break(self):
        sim = Simulation("ring", 4, edge_costs={(0, 1): 10})
        sim.settle(6)
        self.assertEqual(sim.current_path(0, 1), ([0, 3, 2, 1], 3))
        equal = Simulation("ring", 4)
        equal.settle(6)
        self.assertEqual(equal.routers[0].routes[2].next_hop, 1)

    def test_silent_failure_is_not_instantly_known(self):
        sim = Simulation("line", 4)
        sim.settle(6)
        sim.set_link(1, 2, False)
        sim.run(6.1)
        self.assertIn(2, sim.routers[1].active)
        self.assertIn(3, sim.routers[0].routes)
        self.assertFalse(sim.converged)
        sim.run(12)
        self.assertTrue(sim.converged)
        self.assertNotIn(3, sim.routers[0].routes)

    def test_ring_reroutes_and_partitioned_networks_recover(self):
        for topology, edge in (("line", (3, 4)), ("ring", (0, 7)), ("star", (0, 7))):
            with self.subTest(topology=topology):
                sim = Simulation(topology, 8)
                sim.settle(6)
                sim.set_link(*edge, False)
                sim.run(13)
                self.assertTrue(sim.converged)
                if topology == "ring":
                    self.assertEqual(sim.current_path(0, 7), (list(range(8)), 7))
                else:
                    self.assertNotIn(7, sim.routers[0].routes)
                sim.set_link(*edge, True)
                sim.run(20)
                self.assertTrue(sim.converged)
                self.assertEqual(sim.observations[-1]["routed_fraction"], 1)

    def test_old_and_duplicate_lsa_do_not_replace_new_state(self):
        sim = Simulation("line", 3)
        sim.settle(6)
        router = sim.routers[0]
        known = router.lsdb[2]
        count = router.spf_runs
        router.receive(1, "UPDATE", LSA(2, known.sequence - 1, ()))
        router.receive(1, "UPDATE", known)
        self.assertEqual(router.lsdb[2], known)
        self.assertEqual(router.spf_runs, count)

    def test_lost_updates_are_retransmitted(self):
        class LoseEarlyUpdates(Simulation):
            def transmit(self, source, destination, kind, payload):
                if kind != "UPDATE" or self.time >= 2:
                    super().transmit(source, destination, kind, payload)

        sim = LoseEarlyUpdates("line", 4)
        sim.run(1.9)
        self.assertFalse(sim.converged)
        self.assertTrue(any(router.pending for router in sim.routers.values()))
        sim.run(4)
        self.assertTrue(sim.converged)
        self.assertFalse(any(router.pending for router in sim.routers.values()))

    def test_in_flight_data_does_not_survive_link_session(self):
        sim = Simulation("line", 2, link_delay=0.2)
        sim.settle(6)
        packet = sim.generate_data(0, 1)
        sim.set_link(0, 1, False)
        sim.at(6.1, sim.set_link, 0, 1, True)
        sim.run(6.3)
        self.assertEqual(sim.results[packet]["status"], "link_down")

    def test_ttl_bounds_transient_forwarding_loop(self):
        sim = Simulation("line", 3)
        sim.settle(6)
        sim.routers[0].routes[2] = Route(1, 1)
        sim.routers[1].routes[2] = Route(0, 1)
        packet = sim.generate_data(0, 2, ttl=3)
        sim.run(6.3)
        self.assertEqual(sim.results[packet]["status"], "ttl")
        self.assertEqual(len(sim.packets[packet].path), 4)

    def test_interrupted_change_is_censored(self):
        sim = Simulation("line", 3)
        sim.settle(6)
        sim.set_link(0, 1, False)
        sim.at(6.1, sim.set_link, 0, 1, True)
        sim.run(7)
        windows = sim.convergence_windows(6, 7)
        self.assertEqual(windows[0]["status"], "censored")
        self.assertIsNone(windows[0]["convergence"])
        self.assertEqual(windows[1]["convergence"], 0)

    def test_deterministic_event_order(self):
        def run():
            sim = Simulation("ring", 5, trace=True)
            sim.at(6.25, sim.set_link, 0, 4, False)
            sim.at(12.5, sim.set_link, 0, 4, True)
            sim.run(20)
            return sim.log, sim.observations
        self.assertEqual(run(), run())

    def test_bad_parameters_and_bounded_event_count(self):
        for parameters in ({"topology": "other"}, {"node_count": 1},
                           {"link_cost": -1}, {"link_delay": 0},
                           {"hello_interval": float("nan")}, {"dead_interval": 0.5},
                           {"edge_costs": {(0, 2): -1}}):
            with self.subTest(parameters=parameters), self.assertRaises(ValueError):
                Simulation(**parameters)
        with self.assertRaises(RuntimeError):
            Simulation(max_events=1).run(1)


class MeasurementTests(unittest.TestCase):
    def test_shared_path_costs_match_explicit_forwarding(self):
        sim = Simulation("ring", 7, edge_costs={(0, 1): 3})
        original = sim.observe

        def check():
            original()
            costs = sim.forwarding_costs()
            for u in range(7):
                for v in range(7):
                    path, cost = sim.current_path(u, v)
                    expected = cost if path is not None else math.inf
                    self.assertTrue(math.isclose(costs[u][v], expected))

        sim.observe = check
        for when, u, v, up in failure_schedule(sim.links, 6, 15, 0.3, 2, 42):
            sim.at(when, sim.set_link, u, v, up)
        sim.run(20)
        sim.routers[0].routes[3] = Route(1, 1)
        sim.routers[1].routes[3] = Route(0, 1)
        check()

    def test_failure_schedule_is_reproducible_and_alternates(self):
        schedule = failure_schedule([(0, 1), (1, 2)], 5, 50, 0.2, 3, 42)
        self.assertEqual(schedule, failure_schedule([(1, 2), (0, 1)], 5, 50, 0.2, 3, 42))
        for edge in ((0, 1), (1, 2)):
            states = [up for when, u, v, up in schedule if (u, v) == edge]
            self.assertTrue(all(up == bool(index % 2) for index, up in enumerate(states)))
        self.assertTrue(all(5 <= when < 50 for when, *_ in schedule))
        self.assertEqual(failure_schedule([(0, 1)], 5, 50, 0, 3, 42), [])
        with self.assertRaises(ValueError):
            failure_schedule([(0, 1)], 5, 50, -1, 3, 42)

    def test_recovery_after_many_overlapping_failures(self):
        for topology in ("line", "ring", "star"):
            for seed in (1, 2, 3):
                with self.subTest(topology=topology, seed=seed):
                    sim = Simulation(topology, 6)
                    for when, u, v, up in failure_schedule(sim.links, 6, 35, 0.3, 2, seed):
                        sim.at(when, sim.set_link, u, v, up)
                    sim.run(35)
                    for link in sim.links.values():
                        sim.set_link(link.u, link.v, True)
                    sim.run(45)
                    self.assertTrue(sim.converged)
                    self.assertFalse(any(router.pending for router in sim.routers.values()))

    def test_random_measurements_repeat_and_no_event_has_no_convergence(self):
        settings = dict(node_count=4, link_cost=1, link_delay=0.05, hello_interval=1,
                        dead_interval=4, retransmit_interval=0.5)
        with patch.multiple(experiment_failures, WARMUP_SECONDS=6, MEASUREMENT_SECONDS=12,
                            MEAN_REPAIR_TIME=2, DATA_INTERVAL=0.5):
            first = experiment_failures.run_random("ring", 0.2, 1, 42, settings)
            self.assertEqual(first, experiment_failures.run_random("ring", 0.2, 1, 42, settings))
            baseline, changes, packets = experiment_failures.run_random("line", 0, 1, 42, settings)
        self.assertEqual(baseline["delivery_fraction"], 1)
        self.assertEqual(baseline["physical_fraction"], 1)
        self.assertIsNone(baseline["convergence"])
        self.assertEqual(changes, [])
        self.assertTrue(all(packet["status"] == "delivered" for packet in packets))

    def test_time_average_is_integral_not_average_of_event_samples(self):
        sim = Simulation("line", 2)
        sim.observations = [{"time": 0, "value": 0}, {"time": 1, "value": 1},
                            {"time": 2, "value": 0}]
        self.assertEqual(sim.average_observation(0.5, 2.5, "value"), 0.5)

    def test_confidence_interval_and_significant_digits(self):
        average, margin = mean_ci([1, 2, 3, 4, 5])
        self.assertEqual(average, 3)
        self.assertAlmostEqual(margin, 1.96324316147756, places=10)
        self.assertEqual(mean_ci([]), (None, None))
        self.assertEqual(mean_ci([2]), (2, None))
        self.assertEqual(mean_ci([0.15 - 1e-15, 0.15, 0.15 + 1e-15]), (0.15, 0.0))
        self.assertEqual(format_estimate(185.734, 40.884), r"$186\pm41$")
        self.assertEqual(format_estimate(1.2345, 0.0999), r"$1{,}23\pm0{,}10$")


if __name__ == "__main__":
    unittest.main()
