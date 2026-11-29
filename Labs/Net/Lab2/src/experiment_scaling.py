"""Влияние размера линии, кольца и звезды на сходимость. Run в IDE."""

import json
import math
import random
from pathlib import Path

from analysis import export_scaling, write_csv
from simulation import Simulation

NODE_COUNTS = (8, 16, 32, 64)
TOPOLOGIES = ("line", "ring", "star")
LINK_COST = 1.0
LINK_DELAY = 0.05
HELLO_INTERVAL = 1.0
DEAD_INTERVAL = 4.0
LSA_RETRANSMIT_INTERVAL = 0.5
WARMUP_SECONDS = 10.0
MAX_CONVERGENCE_SECONDS = 30.0
DATA_GUARD_SECONDS = 10.0
TTL_MULTIPLIER = 2
REPEATS = 10
RANDOM_SEED = 42
OUTPUT_DIR = Path(__file__).resolve().parents[1] / "Report" / "results" / "scaling"


def run_case(topology, node_count, repeat, seed, settings):
    sim = Simulation(topology, node_count=node_count, **settings)
    sim.settle(WARMUP_SECONDS)
    # Одна и та же фаза HELLO для всех размеров и топологий данного повтора.
    sim.run(sim.time + random.Random(seed).uniform(0, settings["hello_interval"]))
    edge = ((node_count // 2 - 1, node_count // 2) if topology == "line"
            else (0, node_count - 1))
    source = 1 if topology == "star" else 0
    destination = node_count - 1
    ttl = TTL_MULTIPLIER * node_count
    started = sim.time
    sim.set_link(*edge, False)
    sim.run(started + MAX_CONVERGENCE_SECONDS)
    down = sim.convergence_windows(started, sim.time)[0]
    detections = [event["time"] - started for event in sim.neighbor_events
                  if event["kind"] == "neighbor_down" and event["time"] >= started
                  and {event["router"], event["peer"]} == set(edge)]
    detection = max(detections) if len(detections) == 2 else None
    failed_probe = sim.generate_data(source, destination, ttl)
    sim.run(sim.time + DATA_GUARD_SECONDS)
    repaired = sim.time
    sim.set_link(*edge, True)
    sim.run(repaired + MAX_CONVERGENCE_SECONDS)
    up = sim.convergence_windows(repaired, sim.time)[0]
    repaired_probe = sim.generate_data(source, destination, ttl)
    sim.run(sim.time + DATA_GUARD_SECONDS)
    failed, restored = sim.results[failed_probe], sim.results[repaired_probe]
    if failed["status"] == "pending" or restored["status"] == "pending":
        raise RuntimeError("DATA_GUARD_SECONDS недостаточен для завершения DATA")
    if up["status"] == "converged" and restored["status"] != "delivered":
        raise RuntimeError("После сходимости пробный DATA не доставлен")
    return {"topology": topology, "node_count": node_count, "repeat": repeat, "seed": seed,
            "u": edge[0], "v": edge[1], "failure_time": started, "repair_time": repaired,
            "failure_status": down["status"], "repair_status": up["status"],
            "failure_convergence": down["convergence"], "detection_delay": detection,
            "after_detection": (max(0.0, down["convergence"] - detection)
                                if down["convergence"] is not None and detection is not None else None),
            "repair_convergence": up["convergence"], "data_ttl": ttl,
            "failure_probe": failed["status"],
            "failure_probe_hops": len(sim.packets[failed_probe].path) - 1,
            "repair_probe": restored["status"],
            "repair_probe_hops": len(sim.packets[repaired_probe].path) - 1,
            "repair_probe_ttl_remaining": sim.packets[repaired_probe].ttl}


def main():
    if not NODE_COUNTS or not TOPOLOGIES or type(REPEATS) is not int or REPEATS < 2:
        raise ValueError("Нужны размеры сети, топологии и минимум два повтора")
    if any(type(n) is not int or n < 3 for n in NODE_COUNTS):
        raise ValueError("Размер сети должен быть целым и не меньше трёх")
    for value in (WARMUP_SECONDS, MAX_CONVERGENCE_SECONDS, DATA_GUARD_SECONDS):
        if not math.isfinite(value) or value <= 0:
            raise ValueError("Интервалы наблюдения должны быть положительными")
    if type(TTL_MULTIPLIER) is not int or TTL_MULTIPLIER < 1:
        raise ValueError("TTL_MULTIPLIER должен быть положительным целым")
    if DATA_GUARD_SECONDS <= (max(NODE_COUNTS) - 1) * LINK_DELAY:
        raise ValueError("Увеличьте DATA_GUARD_SECONDS для выбранной длины цепи")
    settings = dict(link_cost=LINK_COST, link_delay=LINK_DELAY, hello_interval=HELLO_INTERVAL,
                    dead_interval=DEAD_INTERVAL, retransmit_interval=LSA_RETRANSMIT_INTERVAL)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    metadata = dict(settings=settings, node_counts=NODE_COUNTS, topologies=TOPOLOGIES,
                    warmup=WARMUP_SECONDS, convergence_limit=MAX_CONVERGENCE_SECONDS,
                    data_guard=DATA_GUARD_SECONDS, ttl_multiplier=TTL_MULTIPLIER,
                    repeats=REPEATS, seed=RANDOM_SEED)
    (OUTPUT_DIR / "settings.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    rows = []
    for node_count in NODE_COUNTS:
        for topology in TOPOLOGIES:
            for repeat in range(REPEATS):
                row = run_case(topology, node_count, repeat + 1, RANDOM_SEED + repeat, settings)
                rows.append(row)
                write_csv(OUTPUT_DIR / "runs.csv", rows)
                print(f"n={node_count}, {topology}, {repeat + 1}/{REPEATS}: "
                      f"convergence={row['failure_convergence']}, "
                      f"after_detection={row['after_detection']}", flush=True)
    export_scaling(OUTPUT_DIR)


if __name__ == "__main__":
    main()
