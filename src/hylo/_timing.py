"""Where the time goes when a session starts and takes its first turn.

With ``HYLO_TIMING=1`` in the environment, each phase prints one line to
stderr (a daemon's log)::

    timing  +0.412s  (0.398s)  config loaded

the time since the process started, the time since the previous mark,
and what was reached. Without the variable ``mark`` does nothing.
"""

from __future__ import annotations

import os
import sys
import time

_ON = os.environ.get("HYLO_TIMING", "") not in ("", "0")
# Counted from when this module is first imported, or from the moment a
# parent names in ``HYLO_TIMING_T0`` (seconds since the epoch), which lets a
# start be timed from before the interpreter came up.
try:
    _T0 = time.monotonic() - max(0.0, time.time() - float(os.environ["HYLO_TIMING_T0"]))
except (KeyError, ValueError):
    _T0 = time.monotonic()
_last = _T0


def enabled() -> bool:
    return _ON


def mark(label: str) -> None:
    global _last
    if not _ON:
        return
    now = time.monotonic()
    print(f"timing  +{now - _T0:.3f}s  ({now - _last:.3f}s)  {label}", file=sys.stderr, flush=True)
    _last = now
