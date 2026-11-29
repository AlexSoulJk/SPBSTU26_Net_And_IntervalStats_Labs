"""Линия, кольцо, звезда: один тихий обрыв, обход и восстановление. Run в IDE."""

import json
from pathlib import Path

from analysis import export_topologies, write_csv
from simulation import Simulation

NODE_COUNT = 8
TOPOLOGIES = ("line", "ring", "star")
LINK_COST = 1.0
LINK_DELAY = 0.05
HELLO_INTERVAL = 1.0
DEAD_INTERVAL = 4.0
LSA_RETRANSMIT_INTERVAL = 0.5
WARMUP_SECONDS = 10.0
FAILURE_TIME = 20.25
REPAIR_TIME = 60.25
MAX_CONVERGENCE_SECONDS = 30.0
OUTPUT_DIR = Path(__file__).resolve().parents[1] / "Report" / "results" / "topologies"


def main():
    if not (WARMUP_SECONDS < FAILURE_TIME
            and FAILURE_TIME + MAX_CONVERGENCE_SECONDS < REPAIR_TIME):
        raise ValueError("Нужны отдельные интервалы до отказа, после отказа и после восстановления")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    tables, packets, observations, windows, events, detections, databases = [], [], [], [], [], [], []
    settings = dict(node_count=NODE_COUNT, link_cost=LINK_COST, link_delay=LINK_DELAY,
                    hello_interval=HELLO_INTERVAL, dead_interval=DEAD_INTERVAL,
                    retransmit_interval=LSA_RETRANSMIT_INTERVAL)
    metadata = dict(settings=settings, failure_time=FAILURE_TIME, repair_time=REPAIR_TIME,
                    warmup=WARMUP_SECONDS, convergence_limit=MAX_CONVERGENCE_SECONDS,
                    topologies=TOPOLOGIES)
    (OUTPUT_DIR / "settings.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    for topology in TOPOLOGIES:
        sim = Simulation(topology, trace=True, **settings)
        edge = ((NODE_COUNT // 2 - 1, NODE_COUNT // 2) if topology == "line"
                else (0, NODE_COUNT - 1))
        sim.at(FAILURE_TIME, sim.set_link, *edge, False)
        sim.at(REPAIR_TIME, sim.set_link, *edge, True)
        source = 1 if topology == "star" else 0
        pairs = [(source, NODE_COUNT - 1), (NODE_COUNT - 1, 0), (NODE_COUNT // 2, 0)]
        pairs = list(dict.fromkeys((u, v) for u, v in pairs if u != v))
        phases = (("initial", WARMUP_SECONDS), ("transition", FAILURE_TIME + LINK_DELAY),
                  ("failed", FAILURE_TIME + MAX_CONVERGENCE_SECONDS),
                  ("recovered", REPAIR_TIME + MAX_CONVERGENCE_SECONDS))
        for phase, when in phases:
            sim.run(when)
            if phase != "transition" and not sim.converged:
                raise RuntimeError(f"{topology}: нет сходимости на этапе {phase}")
            tables.extend({"topology": topology, **row} for row in sim.routing_rows(phase))
            databases.extend({"topology": topology, "phase": phase, "router": node,
                              "origin": origin, "sequence": lsa.sequence,
                              "links": ";".join(f"{peer}:{cost:g}" for peer, cost in lsa.links)}
                             for node, router in sim.routers.items() for origin, lsa in router.lsdb.items())
            for u, v in pairs:
                packet_id = sim.generate_data(u, v)
                sim.results[packet_id].update(phase=phase, topology=topology)
        end = sim.time
        windows.extend({"topology": topology, **row}
                       for row in sim.convergence_windows(FAILURE_TIME, end))
        for node, peer in (edge, edge[::-1]):
            down = [row["time"] for row in sim.neighbor_events
                    if row["kind"] == "neighbor_down" and row["router"] == node
                    and row["peer"] == peer and FAILURE_TIME <= row["time"] < REPAIR_TIME]
            detections.append({"topology": topology, "router": node, "peer": peer,
                               "detection_delay": down[0] - FAILURE_TIME if down else None})
        sim.drain_data()
        sim.observe()
        packets.extend(sim.results.values())
        observations.extend({"topology": topology, **row} for row in sim.observations)
        events.extend({"topology": topology, **row} for row in sim.log)
        print(f"{topology}: маршруты проверены, DATA={len(sim.results)}, "
              f"сходимость={[round(r['convergence'], 3) for r in windows if r['topology'] == topology]}",
              flush=True)
    for filename, rows in (("routes.csv", tables), ("packets.csv", packets),
                           ("observations.csv", observations), ("changes.csv", windows),
                           ("events.csv", events), ("detections.csv", detections), ("lsdb.csv", databases)):
        write_csv(OUTPUT_DIR / filename, rows)
    export_topologies(OUTPUT_DIR)


if __name__ == "__main__":
    main()
