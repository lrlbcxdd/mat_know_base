"""Optional execution-local overrides; ordinary application runs are unchanged."""
from contextlib import contextmanager
from contextvars import ContextVar

_execution = ContextVar("mkb_frozen_execution", default=None)


def current_execution():
    return _execution.get()


@contextmanager
def frozen_execution(**values):
    token = _execution.set(values)
    try:
        yield
    finally:
        _execution.reset(token)
