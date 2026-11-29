"""CSV, рисунки и LaTeX из результатов; расчёт не запускает симуляцию повторно."""

import csv
import json
import math
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from statistics import mean, stdev

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from scipy.stats import t

from simulation import topology_edges

NAMES = {"line": "Линия", "ring": "Кольцо", "star": "Звезда"}
PHASES = {"initial": "До отказа", "transition": "До обнаружения",
          "failed": "После перестройки", "recovered": "После восстановления"}
SIGNIFICANT_DIGITS = 2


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
    if not values:
        return None, None
    if len(values) > 1 and max(values) - min(values) <= 1e-12 * max(1.0, abs(mean(values))):
        return round(mean(values), 12), 0.0
    return mean(values), (float(t.ppf(0.975, len(values) - 1)) * stdev(values) / math.sqrt(len(values))
                          if len(values) > 1 else None)


def format_estimate(average, margin):
    if average is None or average == "":
        return r"\textemdash"
    average = Decimal(str(average))
    if margin is None or margin == "":
        return "$" + f"{float(average):.3g}".replace(".", "{,}") + "$"
    margin = Decimal(str(margin))
    if margin == 0:
        return "$" + format(average.normalize(), "f").replace(".", "{,}") + r"\pm0$"
    place = margin.adjusted() - SIGNIFICANT_DIGITS + 1
    rounded = margin.quantize(Decimal(1).scaleb(place), rounding=ROUND_HALF_UP)
    place = rounded.adjusted() - SIGNIFICANT_DIGITS + 1
    quantum = Decimal(1).scaleb(place)
    a = format(average.quantize(quantum, rounding=ROUND_HALF_UP), "f").replace(".", "{,}")
    b = format(rounded.quantize(quantum, rounding=ROUND_HALF_UP), "f").replace(".", "{,}")
    return f"${a}\\pm{b}$"


def _save_figure(figure, path):
    figure.tight_layout()
    figure.savefig(path, dpi=180)
    plt.close(figure)


def _picture(path, caption, width="0.95"):
    short = caption.split(". ")[0]
    return ("\\begin{figure}[H]\n\\centering\n"
            f"\\includegraphics[width={width}\\textwidth]{{{path}}}\n"
            f"\\caption[{short}]{{{caption}}}\n\\end{{figure}}\n")


def _pair(folder, first, second, caption):
    short = {"delivery_fraction": "Доставка DATA и служебный обмен",
             "physical_fraction": "Физическая доступность и действующие маршруты",
             "convergence": "Сходимость при непрерывных отказах",
             "failure_convergence": "Влияние размера сети на сходимость"}[first]
    return ("\\begin{figure}[H]\n\\centering\n"
            f"\\includegraphics[width=0.49\\textwidth]{{results/{folder}/{first}.png}}\\hfill\n"
            f"\\includegraphics[width=0.49\\textwidth]{{results/{folder}/{second}.png}}\n"
            f"\\caption[{short}]{{{caption}}}\n\\end{{figure}}\n")


def _positions(topology, n):
    if topology == "line":
        return {i: (i, 0) for i in range(n)}
    if topology == "ring":
        return {i: (math.cos(math.pi / 2 - 2 * math.pi * i / n),
                    math.sin(math.pi / 2 - 2 * math.pi * i / n)) for i in range(n)}
    return {0: (0, 0), **{i: (math.cos(2 * math.pi * (i - 1) / (n - 1)),
                             math.sin(2 * math.pi * (i - 1) / (n - 1))) for i in range(1, n)}}


