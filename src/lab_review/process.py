import asyncio
import multiprocessing
from collections.abc import Callable
from multiprocessing.connection import Connection
from typing import TypeVar

from .executor import TransientFailure


Value = TypeVar("Value")


def _call(sender: Connection, operation: Callable, arguments: tuple) -> None:
    with sender:
        try:
            result = operation(*arguments)
        except TransientFailure as error:
            sender.send(("transient", error.code))
        except Exception:
            sender.send(("failed", None))
        else:
            sender.send(("ok", result))


async def run_process(
    operation: Callable[..., Value], *arguments: object, cancelled: Callable[[], bool] | None = None,
) -> Value:
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=_call, args=(sender, operation, arguments))
    with receiver, sender:
        try:
            process.start()
            sender.close()
            while not receiver.poll():
                if cancelled is not None and cancelled():
                    raise asyncio.CancelledError
                if not process.is_alive() and not receiver.poll():
                    raise TransientFailure("worker_exit")
                await asyncio.sleep(.01)
            try:
                status, value = receiver.recv()
            except EOFError as error:
                raise TransientFailure("worker_exit") from error
            if status == "transient":
                raise TransientFailure(value)
            if status != "ok":
                raise ValueError("Ошибка в анализаторе")
            return value
        finally:
            if process.pid is not None:
                process.join(.02)
                if process.is_alive():
                    process.terminate()
                    process.join(.1)
                if process.is_alive():
                    process.kill()
                    process.join()
            process.close()
