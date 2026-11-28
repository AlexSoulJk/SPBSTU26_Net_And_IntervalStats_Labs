"""Два потока, ненадёжный канал данных и надёжные подтверждения."""

import csv
import math
import random
import threading
import time
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from queue import Empty, Queue
from statistics import mean, stdev

UNCERTAINTY_SIGNIFICANT_DIGITS = 2


@dataclass(frozen=True)
class Packet:
    block_id: int
    payload: str


class MsgQueue:
    def __init__(self, loss_probability, seed):
        self.data = Queue()
        self.acks = Queue()
        self.rng = random.Random(seed)
        self.loss_probability = loss_probability
        self.attempts = 0
        self.losses = 0
        self.unique_sent = set()

    def send(self, packet):
        self.attempts += 1
        self.unique_sent.add(packet.block_id)
        if self.rng.random() < self.loss_probability:
            self.losses += 1
        else:
            self.data.put(packet)


class Receiver:
    def __init__(self, channel, protocol, window_size, stop):
        self.channel = channel
        self.protocol = protocol
        self.window_size = window_size
        self.stop = stop
        self.expected = 0
        self.buffer = {}
        self.delivered = []

    def run(self):
        while not self.stop.is_set():
            packet = self.channel.data.get()
            if packet is None:
                return
            number = packet.block_id
            if self.protocol == "GBN":
                if number == self.expected:
                    self.delivered.append(packet)
                    self.expected += 1
                self.channel.acks.put(self.expected - 1)
            else:
                if self.expected <= number < self.expected + self.window_size:
                    self.buffer[number] = packet
                elif number >= self.expected:
                    continue
                self.channel.acks.put(number)
                while self.expected in self.buffer:
                    self.delivered.append(self.buffer.pop(self.expected))
                    self.expected += 1


class Sender:
    def __init__(self, channel, protocol, packets, window_size, timeout, deadline, stop):
        self.channel = channel
        self.protocol = protocol
        self.packets = packets
        self.window_size = window_size
        self.timeout = timeout
        self.deadline = deadline
        self.stop = stop
        self.completed = False

    def run(self):
        base = next_id = 0
        sent_at = {}
        acknowledged = set()
        while base < len(self.packets) and not self.stop.is_set():
            if time.perf_counter() >= self.deadline:
                return
            while next_id < min(base + self.window_size, len(self.packets)):
                self.channel.send(self.packets[next_id])
                sent_at[next_id] = time.perf_counter()
                next_id += 1

            # GBN: таймер старейшего пакета. SR: ближайший из таймеров.
            expires = sent_at[base] if self.protocol == "GBN" else min(sent_at.values())
            wait = min(expires + self.timeout, self.deadline) - time.perf_counter()
            try:
                ack = self.channel.acks.get(timeout=max(0.0, wait))
            except Empty:
                now = time.perf_counter()
                if now >= self.deadline:
                    return
                if self.protocol == "GBN":
                    overdue = range(base, next_id)
                else:
                    overdue = [n for n, stamp in sent_at.items() if now - stamp >= self.timeout]
                for number in overdue:
                    self.channel.send(self.packets[number])
                    sent_at[number] = time.perf_counter()
                continue

            if not base <= ack < next_id:
                continue
            if self.protocol == "GBN":
                for number in range(base, ack + 1):
                    sent_at.pop(number, None)
                base = ack + 1
            else:
                acknowledged.add(ack)
                sent_at.pop(ack, None)
                while base in acknowledged:
                    acknowledged.remove(base)
                    base += 1
        self.completed = base == len(self.packets)


