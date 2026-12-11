"""The cycle collector, paused while an index is built.

Parsing files and binding their calls make no reference cycles (test_parsing and test_graph
check it), so nothing they free waits for the cycle collector. Yet while an index is built its
parsed files and graph pile up, all of them alive, and every full pass of the collector walks
them all again: on the benchmark's first index of 20,000 files that was some 7 of 54 seconds.
So the collector waits while an index is built, and objects are still freed as soon as nothing
refers to them. Pauses nest and may come from several threads at once: the collector runs again
when the last one ends, if it was on when the first one began.
"""
import contextlib
import gc
import threading

_lock = threading.Lock()
_pauses = 0                # pauses that have begun and not ended
_resume = False            # whether the collector was on when the first of them began


@contextlib.contextmanager
def paused():
    """Hold the cycle collector for the length of the `with` block."""
    global _pauses, _resume
    with _lock:
        if _pauses == 0:
            _resume = gc.isenabled()
            gc.disable()
        _pauses += 1
    try:
        yield
    finally:
        with _lock:
            _pauses -= 1
            if _pauses == 0 and _resume:
                gc.enable()
