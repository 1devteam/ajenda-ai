"""Explicit single-thread Shadow 012 diagnostics for isolated synthetic inputs."""
from __future__ import annotations

import gzip
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .observer import TransformationObserver, validate_evidence


@contextmanager
def observe(destination: Path, *, synthetic_only: bool = False) -> Iterator[TransformationObserver]:
    """Capture a synchronous diagnostic session; never enable implicitly.

    The caller must isolate synthetic data and avoid concurrent async work.
    Raw snapshots are sensitive and must not be uploaded automatically.
    """
    if not synthetic_only:
        raise ValueError("Shadow 012 requires explicitly isolated synthetic data")
    if sys.version_info[:2] != (3, 12):
        raise RuntimeError("Shadow 012 is qualified only on Python 3.12")
    if sys.gettrace() is not None or sys.getprofile() is not None:
        raise RuntimeError("Existing tracing or profiling session")
    root = Path(__file__).resolve().parents[3]
    destination = Path(destination).resolve()
    destination.mkdir(mode=0o700, parents=False, exist_ok=False)
    path = destination / "calls.jsonl.gz"
    with gzip.open(path, "xt", encoding="utf-8") as calls, gzip.open(
        str(path) + ".operations.gz", "xt", encoding="utf-8"
    ) as operations:
        observer = TransformationObserver(root, calls, operations)

        def trace(frame, event, arg):
            if frame.f_code.co_filename == __file__:
                return None
            return observer.trace(frame, event, arg)

        sys.settrace(trace)
        try:
            yield observer
        finally:
            sys.settrace(None)
    if (observer.errors or observer.trace_errors or observer.dropped or observer.active
        or observer.lineage.omitted or observer.omitted_events or observer.uncorrelated
        or observer.calls != observer.completed):
        raise RuntimeError("Incomplete Shadow observation")
    validate_evidence(path, {"calls": observer.calls, "kind_counts": dict(observer.kind_counts),
                             "operation_events": observer.events})
