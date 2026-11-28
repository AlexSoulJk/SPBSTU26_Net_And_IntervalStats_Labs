"""Влияние вероятности потери. Запускать этот файл кнопкой Run в IDE."""

from pathlib import Path
from simulation import run_experiment

PROTOCOLS = ("GBN", "SR")
PACKET_COUNT = 100
TIMEOUT = 0.2
WINDOW_SIZE = 3
LOSS_PROBABILITIES = (0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9)
REPEATS = 5
RANDOM_SEED = 42
MAX_RUN_SECONDS = 300.0
OUTPUT_DIR = Path(__file__).resolve().parents[1] / "Report" / "results" / "loss"


def main():
    run_experiment(protocols=PROTOCOLS, values=LOSS_PROBABILITIES,
                   varying="loss_probability", repeats=REPEATS, output_dir=OUTPUT_DIR,
                   seed=RANDOM_SEED, packet_count=PACKET_COUNT, timeout=TIMEOUT,
                   window_size=WINDOW_SIZE, max_run_seconds=MAX_RUN_SECONDS)


if __name__ == "__main__":
    main()
