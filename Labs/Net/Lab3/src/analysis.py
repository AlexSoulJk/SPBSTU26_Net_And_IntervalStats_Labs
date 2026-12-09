"""Измерения прогонов, парная статистика и экспорт рисунков/таблиц."""

import bisect
import csv
import json
import math
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from statistics import mean, stdev

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from scipy.stats import t

from arq import Receiver, Sender
from simulation import Simulation, failure_schedule

RESULTS = Path(__file__).resolve().parents[1] / "Report" / "results"


def write_csv(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def read_csv(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def mean_ci(values):
    values = [float(v) for v in values if v is not None and v != ""]
    if not values:
        return None, None
    average = mean(values)
    if len(values) < 2:
        return average, None
    margin = float(t.ppf(.975, len(values) - 1)) * stdev(values) / math.sqrt(len(values))
    return average, 0. if margin < 1e-12 else margin


def format_estimate(average, margin=None):
    if average is None:
        return r"\textemdash"
    if not margin:
        return "$" + format(average, ".3g").replace(".", "{,}") + "$"
    uncertainty = Decimal(str(margin))
    place = uncertainty.adjusted() - 1
    rounded = uncertainty.quantize(Decimal(1).scaleb(place), rounding=ROUND_HALF_UP)
    place = rounded.adjusted() - 1
    quantum = Decimal(1).scaleb(place)
    a = format(Decimal(str(average)).quantize(quantum, rounding=ROUND_HALF_UP), "f").replace(".", "{,}")
    b = format(uncertainty.quantize(quantum, rounding=ROUND_HALF_UP), "f").replace(".", "{,}")
    return f"${a}\\pm{b}$"


def percentile(values, fraction=.95):
    if not values:
        return None
    ordered = sorted(values)
    x = (len(ordered) - 1) * fraction
    lower = int(x)
    return ordered[lower] + (ordered[math.ceil(x)] - ordered[lower]) * (x - lower)


def time_average(observations, start, end, key):
    total = 0.
    for index, row in enumerate(observations):
        stop = observations[index + 1]["time"] if index + 1 < len(observations) else end
        duration = min(stop, end) - max(row["time"], start)
        if duration > 0:
            total += duration * row[key]
    return total / (end - start)


def event_windows(changes, observations, delivery_times, start, end):
    changes = [r for r in changes if start <= r["time"] < end]
    times = [r["time"] for r in observations]
    windows = []
    for index, change in enumerate(changes):
        when = change["time"]
        stop = changes[index + 1]["time"] if index + 1 < len(changes) else end
        first = bisect.bisect_right(times, when) - 1
        last = bisect.bisect_left(times, stop)
        initial = observations[first]
        candidate = {key: when if initial[key] else None for key in ("correct", "ready")}
        for state in observations[first + 1:last]:
            for key in candidate:
                if not state[key]:
                    candidate[key] = None
                elif candidate[key] is None:
                    candidate[key] = state["time"]
        row = dict(**change, window_end=stop, observed=stop-when,
                   censor_reason="next_change" if index + 1 < len(changes) else "observation_end")
        for key, prefix in (("correct", "net"), ("ready", "flow")):
            finished = candidate[key]
            row[prefix + "_time"] = finished - when if finished is not None else None
            row[prefix + "_status"] = ("censored" if finished is None else
                                        "zero" if finished == when else "converged")
        if not initial["physical"]:
            row["flow_status"] = "physically_unreachable"
        row["post_time"], row["post_status"] = None, "not_applicable"
        if row["flow_status"] == "converged":
            ready = candidate["ready"]
            at = bisect.bisect_left(delivery_times, ready)
            if at < len(delivery_times) and delivery_times[at] < stop:
                row["post_time"], row["post_status"] = delivery_times[at] - ready, "converged"
            else:
                row["post_status"] = "censored"
        windows.append(row)
    return windows


def run_case(protocol, rate, repair_time, seed, duration=600., window=16, timeout=1.,
             warmup=20., flow_warmup=10., queue_limit=64, trace=False,
             link_delay_scale=1., link_rate_scale=1.):
    if duration <= 0 or warmup <= 0 or flow_warmup < 0:
        raise ValueError("Некорректная длительность")
    from simulation import network_links
    links = network_links()
    for link in links:
        link.delay *= link_delay_scale
        link.rate *= link_rate_scale
    sim = Simulation(links=links, queue_limit=queue_limit, trace=trace)
    sim.settle(warmup)
    sim.sender = Sender(sim, protocol, window, timeout)
    sim.receiver = Receiver(sim, protocol, window)
    sim.sender.start()
    sim.run(sim.time + flow_warmup)
    start, end = sim.time, sim.time + duration
    counts, sender_counts = sim.counts.copy(), sim.sender.stats.copy()
    schedule = failure_schedule(sim.links, start, end, rate, repair_time, seed)
    for when, u, v, up in schedule:
        sim.at(when, sim.set_link, u, v, up)
    samples = []
    previous = [start, sim.counts["useful_blocks"], sim.sender.stats["retransmissions"]]

    def sample():
        if sim.dirty:
            sim.observe()
        dt = sim.time - previous[0]
        samples.append(dict(time=sim.time, goodput_kbps=8 * (sim.counts["useful_blocks"]-previous[1]) / dt,
                            retransmissions=(sim.sender.stats["retransmissions"]-previous[2]) / dt,
                            **{key: sim.observations[-1][key] for key in ("down", "physical", "ready", "path")}))
        previous[:] = [sim.time, sim.counts["useful_blocks"], sim.sender.stats["retransmissions"]]

    for index in range(1, math.ceil(duration) + 1):
        sim.at(min(start + index, end), sample)
    sim.run(end)
    delivered = [row for row in sim.receiver.deliveries if start < row[0] <= end]
    delivery_times = [row[0] for row in sim.receiver.deliveries]
    windows = event_windows(sim.changes, sim.observations, delivery_times, start, end)
    delta = Counter({key: value-counts[key] for key, value in sim.counts.items()})
    repeats = sim.sender.stats["retransmissions"] - sender_counts["retransmissions"]
    rtts = [rtt for stamp, rtt in sim.sender.rtt_samples if start < stamp <= end]
    gaps = [b[0]-a[0] for a, b in zip(sim.receiver.deliveries, sim.receiver.deliveries[1:])
            if start < b[0] <= end]
    row = dict(protocol=protocol, failure_rate=rate, repair_time=repair_time, seed=seed,
               duration=duration, window=window, timeout=timeout, generated=delta["generated_DATA"],
               ack_rtt_median=percentile(rtts, .5), ack_rtt_p95=percentile(rtts),
               link_delay_scale=link_delay_scale, link_rate_scale=link_rate_scale,
               delivered=len(delivered), goodput_kbps=8*len(delivered)/duration,
               retransmissions=repeats, retrans_per_block=repeats/len(delivered) if delivered else None,
               delay_mean=mean(r[2] for r in delivered) if delivered else None,
               delay_p95=percentile([r[2] for r in delivered]), gap_mean=mean(gaps) if gaps else None,
               gap_p95=percentile(gaps), gap_max=max(gaps) if gaps else None,
               outstanding=len(sim.sender.pending), buffered=len(sim.receiver.buffer), changes=len(windows),
               control_kbps=sum(delta[f"bytes_{kind}"] for kind in ("HELLO", "UPDATE", "ACK"))*8/duration/1000)
    for key in ("physical", "ready", "correct", "down0", "down1", "down2plus"):
        row[key + "_fraction"] = time_average(sim.observations, start, end, key)
    for direction, up in (("failure", False), ("repair", True)):
        group = [r for r in windows if r["up"] == up]
        for status in ("zero", "converged", "censored"):
            row[f"net_{direction}_{status}"] = sum(r["net_status"] == status for r in group)
        positives = [r["net_time"] for r in group if r["net_status"] == "converged"]
        row[f"net_{direction}_mean"] = mean(positives) if positives else None
        row[f"net_{direction}_censored_fraction"] = (sum(r["net_status"] == "censored" for r in group)/len(group)
                                                    if group else None)
    post = [r["post_time"] for r in windows if r["post_status"] == "converged"]
    applicable = [r for r in windows if r["post_status"] != "not_applicable"]
    row["post_mean"] = mean(post) if post else None
    row["post_censored_fraction"] = (sum(r["post_status"] == "censored" for r in applicable)/len(applicable)
                                     if applicable else None)
    row["flow_unreachable_events"] = sum(r["flow_status"] == "physically_unreachable" for r in windows)
    row["flow_censored_events"] = sum(r["flow_status"] == "censored" for r in windows)
    row["path_changes"] = sum(a["path"] != b["path"] for a, b in zip(sim.observations, sim.observations[1:])
                              if start < b["time"] <= end)
    for kind in ("DATA", "TACK", "HELLO", "UPDATE", "ACK"):
        for reason in ("no_route", "ttl", "queue_full", "link_down"):
            row[f"drop_{kind}_{reason}"] = delta[f"drop_{kind}_{reason}"]
    if len(delivered) != delta["useful_blocks"]:
        raise RuntimeError("Расходятся счётчик и журнал полезной доставки")
    return row, windows, samples, schedule, sim.observations, sim.log


def run_series(name, parameter, cases, repeats=10, seed=42, **settings):
    if type(repeats) is not int or repeats < 2:
        raise ValueError("Нужно минимум два независимых повтора")
    folder = RESULTS / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "settings.json").write_text(json.dumps(dict(parameter=parameter, cases=cases, repeats=repeats,
                                            seed=seed, settings=settings), indent=2), encoding="utf-8")
    runs, episodes, samples, schedules = [], [], [], []
    for case in cases:
        for repeat in range(repeats):
            for protocol in ("GBN", "SR"):
                trace = name == "failures" and case["rate"] == .005 and repeat == 0
                result, windows, series, schedule, observations, log = run_case(
                    protocol, seed=seed+repeat, trace=trace,
                    **{k: v for k, v in case.items() if k != "x"}, **settings)
                tags = dict(x=case["x"], repeat=repeat+1, seed=seed+repeat, protocol=protocol)
                runs.append(dict(**result, x=case["x"], repeat=repeat+1))
                episodes.extend(dict(**tags, **row) for row in windows)
                samples.extend(dict(**tags, **row) for row in series)
                if protocol == "GBN":
                    schedules.extend(dict(x=case["x"], seed=seed+repeat, time=w, u=u, v=v, up=up)
                                     for w, u, v, up in schedule)
                if trace:
                    write_csv(folder / f"demo_{protocol}_observations.csv", observations)
                    write_csv(folder / f"demo_{protocol}_events.csv", log)
                write_csv(folder / "runs.csv", runs)
                print(f"{name} x={case['x']}, {repeat+1}/{repeats}, {protocol}: "
                      f"{result['goodput_kbps']:.1f} kbit/s, {result['changes']} events", flush=True)
    write_csv(folder / "episodes.csv", episodes)
    write_csv(folder / "timeseries.csv", samples)
    write_csv(folder / "schedule.csv", schedules)
    export_results(folder)


def speed_episodes(samples, duration, reference, threshold=.9, stable_bins=3):
    """Падение скорости и возврат к опорной скорости; физические события могут перекрываться."""
    start = float(samples[-1]["time"]) - duration
    previous = start
    active = candidate = None
    streak = 0
    degraded = 0.
    episodes = []
    for row in samples:
        stamp = float(row["time"])
        low = float(row["goodput_kbps"]) < threshold * reference
        if low:
            degraded += stamp - previous
            if active is None:
                active = previous
            streak, candidate = 0, None
        elif active is not None:
            if streak == 0:
                candidate = previous
            streak += 1
            if streak >= stable_bins:
                episodes.append(dict(start=active, end=candidate, duration=candidate-active, status="converged"))
                active = candidate = None
                streak = 0
        previous = stamp
    if active is not None:
        episodes.append(dict(start=active, end=previous, duration=previous-active, status="censored"))
    return degraded / duration, episodes


def _figure(path, caption, width=".97"):
    return (r"\begin{figure}[H]\centering" + "\n" +
            f"\\includegraphics[width={width}\\textwidth]{{{path}}}\n" +
            f"\\caption{{{caption}}}\\end{{figure}}\n")


def export_results(folder):
    folder = Path(folder)
    runs = read_csv(folder / "runs.csv")
    metadata = json.loads((folder / "settings.json").read_text(encoding="utf-8"))
    xlabel = metadata["parameter"]
    has_events = any(int(r["changes"]) for r in runs)
    transport_series = folder.name in ("timeout", "timeout_control")
    if transport_series:
        # Контроль при достаточном тайм-ауте задаёт потенциал сети, не понижаем его для плохого режима.
        controls = read_csv(RESULTS / "timeout_control" / "runs.csv")
        ref_timeout = max(float(r["timeout"]) for r in controls)
        reference = mean(float(r["goodput_kbps"]) for r in controls if float(r["timeout"]) == ref_timeout)
        series = read_csv(folder / "timeseries.csv")
        speed_windows = []
        for run in runs:
            group = [r for r in series if r["x"] == run["x"] and r["seed"] == run["seed"] and r["protocol"] == run["protocol"]]
            fraction, windows = speed_episodes(group, float(run["duration"]), reference)
            completed = [r["duration"] for r in windows if r["status"] == "converged"]
            run["degraded_fraction"] = fraction
            run["speed_recovery_mean"] = mean(completed) if completed else ""
            run["speed_recovery_censored_fraction"] = sum(r["status"] == "censored" for r in windows)/len(windows) if windows else ""
            speed_windows.extend(dict(x=run["x"],seed=run["seed"],protocol=run["protocol"],**row) for row in windows)
        write_csv(folder / "runs.csv", runs)
        write_csv(folder / "speed_episodes.csv", speed_windows)
    xs = sorted({float(r["x"]) for r in runs})
    metrics = {"goodput_kbps": "Полезная скорость, кбит/с", "retrans_per_block": "Повторов на доставленный блок",
               "net_failure_mean": "Релаксация после разрыва, с",
               "net_failure_censored_fraction": "Доля незавершённых перестроек",
               "post_mean": "Ожидание после готовности пути, с", "ready_fraction": "Доля времени готовности пути",
               "post_censored_fraction": "Доля незавершённых ожиданий доставки",
               "physical_fraction": "Доля физической доступности", "delay_p95": "95-й процентиль задержки, с",
               "gap_p95": "95-й процентиль паузы, с", "net_repair_mean": "Релаксация после восстановления, с"}
    if transport_series:
        metrics.update(degraded_fraction="Доля времени со скоростью ниже 90% опорной",
                       speed_recovery_mean="Восстановление скорости, с",
                       speed_recovery_censored_fraction="Доля незавершённых восстановлений скорости")
    summary, paired = [], []
    for x in xs:
        for metric in metrics:
            for protocol in ("GBN", "SR"):
                values = [r[metric] for r in runs if float(r["x"]) == x and r["protocol"] == protocol]
                a, b = mean_ci(values)
                summary.append(dict(x=x, protocol=protocol, metric=metric, mean=a, ci95=b,
                                    count=sum(v != "" for v in values)))
            group = [r for r in runs if float(r["x"]) == x]
            differences = []
            for seed in sorted({r["seed"] for r in group}):
                values = {r["protocol"]: r[metric] for r in group if r["seed"] == seed}
                if all(values.get(p) not in (None, "") for p in ("GBN", "SR")):
                    differences.append(float(values["SR"])-float(values["GBN"]))
            a, b = mean_ci(differences)
            paired.append(dict(x=x, metric=metric, mean_difference=a, ci95=b, count=len(differences)))
    write_csv(folder / "summary.csv", summary)
    write_csv(folder / "paired.csv", paired)
    for filename, pair in (("throughput", ("goodput_kbps", "retrans_per_block")),
                           ("relaxation", (("speed_recovery_mean", "degraded_fraction") if transport_series else
                                           ("net_failure_mean", "net_failure_censored_fraction"))),
                           ("delivery", ("post_mean", "ready_fraction"))):
        if not has_events and filename != "throughput":
            continue
        fig, axes = plt.subplots(1, 2, figsize=(11, 3.8))
        for axis, metric in zip(axes, pair):
            for protocol in ("GBN", "SR"):
                points = [r for r in summary if r["protocol"] == protocol and r["metric"] == metric]
                y = [r["mean"] if r["mean"] is not None else math.nan for r in points]
                errors = [r["ci95"] if r["ci95"] is not None else 0 for r in points]
                axis.errorbar(xs, y, yerr=errors, marker="o" if protocol == "GBN" else "s",
                              linestyle="-" if protocol == "GBN" else "--", capsize=3, label=protocol)
                axis.fill_between(xs, [a-b for a,b in zip(y,errors)], [a+b for a,b in zip(y,errors)], alpha=.12)
            axis.set(xlabel=xlabel, ylabel=metrics[metric])
            if transport_series:
                axis.set_xscale("log",base=2)
            axis.set_xticks(xs, [format(x, ".3g").replace(".", ",") for x in xs])
            if "λ" in xlabel:
                axis.tick_params(axis="x", labelrotation=30)
            axis.grid(alpha=.25)
            axis.legend()
        fig.tight_layout()
        fig.savefig(folder / f"{filename}.png", dpi=180)
        plt.close(fig)
    report = [_figure(f"results/{folder.name}/throughput.png", "Полезная скорость и повторные передачи.")]
    tables = [("Передача данных", ("goodput_kbps", "retrans_per_block", "ready_fraction"))]
    if has_events:
        tables.append(("Восстановление передачи", ("post_mean", "degraded_fraction", "speed_recovery_mean", "speed_recovery_censored_fraction"))
                      if transport_series else
                      ("Релаксация и возобновление доставки", ("net_failure_mean", "net_failure_censored_fraction", "post_mean", "post_censored_fraction")))
    for caption, columns in tables:
        labels = {"goodput_kbps": r"\shortstack{Скорость,\\кбит/с}", "retrans_per_block": r"\shortstack{Повторов\\на блок}",
                  "ready_fraction": r"\shortstack{Готовность\\пути}", "net_failure_mean": r"\shortstack{Релаксация,\\с}",
                  "net_failure_censored_fraction": r"\shortstack{Незавершённые\\перестройки}",
                  "post_mean": r"\shortstack{Ожидание\\доставки, с}",
                  "post_censored_fraction": r"\shortstack{Незавершённые\\ожидания}",
                  "degraded_fraction": r"\shortstack{Доля\\деградации}",
                  "speed_recovery_mean": r"\shortstack{Восстановление\\скорости, с}",
                  "speed_recovery_censored_fraction": r"\shortstack{Незавершённые\\восстановления}"}
        report.extend([r"\begin{table}[H]\centering\footnotesize", f"\\caption{{{caption}}}",
                       r"\setlength{\tabcolsep}{6pt}\renewcommand{\arraystretch}{1.15}",
                       r"\begin{tabular}{r l " + "r " * len(columns) + r"}\toprule",
                       "$x$ & Протокол & " + " & ".join(labels[m] for m in columns) + r" \\\midrule"])
        for x in xs:
            for protocol in ("GBN", "SR"):
                cells = [format_estimate(x), protocol]
                for metric in columns:
                    point = next(r for r in summary if r["x"] == x and r["protocol"] == protocol and r["metric"] == metric)
                    cells.append(format_estimate(point["mean"], point["ci95"]))
                report.append(" & ".join(cells) + r" \\")
        report.append(r"\bottomrule\end{tabular}\end{table}")
        if caption == "Передача данных" and has_events:
            report.append(r"\clearpage")
            report.append(_figure(f"results/{folder.name}/relaxation.png",
                          "Восстановление полезной скорости и доля времени её деградации." if transport_series else
                          "Время релаксации и незавершённые перестройки."))
    (folder / "report.tex").write_text("\n".join(report), encoding="utf-8")


def export_assets():
    from matplotlib.patches import FancyArrowPatch
    from simulation import network_links
    RESULTS.mkdir(parents=True, exist_ok=True)
    positions = {0:(0,2), 1:(2,2), 2:(0,0), 3:(2,0), 4:(4,2), 5:(6,2),
                 6:(4,0), 7:(6,0), 8:(8,2), 9:(10,2), 10:(8,0), 11:(10,0)}
    fig, axis = plt.subplots(figsize=(11,4))
    for link in network_links():
        color = "#62748c" if link.cost == 1 else "#237bb5" if link.cost == 2 else "#ce7925"
        curve = .4 if (link.u, link.v) == (3,10) else -.65 if (link.u,link.v) == (6,9) else 0
        axis.add_patch(FancyArrowPatch(positions[link.u], positions[link.v], arrowstyle="-",
                       connectionstyle=f"arc3,rad={curve}", linewidth=1.8, color=color, shrinkA=14, shrinkB=14,
                       linestyle="--" if link.cost == 6 else "-"))
    for node, (x,y) in positions.items():
        axis.scatter(x,y,s=650,facecolor="#eaf2f8" if node not in (0,11) else "#dcf0d7",
                     edgecolor="#233d50",zorder=3)
        axis.text(x,y,chr(65+node),ha="center",va="center",fontsize=13,zorder=4)
    for color, label in (("#62748c", "Внутри групп"), ("#237bb5", "Между группами"), ("#ce7925", "Обход D–K")):
        axis.plot([],[],color=color,label=label)
    axis.legend(loc="upper center",ncol=3,frameon=False)
    axis.set(xlim=(-.5,10.5),ylim=(-1.5,3.8))
    axis.axis("off")
    fig.tight_layout()
    fig.savefig(RESULTS / "topology.png",dpi=180,bbox_inches="tight")
    plt.close(fig)

    folder = RESULTS / "failures"
    if not (folder / "timeseries.csv").exists():
        return
    samples = [r for r in read_csv(folder / "timeseries.csv")
               if float(r["x"]) == .005 and int(r["seed"]) == 42 and 40 <= float(r["time"]) <= 160]
    schedule = [r for r in read_csv(folder / "schedule.csv") if float(r["x"]) == .005 and int(r["seed"]) == 42]
    intervals = {}
    for row in schedule:
        edge = (int(row["u"]),int(row["v"]))
        if row["up"] == "False":
            intervals.setdefault(edge, []).append([float(row["time"]),630.])
        else:
            intervals[edge][-1][1] = float(row["time"])
    visible = {edge: spans for edge, spans in sorted(intervals.items()) if any(a < 160 and b > 40 for a,b in spans)}
    fig, axes = plt.subplots(4,1,figsize=(11,9),sharex=True,gridspec_kw={"height_ratios":[1.4,1,1,1]})
    for index,(edge, spans) in enumerate(visible.items()):
        for a,b in spans:
            axes[0].broken_barh([(a,b-a)],(index-.35,.7),facecolors="#b94c43")
    axes[0].set_yticks(range(len(visible)),[f"{chr(65+u)}–{chr(65+v)}" for u,v in visible])
    axes[0].set_ylabel("Отключённые каналы")
    for protocol in ("GBN", "SR"):
        group = [r for r in samples if r["protocol"] == protocol]
        x = [float(r["time"]) for r in group]
        axes[1].step(x,[float(r["ready"]) for r in group],where="post",label=protocol,
                     linestyle="-" if protocol == "GBN" else "--")
        axes[2].plot(x,[float(r["goodput_kbps"]) for r in group],label=protocol,alpha=.85)
        axes[3].plot(x,[float(r["retransmissions"]) for r in group],label=protocol,alpha=.85)
    axes[1].set_ylabel("Готовность пути")
    axes[2].set_ylabel("Скорость, кбит/с")
    axes[3].set_ylabel("Повторов / с")
    axes[3].set_xlabel("Модельное время, с")
    for axis in axes:
        axis.set_xlim(40,160)
        axis.grid(alpha=.2)
    axes[2].legend(loc="lower right")
    fig.tight_layout()
    fig.savefig(RESULTS / "timeline.png",dpi=180)
    plt.close(fig)
    text = [_figure("results/timeline.png", "Случайные разрывы, готовность пути и передача данных: seed 42, "
                    "$\\lambda=0{,}005$ с$^{-1}$, фрагмент 40--160 с.", ".89")]
    observations = read_csv(folder / "demo_GBN_observations.csv")
    initial = max((r for r in observations if float(r["time"]) <= 40), key=lambda r: float(r["time"]))
    paths = [dict(initial, time="40")]
    for row in observations:
        if 40 <= float(row["time"]) <= 160 and (not paths or paths[-1]["path"] != row["path"]):
            paths.append(row)
    text.extend([r"\begin{table}[H]\centering\small",r"\caption{Изменения действующего пути GBN в показанном фрагменте}",
                 r"\begin{tabular}{r l r}\toprule",r"Время, с & Путь A--L & Стоимость \\\midrule"])
    for row in paths:
        path = row["path"].replace("-","--") if row["path"] else "нет пути"
        text.append("$" + f"{float(row['time']):.2f}".replace(".","{,}") + "$ & " + path + " & " +
                    (format_estimate(float(row["cost"])) if row["cost"] else "--") + r" \\")
    text.append(r"\bottomrule\end{tabular}\end{table}")
    (RESULTS / "demo.tex").write_text("\n".join(text),encoding="utf-8")


def audit_results():
    """Проверить агрегаты по эпизодам и тождество физических событий в парных прогонах."""
    checked_runs = checked_events = 0
    schedules_by_seed = {}
    for name in ("failures", "burstiness", "timeout_control", "timeout"):
        folder = RESULTS / name
        runs, episodes = read_csv(folder / "runs.csv"), read_csv(folder / "episodes.csv")
        schedules = read_csv(folder / "schedule.csv")
        for run in runs:
            x, seed, protocol = float(run["x"]), int(run["seed"]), run["protocol"]
            events = [r for r in episodes if float(r["x"]) == x and int(r["seed"]) == seed and r["protocol"] == protocol]
            schedule = [r for r in schedules if float(r["x"]) == x and int(r["seed"]) == seed]
            identity = lambda r: (float(r["time"]), int(r["u"]), int(r["v"]), r["up"])
            assert list(map(identity, events)) == list(map(identity, schedule))
            assert len(events) == int(run["changes"])
            key = (float(run["failure_rate"]), float(run["repair_time"]), seed, float(run["duration"]))
            signature = list(map(identity, schedule))
            if key in schedules_by_seed:
                assert signature == schedules_by_seed[key]
            schedules_by_seed[key] = signature
            assert math.isclose(sum(float(run[k+"_fraction"]) for k in ("down0","down1","down2plus")),1.,abs_tol=1e-10)
            assert 0 <= float(run["ready_fraction"]) <= float(run["physical_fraction"]) + 1e-10 <= 1+1e-10
            assert math.isclose(float(run["goodput_kbps"]), 8*int(run["delivered"])/float(run["duration"]))
            if int(run["delivered"]):
                assert math.isclose(float(run["retrans_per_block"]),int(run["retransmissions"])/int(run["delivered"]))
            for direction, up in (("failure","False"),("repair","True")):
                group = [r for r in events if r["up"] == up]
                for status in ("zero","converged","censored"):
                    assert sum(r["net_status"] == status for r in group) == int(run[f"net_{direction}_{status}"])
                values = [float(r["net_time"]) for r in group if r["net_status"] == "converged"]
                if values:
                    assert math.isclose(mean(values),float(run[f"net_{direction}_mean"]),abs_tol=1e-10)
                else:
                    assert run[f"net_{direction}_mean"] == ""
            for event in events:
                assert float(event["time"]) < float(event["window_end"])
                for prefix in ("net","flow"):
                    if event[prefix+"_status"] == "censored":
                        assert event[prefix+"_time"] == ""
                    if event[prefix+"_time"]:
                        assert 0 <= float(event[prefix+"_time"]) < float(event["observed"])
            checked_runs += 1
            checked_events += len(events)
        summary = read_csv(folder / "summary.csv")
        for point in summary:
            values = [r[point["metric"]] for r in runs if r["protocol"] == point["protocol"] and float(r["x"]) == float(point["x"])]
            a,b = mean_ci(values)
            assert (point["mean"] == "") == (a is None)
            if a is not None:
                assert math.isclose(float(point["mean"]),a,abs_tol=1e-10)
                if b is not None:
                    assert math.isclose(float(point["ci95"]),b,abs_tol=1e-10)
    print(f"Audited {checked_runs} runs, {checked_events} event windows; schedules and estimates agree.")


def export_calibration():
    folder = RESULTS / "calibration"
    if not (folder / "runs.csv").exists():
        return
    references, runs = read_csv(folder / "reference.csv"), read_csv(folder / "runs.csv")
    text = ["При увеличении окна больше пакетов одновременно ожидают передачи и подтверждения. "
            "При ограниченной скорости каналов растут очереди и время получения ACK. "
            "В начале потока одновременная отправка всего окна дополнительно увеличивает "
            "ожидание последних блоков.\n",
            _figure("results/calibration/threshold.png", "Зависимость полезной скорости от тайм-аута и размера окна без физических отказов."),
            r"\begin{table}[H]\centering\small",r"\caption{Измеренное время подтверждения без повторных передач, с}",
            r"\begin{tabular}{r r r r}\toprule",
            r"$\sym{window}{W}$ & Медиана RTT & \shortstack{Максимум RTT\\при запуске потока} & \shortstack{Первый тайм-аут SR\\без повторов в окне} \\\midrule"]
    for window in (8,16,32):
        ref = next(r for r in references if int(r["window"])==window and float(r["delay_scale"])==float(r["rate_scale"])==1.)
        stable = min(float(r["timeout"]) for r in runs if int(r["window"])==window and r["protocol"]=="SR" and int(r["retransmissions"])==0)
        text.append(" & ".join([str(window),format_estimate(float(ref["rtt_median"])),
                                format_estimate(float(ref["startup_rtt_max"])),format_estimate(stable)]) + r" \\")
    text.extend([r"\bottomrule\end{tabular}\end{table}",
                 "Скачок скорости SR при $W=16$ между 0,3 и 0,35 с сопровождается "
                 "исчезновением постоянных преждевременных повторов. При коротком тайм-ауте "
                 "они дополнительно загружают очередь и задерживают ACK; увеличение времени "
                 "ожидания позволяет потоку выйти из этого режима.\n",
                 "Уменьшение скоростей каналов вдвое при $W=16$ повышает медиану RTT "
                 "с 0,266 до 0,534 с. Поэтому граница устойчивой передачи зависит "
                 "как от размера окна, так и от характеристик каналов.\n"])
    (folder/"report.tex").write_text("\n".join(text),encoding="utf-8")
