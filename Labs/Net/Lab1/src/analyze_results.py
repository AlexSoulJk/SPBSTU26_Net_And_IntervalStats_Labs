"""Обновить графики и таблицы из готовых CSV. Запускать из IDE."""

from pathlib import Path
from simulation import export_results

RESULTS_DIR = Path(__file__).resolve().parents[1] / "Report" / "results"
EXPERIMENTS = (("loss", "loss_probability"), ("window", "window_size"))


if __name__ == "__main__":
    for folder, varying in EXPERIMENTS:
        export_results(RESULTS_DIR / folder, varying)
        print(f"Обновлены результаты: {folder}")