def simulate(protocol="GBN", packet_count=100, window_size=3, timeout=0.2,
             loss_probability=0.3, seed=42, max_run_seconds=300.0):
    """Запустить один прогон. k и t определены только при успешной доставке."""
    if protocol not in ("GBN", "SR"):
        raise ValueError("protocol должен быть GBN или SR")
    for name, value in (("packet_count", packet_count), ("window_size", window_size)):
        if type(value) is not int or value <= 0:
            raise ValueError(f"{name} должен быть положительным целым числом")
    for name, value in (("timeout", timeout), ("max_run_seconds", max_run_seconds)):
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"{name} должен быть конечным положительным числом")
    if not 0 <= loss_probability <= 1:
        raise ValueError("loss_probability должна принадлежать [0, 1]")

    packets = [Packet(n, f"block-{n}") for n in range(packet_count)]
    channel = MsgQueue(loss_probability, seed)
    stop = threading.Event()
    receiver = Receiver(channel, protocol, window_size, stop)
    started = time.perf_counter()
    sender = Sender(channel, protocol, packets, window_size, timeout,
                    started + max_run_seconds, stop)
    errors = []

    def guarded(action):
        try:
            action()
        except Exception as error:
            errors.append(error)
            stop.set()
            channel.data.put(None)

    receiving = threading.Thread(target=guarded, args=(receiver.run,), name="Receiver")
    sending = threading.Thread(target=guarded, args=(sender.run,), name="Sender")
    receiving.start()
    sending.start()
    try:
        sending.join()
        duration = time.perf_counter() - started
    finally:
        stop.set()
        channel.data.put(None)
        sending.join()
        receiving.join()
    if errors:
        raise RuntimeError("Ошибка потока моделирования") from errors[0]
    if sender.completed and receiver.delivered != packets:
        raise RuntimeError("Нарушен порядок или состав доставленных данных")
    return {
        "protocol": protocol, "packet_count": packet_count, "window_size": window_size,
        "timeout": timeout, "loss_probability": loss_probability, "seed": seed,
        "max_run_seconds": max_run_seconds,
        "status": "success" if sender.completed else "timeout",
        "attempts": channel.attempts, "losses": channel.losses,
        "retransmissions": channel.attempts - len(channel.unique_sent),
        "delivered": len(receiver.delivered),
        "k": packet_count / channel.attempts if sender.completed else None,
        "t": duration if sender.completed else None, "duration": duration,
    }


def run_experiment(*, protocols, values, varying, repeats, output_dir, seed, **settings):
    """Общий цикл экспериментов, CSV, сводка и два графика."""
    if type(repeats) is not int or repeats < 1:
        raise ValueError("repeats должен быть положительным целым числом")
    protocols, values = tuple(protocols), tuple(values)
    if varying not in ("loss_probability", "window_size") or not protocols or not values:
        raise ValueError("Нужны протоколы, значения и корректный изменяемый параметр")
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for index, value in enumerate(values):
        for protocol in protocols:
            for repeat in range(repeats):
                parameters = {**settings, varying: value}
                result = simulate(protocol=protocol, seed=seed + index * repeats + repeat,
                                  **parameters)
                result["repeat"] = repeat + 1
                rows.append(result)
                # Сохранять каждый прогон, чтобы не потерять данные при прерывании.
                _write_csv(output_dir / "runs.csv", rows)
                print(f"{protocol}, {varying}={value}, {repeat + 1}/{repeats}: "
                      f"{result['status']}, attempts={result['attempts']}, "
                      f"duration={result['duration']:.3f} s", flush=True)
    export_results(output_dir, varying)
    return rows


def mean_interval(values):
    """Среднее и полуширина точечного 95% t-интервала; при n < 2 ДИ неизвестен."""
    from scipy.stats import t

    if not values:
        return None, None
    average = mean(values)
    margin = (float(t.ppf(0.975, len(values) - 1)) * stdev(values) / math.sqrt(len(values))
              if len(values) >= 2 else None)
    return average, margin


