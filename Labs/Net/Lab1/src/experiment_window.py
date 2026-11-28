"""Влияние размера окна. Запускать этот файл кнопкой Run в IDE."""

from pathlib import Path
from simulation import run_experiment

PROTOCOLS = ("GBN", "SR")
PACKET_COUNT = 100
TIMEOUT = 0.2
WINDOW_SIZES = (1, 2, 3, 4, 5, 8, 10, 16)
LOSS_PROBABILITY = 0.3
REPEATS = 5
RANDOM_SEED = 42
MAX_RUN_SECONDS = 300.0
OUTPUT_DIR = Path(__file__).resolve().parents[1] / "Report" / "results" / "window"


def main():
    run_experiment(protocols=PROTOCOLS, values=WINDOW_SIZES,
                   varying="window_size", repeats=REPEATS, output_dir=OUTPUT_DIR,
                   seed=RANDOM_SEED, packet_count=PACKET_COUNT, timeout=TIMEOUT,
                   loss_probability=LOSS_PROBABILITY, max_run_seconds=MAX_RUN_SECONDS)


if __name__ == "__main__":
    main()
