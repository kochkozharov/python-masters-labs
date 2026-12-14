from collections.abc import Callable
from functools import wraps
from time import perf_counter
from typing import ParamSpec, TypeVar


Params = ParamSpec("Params")
Result = TypeVar("Result")


def timed(record: Callable[[float], None]) -> Callable[[Callable[Params, Result]], Callable[Params, Result]]:
    def decorate(function: Callable[Params, Result]) -> Callable[Params, Result]:
        @wraps(function)
        def wrapper(*args: Params.args, **kwargs: Params.kwargs) -> Result:
            start = perf_counter()
            try:
                return function(*args, **kwargs)
            finally:
                record(perf_counter() - start)

        return wrapper

    return decorate