def export_results(output_dir, varying):
    """Пересчитать сводку, 95% ДИ, графики и таблицу из runs.csv без симуляции."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    if varying not in ("loss_probability", "window_size"):
        raise ValueError("Неизвестный изменяемый параметр")
    output_dir = Path(output_dir)
    with (output_dir / "runs.csv").open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    groups = {}
    for row in rows:
        groups.setdefault((float(row[varying]), row["protocol"]), []).append(row)
    if not groups:
        raise ValueError("В runs.csv нет прогонов")
    summary = []
    for (value, protocol), group in sorted(groups.items()):
        successful = [row for row in group if row["status"] == "success"]
        result = {"protocol": protocol, varying: value, "successes": len(successful),
                  "failures": len(group) - len(successful)}
        for metric in ("k", "t"):
            result[f"mean_{metric}"], result[f"ci95_{metric}"] = mean_interval(
                [float(row[metric]) for row in successful])
        summary.append(result)
    _write_csv(output_dir / "summary.csv", summary)
    protocols = sorted({row["protocol"] for row in rows})
    labels = {"loss_probability": "Вероятность потери p", "window_size": "Размер окна W"}
    for metric, ylabel in (("k", "Коэффициент эффективности k"), ("t", "Время передачи t, с")):
        figure, axis = plt.subplots(figsize=(7, 4.5))
        for protocol in protocols:
            points = [row for row in summary if row["protocol"] == protocol]
            x = [row[varying] for row in points]
            y = [row[f"mean_{metric}"] if row[f"mean_{metric}"] is not None
                 else float("nan") for row in points]
            error = [row[f"ci95_{metric}"] if row[f"ci95_{metric}"] is not None
                     else float("nan") for row in points]
            line = axis.errorbar(x, y, yerr=error, marker="o", capsize=3,
                                 linewidth=1.6, label=protocol)
            axis.fill_between(x, [a - b for a, b in zip(y, error)],
                              [a + b for a, b in zip(y, error)],
                              color=line.lines[0].get_color(), alpha=0.15)
        axis.set(xlabel=labels[varying], ylabel=ylabel)
        axis.grid(alpha=0.3)
        axis.legend()
        figure.tight_layout()
        figure.savefig(output_dir / f"{metric}.png", dpi=160)
        plt.close(figure)
    write_report_table(output_dir, varying)
    return summary


def format_estimate(average, margin):
    """Две значащие цифры у полуширины ДИ; среднее до того же разряда."""
    average = Decimal(str(average))
    if margin is None or margin == "":
        place = average.adjusted() - UNCERTAINTY_SIGNIFICANT_DIGITS + 1
        rounded = average.quantize(Decimal(1).scaleb(place), rounding=ROUND_HALF_UP)
        return "$" + format(rounded, "f").replace(".", "{,}") + "$"
    margin = Decimal(str(margin))
    if margin == 0:
        return "$" + format(average.normalize(), "f").replace(".", "{,}") + r" \pm 0$"
    place = margin.adjusted() - UNCERTAINTY_SIGNIFICANT_DIGITS + 1
    rounded_margin = margin.quantize(Decimal(1).scaleb(place), rounding=ROUND_HALF_UP)
    # При переносе разряда (например, 0,0999 -> 0,10) сохранять две значащие цифры.
    place = rounded_margin.adjusted() - UNCERTAINTY_SIGNIFICANT_DIGITS + 1
    quantum = Decimal(1).scaleb(place)
    rounded_margin = rounded_margin.quantize(quantum, rounding=ROUND_HALF_UP)
    rounded_average = average.quantize(quantum, rounding=ROUND_HALF_UP)
    average_text = format(rounded_average, "f").replace(".", "{,}")
    margin_text = format(rounded_margin, "f").replace(".", "{,}")
    return f"${average_text} \\pm {margin_text}$"


def write_report_table(output_dir, varying):
    """Обновить LaTeX-таблицу из сохранённой сводки без повторения экспериментов."""
    output_dir = Path(output_dir)
    with (output_dir / "summary.csv").open(encoding="utf-8-sig", newline="") as stream:
        summary = list(csv.DictReader(stream))
    symbol, caption, label = {
        "loss_probability": ("p", "Зависимость результатов от вероятности потери", "loss"),
        "window_size": ("W", "Зависимость результатов от размера окна", "window"),
    }[varying]
    values = sorted({float(row[varying]) for row in summary})
    lookup = {(float(row[varying]), row["protocol"]): row for row in summary}

    def estimate(row, metric):
        if row is None or row[f"mean_{metric}"] == "":
            return r"\textemdash"
        return format_estimate(row[f"mean_{metric}"], row.get(f"ci95_{metric}", ""))

    lines = [
        "% Generated from summary.csv by simulation.write_report_table.",
        r"\begin{table}[H]", r"  \centering", r"  \small",
        f"  \\caption{{{caption}}}", f"  \\label{{tab:{label}}}",
        r"  \renewcommand{\arraystretch}{1.15}",
        r"  \setlength{\tabcolsep}{7pt}",
        r"  \begin{tabular}{r rr rr}", r"    \toprule",
        f"    \\sym{{{symbol}}}{{{symbol}}} & \\multicolumn{{2}}{{c}}{{GBN}} & \\multicolumn{{2}}{{c}}{{SR}} \\\\",
        r"    \cmidrule(lr){2-3}\cmidrule(lr){4-5}",
        r"    & $\sym{k}{\bar{k}}\pm\sym{delta-k}{\Delta k}$",
        r"    & $\sym{t}{\bar{t}}\pm\sym{delta-t}{\Delta t}$, с",
        r"    & $\sym{k}{\bar{k}}\pm\sym{delta-k}{\Delta k}$",
        r"    & $\sym{t}{\bar{t}}\pm\sym{delta-t}{\Delta t}$, с \\",
        r"    \midrule",
    ]
    for value in values:
        cells = [f"{value:g}".replace(".", ",")]
        for protocol in ("GBN", "SR"):
            row = lookup.get((value, protocol))
            cells.extend([estimate(row, "k"), estimate(row, "t")])
        lines.append("    " + " & ".join(cells) + r" \\")
    lines.extend([
        r"    \bottomrule", r"  \end{tabular}", r"  \par\smallskip",
        r"  {\footnotesize После $\pm$ указана полуширина 95\% доверительного интервала.\par}",
        r"\end{table}", "",
    ])
    (output_dir / "summary.tex").write_text("\n".join(lines), encoding="utf-8")


def _write_csv(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
