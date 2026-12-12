"""Cooperative checkpoints shared by asyncio tasks and their to_thread workers."""
from contextvars import ContextVar
from collections.abc import Callable


class ExtractionCancelled(Exception):
    pass


reporter: ContextVar[Callable | None] = ContextVar("studio_job_reporter", default=None)


def checkpoint(progress: int | None = None, message: str = "", *, committing: bool = False):
    report = reporter.get()
    if report is not None:
        report(progress, message, committing)
