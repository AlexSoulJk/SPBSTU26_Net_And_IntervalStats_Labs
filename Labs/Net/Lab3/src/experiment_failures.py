"""Серия 1: интенсивность случайных разрывов. Запуск Run в IDE."""
from analysis import run_series

FAILURE_RATES = (0., .001, .005, .02)
MEAN_REPAIR_TIME = 10.
MEASUREMENT_SECONDS = 600.
REPEATS = 10
RANDOM_SEED = 42
WINDOW_SIZE = 16
TIMEOUT = 1.

if __name__ == "__main__":
    run_series("failures", "Интенсивность отказа канала λ, 1/с",
               [dict(x=rate, rate=rate, repair_time=MEAN_REPAIR_TIME) for rate in FAILURE_RATES],
               repeats=REPEATS, seed=RANDOM_SEED, duration=MEASUREMENT_SECONDS,
               window=WINDOW_SIZE, timeout=TIMEOUT)
