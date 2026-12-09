"""Диагностическая сетка: измеренный RTT, окно и порог преждевременных повторов."""
import json

import matplotlib.pyplot as plt

from analysis import RESULTS, percentile, run_case, write_csv
from arq import Receiver, Sender
from simulation import Simulation, network_links

WINDOWS = (8, 16, 32)
TIMEOUTS = (.15, .20, .225, .25, .275, .30, .35, .40, .50, .75, 1.)
MEASUREMENT_SECONDS = 40.
REFERENCE_SECONDS = 15.
RANDOM_SEED = 42
OUTPUT_DIR = RESULTS / "calibration"


def reference(window, delay_scale=1., rate_scale=1.):
    links = network_links()
    for link in links:
        link.delay *= delay_scale
        link.rate *= rate_scale
    sim = Simulation(links=links)
    sim.settle()
    sim.sender = Sender(sim, "SR", window, 10.)
    sim.receiver = Receiver(sim, "SR", window)
    sim.sender.start()
    sim.run(25.)
    cold_max = max(rtt for _,rtt in sim.sender.rtt_samples)
    initial = sim.counts["useful_blocks"]
    sim.run(25. + REFERENCE_SECONDS)
    rtts = [rtt for stamp,rtt in sim.sender.rtt_samples if stamp > 25.]
    return dict(window=window, delay_scale=delay_scale, rate_scale=rate_scale,
                goodput_kbps=8*(sim.counts["useful_blocks"]-initial)/REFERENCE_SECONDS,
                rtt_min=min(rtts), rtt_median=percentile(rtts,.5), rtt_p95=percentile(rtts),
                rtt_max=max(rtts), startup_rtt_max=cold_max)


def main():
    OUTPUT_DIR.mkdir(parents=True,exist_ok=True)
    settings = dict(windows=WINDOWS, timeouts=TIMEOUTS, duration=MEASUREMENT_SECONDS, seed=RANDOM_SEED)
    (OUTPUT_DIR/"settings.json").write_text(json.dumps(settings,indent=2),encoding="utf-8")
    references = [reference(window, delay_scale, rate_scale) for window in WINDOWS
                  for delay_scale,rate_scale in ((1.,1.), (2.,1.), (1.,.5))]
    write_csv(OUTPUT_DIR/"reference.csv",references)
    rows = []
    for window in WINDOWS:
        for timeout in TIMEOUTS:
            for protocol in ("GBN", "SR"):
                row, *_ = run_case(protocol,0.,10.,RANDOM_SEED,duration=MEASUREMENT_SECONDS,
                                   window=window,timeout=timeout)
                rows.append(row)
                write_csv(OUTPUT_DIR/"runs.csv",rows)
                print(f"W={window}, tau={timeout}, {protocol}: {row['goodput_kbps']:.1f} kbit/s, "
                      f"repeats/block={row['retrans_per_block']:.3f}",flush=True)
    fig,axes = plt.subplots(1,2,figsize=(11,4))
    for axis,protocol in zip(axes,("GBN","SR")):
        for window in WINDOWS:
            group = [r for r in rows if r["protocol"]==protocol and r["window"]==window]
            axis.plot([r["timeout"] for r in group],[r["goodput_kbps"] for r in group],marker="o",label=f"W={window}")
        axis.set(xlabel="Тайм-аут, с",ylabel=f"Полезная скорость {protocol}, кбит/с")
        axis.grid(alpha=.25)
        axis.legend()
    fig.tight_layout()
    fig.savefig(OUTPUT_DIR/"threshold.png",dpi=180)
    plt.close(fig)


if __name__ == "__main__":
    main()