def export_topologies(folder):
    folder = Path(folder)
    metadata = json.loads((folder / "settings.json").read_text(encoding="utf-8"))
    n = metadata["settings"]["node_count"]
    packets, routes = read_csv(folder / "packets.csv"), read_csv(folder / "routes.csv")
    changes, observations = read_csv(folder / "changes.csv"), read_csv(folder / "observations.csv")
    report = [r"\subsection{Маршруты при одиночном отказе}",
              "В каждом сценарии канал разрывается без немедленного уведомления узлов, "
              "затем восстанавливается. Таблицы показывают состояние маршрута выбранной пары "
              "и исход фактической пересылки DATA.\n"]
    for topology in metadata["topologies"]:
        source = 1 if topology == "star" else 0
        chosen = {row["phase"]: row for row in packets if row["topology"] == topology
                  and int(row["source"]) == source and int(row["destination"]) == n - 1}
        edge = next((int(row["u"]), int(row["v"])) for row in changes
                    if row["topology"] == topology and row["up"] == "False")
        positions = _positions(topology, n)
        figure, axes = plt.subplots(1, 3, figsize=(12, 3.5))
        for axis, phase in zip(axes, ("initial", "failed", "recovered")):
            for u, v in topology_edges(topology, n):
                broken = phase == "failed" and (u, v) == edge
                axis.plot([positions[u][0], positions[v][0]], [positions[u][1], positions[v][1]],
                          color="crimson" if broken else "0.7", linestyle="--" if broken else "-",
                          linewidth=1.8, zorder=1)
            packet = chosen[phase]
            if packet["status"] == "delivered":
                path = [int(node) for node in packet["path"].split("->")]
                axis.plot([positions[u][0] for u in path], [positions[u][1] for u in path],
                          color="tab:green", linewidth=3, zorder=2)
            for node, (x, y) in positions.items():
                axis.scatter(x, y, s=400, color="white", edgecolor="black", zorder=3)
                axis.text(x, y, str(node), ha="center", va="center", fontsize=16, zorder=4)
            axis.margins(0.16)
            axis.set_aspect("equal")
            if topology == "line":
                axis.set(xlim=(-0.55, n - 0.45), ylim=(-0.55, 0.55))
            axis.axis("off")
        figure.tight_layout()
        figure.savefig(folder / f"{topology}_paths.png", dpi=180, bbox_inches="tight", pad_inches=0.1)
        plt.close(figure)
        report.append(f"\\paragraph{{{NAMES[topology]}}}\n")
        report.append(_picture(f"results/topologies/{topology}_paths.png",
                               f"{NAMES[topology]}: слева исходная сеть, в центре сеть после "
                               "перестройки, справа после восстановления. Зелёным выделен "
                               "фактический путь DATA, красным пунктиром --- разорванный канал."))
        report.extend([r"\begin{table}[H]\centering\small",
                       f"\\caption{{Маршрут от узла {source} к узлу {n - 1}: {NAMES[topology].lower()}}}",
                       r"\begin{tabular}{l c c l}\toprule",
                       r"Этап & Следующий узел & Стоимость & DATA \\\midrule"])
        for phase in PHASES:
            route = next(row for row in routes if row["topology"] == topology and row["phase"] == phase
                         and int(row["router"]) == source and int(row["destination"]) == n - 1)
            packet = chosen[phase]
            if packet["status"] == "delivered":
                outcome = "$" + packet["path"].replace("->", r"\to") + "$"
            else:
                outcome = {"link_down": "обрыв канала", "no_route": "нет маршрута", "ttl": "TTL"}[packet["status"]]
            cost = f"{float(route['cost']):g}".replace(".", ",") if route["cost"] else "--"
            report.append(f"{PHASES[phase]} & {route['next_hop'] or '--'} & {cost} & {outcome}" + r" \\")
        report.extend([r"\bottomrule\end{tabular}\end{table}", r"\clearpage"])

    figure, axes = plt.subplots(len(metadata["topologies"]), 1, figsize=(8, 7), sharex=True, squeeze=False)
    for axis, topology in zip(axes.flat, metadata["topologies"]):
        rows = [row for row in observations if row["topology"] == topology]
        for metric, label in (("physical_fraction", "Физически доступные пары"),
                              ("routed_fraction", "Действующие кратчайшие маршруты")):
            axis.step([float(row["time"]) for row in rows], [float(row[metric]) for row in rows],
                      where="post", label=label)
        axis.axvline(metadata["failure_time"], color="0.4", linestyle="--", linewidth=1)
        axis.axvline(metadata["repair_time"], color="0.4", linestyle=":", linewidth=1)
        axis.set_ylabel(NAMES[topology] + "\nДоля пар")
        axis.set_ylim(-0.03, 1.05)
        axis.grid(alpha=0.25)
    axes[0, 0].legend(fontsize=8, loc="lower left")
    axes[-1, 0].set_xlabel("Модельное время, с")
    _save_figure(figure, folder / "availability.png")
    report.extend([r"\subsection{Доступность и перестройка}",
                   _picture("results/topologies/availability.png",
                            "Физическая доступность и действующие кратчайшие маршруты. "
                            "Штриховая линия --- разрыв, точечная --- восстановление.", "0.85"),
                   r"\begin{table}[H]\centering\small",
                   r"\caption{Время сходимости после одиночного изменения, с}",
                   r"\begin{tabular}{l rr}\toprule",
                   r"Топология & После разрыва & После восстановления \\\midrule"])
    for topology in metadata["topologies"]:
        values = [next(row["convergence"] for row in changes if row["topology"] == topology
                       and row["up"] == up) for up in ("False", "True")]
        report.append(NAMES[topology] + " & " + " & ".join(
            f"{float(value):.2f}".replace(".", ",") if value else "--" for value in values) + r" \\")
    report.extend([r"\bottomrule\end{tabular}\end{table}", r"\clearpage"])
    (folder / "report.tex").write_text("\n".join(report), encoding="utf-8")


