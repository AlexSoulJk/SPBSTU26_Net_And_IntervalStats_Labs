"""Серия 3: тайм-аут GBN/SR; контроль без отказов и случайные разрывы."""
from analysis import run_series

TIMEOUTS = (.25, .5, 1., 2., 4., 8.)
FAILURE_RATE = .005
MEAN_REPAIR_TIME = 10.
MEASUREMENT_SECONDS = 600.
REPEATS = 10
RANDOM_SEED = 42
WINDOW_SIZE = 16

if __name__ == "__main__":
    for rate, name in ((0., "timeout_control"), (FAILURE_RATE, "timeout")):
        run_series(name, "Тайм-аут отправителя, с",
                   [dict(x=timeout, rate=rate, repair_time=MEAN_REPAIR_TIME, timeout=timeout)
                    for timeout in TIMEOUTS], repeats=REPEATS, seed=RANDOM_SEED,
                   duration=MEASUREMENT_SECONDS, window=WINDOW_SIZE)
