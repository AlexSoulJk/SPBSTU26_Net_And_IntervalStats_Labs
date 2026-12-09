"""Обновление графиков и таблиц без повторных симуляций."""
from analysis import RESULTS, export_assets, export_calibration, export_results

if __name__ == "__main__":
    for name in ("failures", "burstiness", "timeout_control", "timeout"):
        export_results(RESULTS / name)
    export_assets()
    export_calibration()
