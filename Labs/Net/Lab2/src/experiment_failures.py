"""Стохастические разрывы и отдельная серия одиночных отказов. Run в IDE."""

import json
import math
import random
from pathlib import Path
from statistics import mean

from analysis import export_failures, write_csv
from simulation import Simulation

NODE_COUNT = 8
TOPOLOGIES = ("line", "ring", "star")
LINK_COST = 1.0
LINK_DELAY = 0.05
HELLO_INTERVAL = 1.0
DEAD_INTERVAL = 4.0
LSA_RETRANSMIT_INTERVAL = 0.5
FAILURE_RATES = (0.0, 0.005, 0.01, 0.02, 0.05)
MEAN_REPAIR_TIME = 5.0
WARMUP_SECONDS = 10.0
MEASUREMENT_SECONDS = 300.0
DATA_INTERVAL = 0.5
MAX_CONVERGENCE_SECONDS = 30.0
REPEATS = 10
RANDOM_SEED = 42
OUTPUT_DIR = Path(__file__).resolve().parents[1] / "Report" / "results" / "failures"


def failure_schedule(edges, start, end, rate, repair_time, seed):
    """Расписание не зависит от событий протокола или генератора DATA."""
    if not math.isfinite(rate) or rate < 0 or not math.isfinite(repair_time) or repair_time <= 0:
        raise ValueError("Нужны конечные rate >= 0 и repair_time > 0")
    if rate == 0:
        return []
    rng, events = random.Random(seed), []
    for u, v in sorted(edges):
        when = start + rng.expovariate(rate)
        while when < end:
            events.append((when, u, v, False))
            when += rng.expovariate(1 / repair_time)
            if when < end:
                events.append((when, u, v, True))
            when += rng.expovariate(rate)
    return sorted(events)


def run_random(topology, rate, repeat, seed, settings):
    sim = Simulation(topology, **settings)
    sim.settle(WARMUP_SECONDS)
    start, end = sim.time, sim.time + MEASUREMENT_SECONDS
    baseline_counts = sim.counts.copy()
    baseline_spf = sum(router.spf_runs for router in sim.routers.values())
    for when, u, v, up in failure_schedule(sim.links, start, end, rate, MEAN_REPAIR_TIME, seed):
        sim.at(when, sim.set_link, u, v, up)
    rng = random.Random(seed + 1_000_003)
    for index in range(math.ceil(MEASUREMENT_SECONDS / DATA_INTERVAL)):
        when = start + index * DATA_INTERVAL
        if when < end:
            source, destination = rng.sample(range(sim.node_count), 2)
            sim.at(when, sim.generate_data, source, destination)
    sim.run(end)
    windows = sim.convergence_windows(start, end)
    complete = [row["convergence"] for row in windows if row["status"] == "converged"]
    row = {"topology": topology, "failure_rate": rate, "repeat": repeat, "seed": seed,
           "data_seed": seed + 1_000_003,
           "physical_fraction": sim.average_observation(start, end, "physical_fraction"),
           "routed_fraction": sim.average_observation(start, end, "routed_fraction"),
           "correct_fraction": sim.average_observation(start, end, "correct_fraction"),
           "control_rate": sum(sim.counts[f"sent_{kind}"] - baseline_counts[f"sent_{kind}"]
                               for kind in ("HELLO", "UPDATE", "ACK")) / MEASUREMENT_SECONDS,
           "spf_rate": (sum(r.spf_runs for r in sim.routers.values()) - baseline_spf) / MEASUREMENT_SECONDS,
           "changes": len(windows), "converged_changes": len(complete),
           "censored_changes": len(windows) - len(complete),
           "convergence": mean(complete) if complete else None,
           "censored_fraction": (len(windows) - len(complete)) / len(windows) if windows else None}
    for kind in ("HELLO", "UPDATE", "ACK"):
        for counter in ("attempt", "sent", "received", "drop"):
            key = f"{counter}_{kind}"
            row[key] = sim.counts[key] - baseline_counts[key]
    sim.drain_data()
    packets = list(sim.results.values())
    delivered = [packet for packet in packets if packet["status"] == "delivered"]
    row.update(generated=len(packets), delivered=len(delivered),
               delivery_fraction=len(delivered) / len(packets),
               mean_delay=mean(packet["delay"] for packet in delivered) if delivered else None,
               reachable_at_creation=mean(packet["physically_reachable"] for packet in packets))
    for status in ("no_route", "link_down", "ttl"):
        row[status] = sum(packet["status"] == status for packet in packets)
    return row, [{"topology": topology, "failure_rate": rate, "repeat": repeat,
                  "seed": seed, **window} for window in windows], [
        {"topology": topology, "failure_rate": rate, "repeat": repeat, **packet}
        for packet in packets]


