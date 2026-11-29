"""Обновление графиков и LaTeX из готовых CSV без повторных прогонов."""

from pathlib import Path
from analysis import export_failures, export_scaling, export_topologies

RESULTS_DIR = Path(__file__).resolve().parents[1] / "Report" / "results"


if __name__ == "__main__":
    export_topologies(RESULTS_DIR / "topologies")
    export_failures(RESULTS_DIR / "failures")
    export_scaling(RESULTS_DIR / "scaling")
