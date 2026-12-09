"""Серия 2: длительность разрывов при одинаковой стационарной доступности."""
from analysis import run_series

DOWN_FRACTION = .05
MEAN_REPAIR_TIMES = (2., 10., 30.)
MEASUREMENT_SECONDS = 600.
REPEATS = 10
RANDOM_SEED = 42
WINDOW_SIZE = 16
TIMEOUT = 1.

if __name__ == "__main__":
    if not 0 < DOWN_FRACTION < 1:
        raise ValueError("Доля отключения должна лежать между 0 и 1")
    run_series("burstiness", "Средняя длительность разрыва, с",
               [dict(x=repair, rate=DOWN_FRACTION/(repair*(1-DOWN_FRACTION)), repair_time=repair)
                for repair in MEAN_REPAIR_TIMES], repeats=REPEATS, seed=RANDOM_SEED,
               duration=MEASUREMENT_SECONDS, window=WINDOW_SIZE, timeout=TIMEOUT)
