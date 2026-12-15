import json
import platform
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from multiprocessing import get_context
from statistics import median
from time import perf_counter, sleep

from .models import AIDeclaration, Submission
from .similarity import features


COUNT = 20
WORKERS = 3
REPEATS = 3


def delayed_source(index: int) -> int:
    sleep(.03)
    return index


def cpu_analysis(index: int) -> int:
    submission = Submission(
        str(index), "load", str(index), "2026-01-01T00:00:00+00:00", "",
        "\n".join(f"total_{number} = {number} + {index}" for number in range(1500)),
        AIDeclaration(False, ""),
    )
    return len(features(submission).tokens)


def run(mode, operation) -> dict:
    times = []
    error_counts = []
    expected = None
    for _ in range(REPEATS):
        start = perf_counter()
        if mode == "sequential":
            results = []
            for index in range(COUNT):
                try:
                    results.append(operation(index))
                except Exception:
                    results.append(None)
        else:
            pool_type = ThreadPoolExecutor if mode == "threads" else ProcessPoolExecutor
            kwargs = {"mp_context": get_context("spawn")} if mode == "processes" else {}
            with pool_type(max_workers=WORKERS, **kwargs) as pool:
                results = []
                for future in [pool.submit(operation, index) for index in range(COUNT)]:
                    try:
                        results.append(future.result())
                    except Exception:
                        results.append(None)
        times.append(perf_counter() - start)
        error_counts.append(results.count(None))
        if expected is not None and expected != results:
            raise RuntimeError("Замер не воспроизводится")
        expected = results
    seconds = median(times)
    return {
        "mode": mode, "seconds": round(seconds, 6),
        "throughput_per_second": round((COUNT - median(error_counts)) / seconds, 2),
        "errors": sum(error_counts),
    }


def main() -> None:
    print(json.dumps({
        "python": platform.python_version(), "platform": platform.platform(),
        "jobs_per_run": COUNT, "workers": WORKERS, "repeats": REPEATS,
        "delayed_source": [run(mode, delayed_source) for mode in ("sequential", "threads")],
        "cpu_analysis": [run(mode, cpu_analysis) for mode in ("sequential", "processes")],
    }, indent=2))


if __name__ == "__main__":
    main()