def run_isolated(topology, repeat, seed, settings):
    sim = Simulation(topology, **settings)
    sim.settle(WARMUP_SECONDS)
    rng = random.Random(seed)
    edge = rng.choice(sorted(sim.links))
    # Случайная фаза относительно периодических HELLO.
    sim.run(sim.time + rng.uniform(0, settings["hello_interval"]))
    started = sim.time
    sim.set_link(*edge, False)
    sim.run(started + MAX_CONVERGENCE_SECONDS)
    down = sim.convergence_windows(started, sim.time)[0]
    detections = [event["time"] - started for event in sim.neighbor_events
                  if event["kind"] == "neighbor_down" and event["time"] >= started
                  and {event["router"], event["peer"]} == set(edge)]
    repaired = sim.time
    sim.set_link(*edge, True)
    sim.run(repaired + MAX_CONVERGENCE_SECONDS)
    up = sim.convergence_windows(repaired, sim.time)[0]
    return {"topology": topology, "repeat": repeat, "seed": seed, "u": edge[0], "v": edge[1],
            "failure_convergence": down["convergence"], "failure_status": down["status"],
            "repair_convergence": up["convergence"], "repair_status": up["status"],
            "detection_delay": max(detections) if len(detections) == 2 else None}


def main():
    if type(REPEATS) is not int or REPEATS < 2:
        raise ValueError("Для оценки среднего и ДИ нужны минимум два повтора")
    for name, value in (("DATA_INTERVAL", DATA_INTERVAL), ("MEASUREMENT_SECONDS", MEASUREMENT_SECONDS),
                        ("MAX_CONVERGENCE_SECONDS", MAX_CONVERGENCE_SECONDS),
                        ("WARMUP_SECONDS", WARMUP_SECONDS)):
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"{name} должен быть положительным")
    settings = dict(node_count=NODE_COUNT, link_cost=LINK_COST, link_delay=LINK_DELAY,
                    hello_interval=HELLO_INTERVAL, dead_interval=DEAD_INTERVAL,
                    retransmit_interval=LSA_RETRANSMIT_INTERVAL)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    metadata = dict(settings=settings, failure_rates=FAILURE_RATES, repair_time=MEAN_REPAIR_TIME,
                    warmup=WARMUP_SECONDS, duration=MEASUREMENT_SECONDS, data_interval=DATA_INTERVAL,
                    repeats=REPEATS, seed=RANDOM_SEED, convergence_limit=MAX_CONVERGENCE_SECONDS,
                    topologies=TOPOLOGIES)
    (OUTPUT_DIR / "settings.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    runs, windows, packets, isolated = [], [], [], []
    for topology in TOPOLOGIES:
        for rate in FAILURE_RATES:
            for repeat in range(REPEATS):
                seed = RANDOM_SEED + repeat
                row, changes, outcomes = run_random(topology, rate, repeat + 1, seed, settings)
                runs.append(row)
                windows.extend(changes)
                packets.extend(outcomes)
                write_csv(OUTPUT_DIR / "runs.csv", runs)
                print(f"{topology}, lambda={rate:g}, {repeat + 1}/{REPEATS}: "
                      f"delivery={row['delivery_fraction']:.3f}, changes={row['changes']}", flush=True)
        for repeat in range(REPEATS):
            isolated.append(run_isolated(topology, repeat + 1, RANDOM_SEED + repeat, settings))
    write_csv(OUTPUT_DIR / "changes.csv", windows)
    write_csv(OUTPUT_DIR / "packets.csv", packets)
    write_csv(OUTPUT_DIR / "isolated.csv", isolated)
    export_failures(OUTPUT_DIR)


if __name__ == "__main__":
    main()