def export_scaling(folder):
    folder = Path(folder)
    runs = read_csv(folder / "runs.csv")
    sizes = sorted({int(row["node_count"]) for row in runs})
    metrics = {"failure_convergence": "Время сходимости после разрыва, с",
               "detection_delay": "Время обнаружения разрыва, с",
               "after_detection": "Время перестройки после обнаружения, с",
               "repair_convergence": "Время сходимости после восстановления, с"}
    summary = []
    for topology in NAMES:
        for size in sizes:
            group = [row for row in runs if row["topology"] == topology and int(row["node_count"]) == size]
            if not group:
                continue
            for metric in metrics:
                values = [float(row[metric]) for row in group if row[metric] != ""]
                if metric == "after_detection" and values and max(values) - min(values) > 1e-10:
                    raise ValueError("Время перестройки различается между повторами: его нельзя представлять константой")
                average = mean(values) if values else None
                summary.append(dict(topology=topology, node_count=size, metric=metric,
                                    mean=average, minimum=min(values) if values else None,
                                    maximum=max(values) if values else None, count=len(values)))
    write_csv(folder / "summary.csv", summary)
    for metric, ylabel in metrics.items():
        figure, axis = plt.subplots(figsize=(7, 4.5))
        for topology in NAMES:
            points = [row for row in summary if row["topology"] == topology and row["metric"] == metric]
            if not any(row["mean"] is not None for row in points):
                continue
            x = [row["node_count"] for row in points]
            y = [row["mean"] if row["mean"] is not None else math.nan for row in points]
            marker, style, size = {"line": ("o", "-", 8), "ring": ("x", "--", 6),
                                   "star": ("s", ":", 5)}[topology]
            axis.plot(x, y, marker=marker, linestyle=style, markersize=size,
                      markerfacecolor="none", label=NAMES[topology])
        axis.set(xlabel="Число маршрутизаторов n", ylabel=ylabel)
        axis.set_xticks(sizes)
        axis.grid(alpha=0.25)
        axis.legend()
        _save_figure(figure, folder / f"{metric}.png")

    def number(value):
        return "$" + format(value, ".3g").replace(".", "{,}") + "$"

    report = [r"\clearpage\subsection{Влияние размера сети}",
              "Для каждой конфигурации время сходимости после разрыва представляется как",
              r"\[T_{\text{сх}}^{(i)}=T_{\text{обн}}^{(i)}+C,\]",
              "где случайная составляющая определяется фазой разрыва относительно HELLO, "
              "а время перестройки $C$ при фиксированных размере сети, топологии и канале "
              "одинаково во всех повторах. На рисунке показана эта постоянная составляющая.\n",
              _picture("results/scaling/after_detection.png",
                       "Время перестройки после обнаружения разрыва при изменении числа маршрутизаторов.", "0.7"),
              r"\begin{table}[H]\centering\small",
              r"\caption{Время перестройки $C$ после обнаружения разрыва, с}",
              r"\begin{tabular}{r r r}\toprule",
              r"$\sym{n}{n}$ & Линия & Кольцо \\\midrule"]
    for size in sizes:
        cells = [str(size)]
        for topology in ("line", "ring"):
            point = next(row for row in summary if row["topology"] == topology
                         and row["node_count"] == size and row["metric"] == "after_detection")
            cells.append(number(point["mean"]))
        report.append(" & ".join(cells) + r" \\")
    star = [row for row in summary if row["topology"] == "star" and row["metric"] == "after_detection"]
    report.extend([r"\bottomrule\end{tabular}\end{table}",
                   "Для звезды время перестройки одинаково при всех рассмотренных размерах: "
                   + number(star[0]["mean"]) + " с."])
    # Фаза одинакова в парном повторе: каждую общую случайную величину берём один раз.
    reference = [row for row in runs if row["topology"] == "line" and int(row["node_count"]) == sizes[0]]
    waits = {"Обнаружение отказа": [float(row["detection_delay"]) for row in reference],
             "Соседство после восстановления": [float(row["repair_convergence"])
                        - float(row["after_detection"]) for row in reference]}
    paired = {int(row["repeat"]): row for row in reference}
    for row in runs:
        base = paired[int(row["repeat"])]
        for value, expected in (
            (float(row["detection_delay"]), float(base["detection_delay"])),
            (float(row["repair_convergence"]) - float(row["after_detection"]),
             float(base["repair_convergence"]) - float(base["after_detection"]))
        ):
            if not math.isclose(value, expected, abs_tol=1e-10):
                raise ValueError("Общие составляющие ожидания различаются: нужна отдельная таблица по конфигурациям")
    waiting_summary = []
    for label, values in waits.items():
        average, margin = mean_ci(values)
        waiting_summary.append(dict(component=label, mean=average, ci95=margin, count=len(values)))
    write_csv(folder / "waiting_summary.csv", waiting_summary)
    report.extend([r"\clearpage",
                   r"\begin{table}[H]\centering\small",
                   r"\caption{Время ожидания: среднее и доверительный интервал, с}",
                   r"\begin{tabular}{l r}\toprule",
                   r"Составляющая & Время \\\midrule"])
    for row in waiting_summary:
        report.append(row["component"] + " & " + format_estimate(row["mean"], row["ci95"]) + r" \\")
    report.append(r"\bottomrule\end{tabular}\end{table}")
    report.extend(["Кривые линии и кольца совпадают. После центрального разрыва линии "
                   "обновления распространяются по двум половинам, а в кольце после "
                   "разрыва замыкающего ребра --- навстречу друг другу по оставшейся цепи. "
                   "В обоих случаях максимальная дальность распространения сопоставима. "
                   "У звезды число переходов для обновлений не растёт с числом листьев. "
                   "Совпадение времени линии и кольца не означает одинаковую доступность: "
                   "кольцо сохраняет связность.\n",
                   r"\begin{table}[H]\centering\small",
                   f"\\caption{{Пробные DATA для {max(sizes)} маршрутизаторов}}",
                   r"\begin{tabular}{l r r r}\toprule",
                   r"Топология & TTL & \shortstack{Переходов после\\разрыва} & \shortstack{Переходов после\\восстановления} \\\midrule"])
    for topology in NAMES:
        candidates = [row for row in runs if row["topology"] == topology and int(row["node_count"]) == max(sizes)]
        if not candidates:
            continue
        row = candidates[0]
        failure_hops = row["failure_probe_hops"] if row["failure_probe"] == "delivered" else "нет пути"
        repair_hops = row["repair_probe_hops"] if row["repair_probe"] == "delivered" else "нет пути"
        report.append(f"{NAMES[topology]} & {row['data_ttl']} & {failure_hops} & {repair_hops}" + r" \\")
    report.extend([r"\bottomrule\end{tabular}\end{table}"])
    (folder / "report.tex").write_text("\n".join(report), encoding="utf-8")


