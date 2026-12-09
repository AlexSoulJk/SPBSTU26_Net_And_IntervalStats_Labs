"""Проверки доставки, физических каналов, отказов и событийных измерений."""
import math
import unittest

from analysis import event_windows, format_estimate, mean_ci, run_case, speed_episodes, time_average
from arq import Receiver, Sender
from simulation import Link, LSA, Route, Simulation, failure_schedule, network_links


def small_network(rate=1_000_000, queue_limit=64):
    return Simulation([Link(0, 1, delay=.01, rate=rate)], node_count=2, source=0, destination=1,
                      queue_limit=queue_limit, hello_interval=.2, dead_interval=.8, retransmit_interval=.1)


def attach(sim, protocol, limit=40, window=8, timeout=.5):
    sim.sender = Sender(sim, protocol, window, timeout, limit)
    sim.receiver = Receiver(sim, protocol, window)
    sim.sender.start()


class SimulationTests(unittest.TestCase):
    def test_graph_and_shortest_routes(self):
        sim = Simulation()
        self.assertEqual(len(network_links()), 22)
        sim.settle()
        for u in range(12):
            for v in range(12):
                path, cost = sim.current_path(u, v)
                self.assertEqual(cost, sim.oracle()[u][v])
                self.assertEqual(path[0], u)
                self.assertEqual(path[-1], v)

    def test_finite_transfer_both_protocols(self):
        for protocol in ("GBN", "SR"):
            sim = small_network()
            sim.settle(3)
            attach(sim, protocol)
            sim.run(8)
            self.assertEqual([r[1] for r in sim.receiver.deliveries], list(range(40)))
            self.assertEqual(sim.sender.base, 40)
            self.assertEqual(sim.sender.pending, {})
            self.assertEqual(sim.sender.stats["retransmissions"], 0)

    def test_lost_data_and_ack_recover_without_duplicates(self):
        for protocol in ("GBN", "SR"):
            sim = small_network()
            sim.settle(3)
            original = sim.send_packet
            lost = set()

            def send(source, destination, kind, message, size):
                seq = message[0] if kind == "DATA" else message
                if (kind, seq) in (("DATA", 3), ("TACK", 6)) and (kind, seq) not in lost:
                    lost.add((kind, seq))
                    return
                return original(source, destination, kind, message, size)

            sim.send_packet = send
            attach(sim, protocol)
            sim.run(10)
            self.assertEqual([r[1] for r in sim.receiver.deliveries], list(range(40)))
            self.assertEqual(sim.sender.base, 40)
            self.assertGreater(sim.sender.stats["retransmissions"], 0)

    def test_sr_buffers_and_reacks_old_packets(self):
        sim = small_network()
        receiver = Receiver(sim, "SR", 4)
        sim.receiver = receiver
        receiver.receive_data(1, 0.)
        receiver.receive_data(1, 0.)
        self.assertFalse(receiver.deliveries)
        receiver.receive_data(0, 0.)
        receiver.receive_data(0, 0.)
        self.assertEqual([r[1] for r in receiver.deliveries], [0, 1])
        self.assertEqual(sim.counts["generated_TACK"], 4)
        receiver.receive_data(20, 0.)
        self.assertEqual(receiver.buffer, {})

    def test_full_duplex_serialization_and_propagation(self):
        sim = small_network(rate=8000)
        sim.events.clear()
        sim.transmit(0, 1, "ACK", (0, 0))
        sim.transmit(0, 1, "ACK", (0, 1))
        sim.transmit(1, 0, "ACK", (0, 2))
        sim.run(.042)
        self.assertEqual(sim.counts["received_ACK"], 2)
        sim.run(.074)
        self.assertEqual(sim.counts["received_ACK"], 3)

    def test_queue_limit_and_epoch_reset(self):
        sim = small_network(rate=8000, queue_limit=1)
        sim.events.clear()
        for seq in range(3):
            sim.transmit(0, 1, "ACK", (0, seq))
        self.assertEqual(sim.counts["drop_ACK_queue_full"], 1)
        sim.run(.035)  # Один пакет распространяется, второй ещё передаётся.
        sim.set_link(0, 1, False)
        self.assertEqual(sim.counts["drop_ACK_link_down"], 2)
        sim.set_link(0, 1, True)
        sim.run(.2)
        self.assertEqual(sim.counts["received_ACK"], 0)
        sim.transmit(0, 1, "ACK", (0, 4))
        sim.run(.3)
        self.assertEqual(sim.counts["received_ACK"], 1)

    def test_partition_and_recovery(self):
        for protocol in ("GBN", "SR"):
            sim = Simulation()
            sim.settle()
            attach(sim, protocol, limit=200)
            sim.at(20.01, sim.set_link, 0, 1, False)
            sim.at(20.01, sim.set_link, 0, 2, False)
            sim.at(26., sim.set_link, 0, 1, True)
            sim.at(26., sim.set_link, 0, 2, True)
            sim.run(45.)
            self.assertEqual(sim.sender.base, 200)
            self.assertEqual([r[1] for r in sim.receiver.deliveries], list(range(200)))
            self.assertTrue(any(not row["physical"] for row in sim.observations))
            self.assertTrue(sim.observations[-1]["correct"])

    def test_failure_is_silent_and_alternative_is_used(self):
        sim = Simulation()
        sim.settle()
        old = sim.current_path(0, 11)[0]
        sim.set_link(1, 7, False)
        self.assertEqual(sim.routers[1].routes[11].next_hop, 7)
        sim.run(26)
        new, _ = sim.current_path(0, 11)
        self.assertIsNotNone(new)
        self.assertNotEqual(old, new)
        self.assertTrue(sim.observations[-1]["correct"])

    def test_stale_lsa_and_lost_update_retry(self):
        sim = small_network()
        sim.settle(3)
        router = sim.routers[0]
        previous = router.lsdb[1]
        router.receive(1, "UPDATE", LSA(1, previous.sequence-1, ()))
        self.assertEqual(router.lsdb[1], previous)
        before = sim.counts["sent_UPDATE"]
        # Потеря первого UPDATE; таймер Router должен повторить его.
        original = router.send
        attempts = []

        def drop_first(u, v, kind, payload):
            if kind == "UPDATE" and not attempts:
                attempts.append(True)
                return
            original(u, v, kind, payload)

        router.send = drop_first
        router._update(1, LSA(0, router.sequence+1, ((1, 1),)))
        sim.run(3.4)
        self.assertGreater(sim.counts["sent_UPDATE"], before)
        self.assertFalse(router.pending)

    def test_ttl_stops_loop(self):
        sim = Simulation()
        sim.settle()
        sim.routers[0].routes[11] = Route(1, 1)
        sim.routers[1].routes[11] = Route(0, 1)
        packet = sim.send_packet(0, 11, "DATA", (0, sim.time), 1064)
        sim.run(21)
        self.assertEqual(packet.status, "ttl")
        self.assertEqual(len(packet.path), 25)

    def test_schedule_reproducible_alternating_and_seeded_per_link(self):
        links = [(0, 1), (1, 2)]
        schedule = failure_schedule(links, 30, 200, .1, 4, 42)
        self.assertEqual(schedule, failure_schedule(reversed(links), 30, 200, .1, 4, 42))
        self.assertEqual([r for r in schedule if r[1:3] == (0, 1)],
                         failure_schedule([(0, 1)], 30, 200, .1, 4, 42))
        for edge in links:
            states = [r[3] for r in schedule if r[1:3] == edge]
            self.assertEqual(states, [i % 2 == 1 for i in range(len(states))])
        self.assertEqual(failure_schedule(links, 30, 200, 0, 4, 42), [])

    def test_censoring_final_correct_segment_and_post_delivery(self):
        changes = [dict(time=1., u=0, v=1, up=False), dict(time=4., u=0, v=1, up=True)]
        observations = [dict(time=0., correct=1, ready=1, physical=1),
                        dict(time=1., correct=0, ready=0, physical=1),
                        dict(time=2., correct=1, ready=1, physical=1),
                        dict(time=3., correct=0, ready=1, physical=1),
                        dict(time=5., correct=1, ready=1, physical=1)]
        windows = event_windows(changes, observations, [2.4], 0, 8)
        self.assertEqual(windows[0]["net_status"], "censored")
        self.assertEqual(windows[0]["flow_time"], 1)
        self.assertAlmostEqual(windows[0]["post_time"], .4)
        self.assertEqual(windows[1]["net_time"], 1)
        self.assertEqual(windows[1]["flow_status"], "zero")

    def test_time_integral_and_statistics(self):
        self.assertAlmostEqual(time_average([dict(time=0, x=0), dict(time=9, x=1)], 0, 10, "x"), .1)
        self.assertEqual(mean_ci([]), (None, None))
        self.assertEqual(mean_ci([2, 2, 2]), (2, 0))
        self.assertEqual(format_estimate(40.884, .1234), r"$40{,}88\pm0{,}12$")
        self.assertNotIn("pm0", format_estimate(2., 0.))

    def test_zero_relaxation_and_partition_are_not_restored_delivery(self):
        changes = [dict(time=1., u=0, v=1, up=False)]
        observations = [dict(time=0., correct=1, ready=1, physical=1),
                        dict(time=1., correct=1, ready=0, physical=0)]
        result = event_windows(changes, observations, [], 0, 5)[0]
        self.assertEqual(result["net_status"], "zero")
        self.assertEqual(result["net_time"], 0.)
        self.assertEqual(result["flow_status"], "physically_unreachable")
        self.assertIsNone(result["post_time"])

    def test_windowed_measurement_and_paired_schedule(self):
        first = run_case("GBN", .03, 2, 42, duration=12)
        second = run_case("SR", .03, 2, 42, duration=12)
        again = run_case("GBN", .03, 2, 42, duration=12)
        self.assertEqual(first, again)
        self.assertEqual(first[3], second[3])
        for result in (first[0], second[0]):
            self.assertAlmostEqual(sum(result[k+"_fraction"] for k in ("down0", "down1", "down2plus")), 1.)
            self.assertLessEqual(result["ready_fraction"], result["physical_fraction"])
            self.assertEqual(result["changes"], len(first[3]))
        baseline = run_case("SR", 0, 2, 42, duration=4)[0]
        self.assertEqual(baseline["changes"], 0)
        self.assertIsNone(baseline["net_failure_mean"])
        self.assertEqual(baseline["ready_fraction"], 1)

    def test_parameter_validation(self):
        for setting in (dict(queue_limit=0), dict(hello_interval=4, dead_interval=1)):
            with self.assertRaises(ValueError):
                Simulation(**setting)
        with self.assertRaises(ValueError):
            Sender(small_network(), timeout=0)
        with self.assertRaises(ValueError):
            failure_schedule([(0, 1)], 0, 10, -1, 2, 42)

    def test_speed_recovery_merges_interruptions_and_censors_permanent_degradation(self):
        samples = [dict(time=i+1,goodput_kbps=value) for i,value in enumerate([20,100,20,100,100,100,100])]
        fraction,episodes = speed_episodes(samples,7,100)
        self.assertAlmostEqual(fraction,2/7)
        self.assertEqual(episodes,[dict(start=0.,end=3.,duration=3.,status="converged")])
        fraction,episodes = speed_episodes([dict(time=i+1,goodput_kbps=10) for i in range(5)],5,100)
        self.assertEqual(fraction,1.)
        self.assertEqual(episodes[0]["status"],"censored")
        self.assertEqual(episodes[0]["duration"],5.)

    def test_ack_rtt_includes_network_time_and_excludes_retransmitted_blocks(self):
        sim = small_network()
        sim.settle(3)
        attach(sim,"SR",limit=8,window=1,timeout=1.)
        sim.run(4)
        expected = 8*(1064+64)/1_000_000 + .02
        self.assertTrue(sim.sender.rtt_samples)
        self.assertTrue(all(math.isclose(rtt,expected) for _,rtt in sim.sender.rtt_samples))
        sim = small_network()
        sim.settle(3)
        attach(sim,"SR",limit=1,window=1,timeout=.005)
        sim.run(4)
        self.assertEqual(sim.receiver.next,1)
        self.assertEqual(sim.sender.rtt_samples,[])


if __name__ == "__main__":
    unittest.main()