def export_failures(folder):
    folder = Path(folder)
    runs, isolated = read_csv(folder / "runs.csv"), read_csv(folder / "isolated.csv")
    metrics = {"delivery_fraction": "Доля доставленных сообщений", "control_rate": "Служебных передач / с",
               "physical_fraction": "Доля физически доступных пар", "routed_fraction": "Доля кратчайших действующих маршрутов",
               "convergence": "Время сходимости, с", "censored_fraction": "Доля незавершённых наблюдений",
               "mean_delay": "Средняя задержка доставленных DATA, с", "spf_rate": "Пересчётов SPF / с"}
    summary = []
    for topology in NAMES:
        rates = sorted({float(row["failure_rate"]) for row in runs if row["topology"] == topology})
        for rate in rates:
            group = [row for row in runs if row["topology"] == topology and float(row["failure_rate"]) == rate]
            for metric in metrics:
                values = [float(row[metric]) for row in group if row[metric] != ""]
                average, margin = mean_ci(values)
                summary.append(dict(topology=topology, failure_rate=rate, metric=metric,
                                    mean=average, ci95=margin, count=len(values)))
    write_csv(folder / "summary.csv", summary)
    for metric, ylabel in metrics.items():
        figure, axis = plt.subplots(figsize=(7, 4.5))
        for topology in NAMES:
            points = [row for row in summary if row["topology"] == topology and row["metric"] == metric]
            if not any(row["mean"] is not None for row in points):
                continue
            x = [row["failure_rate"] for row in points]
            y = [row["mean"] if row["mean"] is not None else math.nan for row in points]
            error = [row["ci95"] if row["ci95"] is not None else math.nan for row in points]
            artist = axis.errorbar(x, y, yerr=error, marker="o", capsize=3, label=NAMES[topology])
            axis.fill_between(x, [a - b for a, b in zip(y, error)],
                              [a + b for a, b in zip(y, error)],
                              color=artist.lines[0].get_color(), alpha=0.15)
        axis.set(xlabel="Интенсивность отказа одного канала λ, 1/с", ylabel=ylabel)
        axis.grid(alpha=0.25)
        if axis.lines:
            axis.legend()
        _save_figure(figure, folder / f"{metric}.png")

    isolated_summary = []
    figure, axis = plt.subplots(figsize=(7, 4.5))
    for offset, (metric, label) in zip((-0.08, 0.08),
                                    (("failure_convergence", "Разрыв"), ("repair_convergence", "Восстановление"))):
        averages, errors, x = [], [], []
        for index, topology in enumerate(NAMES):
            values = [float(row[metric]) for row in isolated if row["topology"] == topology and row[metric] != ""]
            average, margin = mean_ci(values)
            isolated_summary.append(dict(topology=topology, metric=metric, mean=average, ci95=margin,
                                         count=len(values)))
            if average is not None:
                x.append(index + offset)
                averages.append(average)
                errors.append(margin if margin is not None else math.nan)
        axis.errorbar(x, averages, yerr=errors, fmt="o", capsize=4, label=label)
    axis.set_xticks(range(len(NAMES)), list(NAMES.values()))
    axis.set_ylabel("Время сходимости, с")
    axis.grid(alpha=0.25)
    axis.legend()
    _save_figure(figure, folder / "isolated.png")
    write_csv(folder / "isolated_summary.csv", isolated_summary)

    report = [r"\subsection{Стохастические разрывы}",
              _pair("failures", "delivery_fraction", "control_rate",
                    "Доставка DATA и служебный обмен при изменении интенсивности отказов."),
              r"\begin{table}[H]\centering\footnotesize",
              r"\caption{Средние результаты по независимым прогонам}",
              r"\setlength{\tabcolsep}{4pt}\renewcommand{\arraystretch}{1.15}",
              r"\begin{tabular}{l r r r r r}\toprule",
              r"Топология & $\sym{lambda}{\lambda}$ & Доставка & Физ. доступность & Маршруты & Служебных/с \\\midrule"]
    for topology in NAMES:
        rates = sorted({row["failure_rate"] for row in summary if row["topology"] == topology})
        for rate in rates:
            cells = [NAMES[topology], f"{rate:g}".replace(".", ",")]
            for metric in ("delivery_fraction", "physical_fraction", "routed_fraction", "control_rate"):
                point = next(row for row in summary if row["topology"] == topology
                             and row["failure_rate"] == rate and row["metric"] == metric)
                cells.append(format_estimate(point["mean"], point["ci95"]))
            report.append(" & ".join(cells) + r" \\")
    report.extend([r"\bottomrule\end{tabular}\end{table}", r"\clearpage",
                   _pair("failures", "physical_fraction", "routed_fraction",
                         "Средняя по модельному времени физическая доступность и действующие кратчайшие маршруты."),
                   _pair("failures", "convergence", "censored_fraction",
                         "Слева --- среднее время наблюдавшихся завершённых перестроек; справа --- "
                         "доля окон, в которых перестройка не завершилась до следующего изменения "
                         "или конца наблюдения. При отсутствии изменений время не определяется."),
                   r"\clearpage\subsection{Отдельные одиночные разрывы}",
                   "В каждом независимом прогоне выбирается случайный канал и случайная фаза "
                   "отказа относительно HELLO. Между разрывом и восстановлением предусмотрен "
                   "отдельный интервал без других изменений.\n",
                   _picture("results/failures/isolated.png", "Сходимость после одиночного разрыва "
                            "и восстановления.", "0.8"),
                   r"\begin{table}[H]\centering\small",
                   r"\caption{Сходимость в серии одиночных изменений, с}",
                   r"\begin{tabular}{l rr}\toprule",
                   r"Топология & Разрыв & Восстановление \\\midrule"])
    for topology in NAMES:
        cells = [NAMES[topology]]
        for metric in ("failure_convergence", "repair_convergence"):
            row = next(row for row in isolated_summary if row["topology"] == topology and row["metric"] == metric)
            cells.append(format_estimate(row["mean"], row["ci95"]))
        report.append(" & ".join(cells) + r" \\")
    report.extend([r"\bottomrule\end{tabular}\end{table}"])
    (folder / "report.tex").write_text("\n".join(report), encoding="utf-8")
