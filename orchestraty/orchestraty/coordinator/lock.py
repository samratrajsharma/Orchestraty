"""The single-writer lock and the heartbeat.

Only the process holding ``coordinator.lock`` runs as the coordinator; the operating system
releases the lock when that process ends, however it ends. The heartbeat file
``coordinator.alive`` is touched every few seconds by a thread of its own, so a long piece of
work never makes a running coordinator look dead; hooks start a new one only when it is stale.
A coordinator whose main loop hangs would look alive too, so the file says when the pass it is
in began once that has taken over a minute (``slow_since``); else it is empty.
"""
import os
import threading
import time

HEARTBEAT_SECONDS = 2.0
SLOW_SECONDS = 60.0             # a pass of the main loop that takes longer may be stuck

if os.name == "nt":
    import msvcrt

    def _try_lock(fd):
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock(fd):
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
else:
    import fcntl

    def _try_lock(fd):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def _unlock(fd):
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass


class Lock:
    """An exclusive, non-blocking lock on one file."""

    def __init__(self, path):
        self.path = path
        self._fd = None

    def acquire(self):
        """True when this process now holds the lock; False when another one does."""
        if self._fd is not None:
            return True
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        if not _try_lock(fd):
            os.close(fd)
            return False
        self._fd = fd
        return True

    def release(self):
        if self._fd is None:
            return
        _unlock(self._fd)
        os.close(self._fd)
        self._fd = None

    @property
    def held(self):
        return self._fd is not None


def touch(path):
    """Create `path` if missing and set its modification time to now."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
    os.close(fd)
    os.utime(path, None)


class Heartbeat:
    """Touches a file every `interval` seconds from a daemon thread until stopped. The main loop
    calls ``begin`` at each pass; once one has taken over a minute, the file says when it began,
    and `on_slow` is called, once for that pass."""

    def __init__(self, path, interval=HEARTBEAT_SECONDS, on_slow=None):
        self.path = path
        self.interval = interval
        self.on_slow = on_slow
        self._began = time.time()
        self._late = self._said = 0
        self._stop = threading.Event()
        self._thread = None

    def begin(self):
        self._began = time.time()

    def start(self):
        self.begin()
        with open(self.path, "wb"):                          # empty: one left behind may name a pass
            pass
        touch(self.path)
        self._thread = threading.Thread(target=self._run, name="heartbeat", daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.wait(self.interval):
            try:
                self._beat()
            except Exception:                                # whatever happens, the next beat comes
                pass

    def _beat(self):
        began = self._began
        late = began if time.time() - began > SLOW_SECONDS else 0
        slow = late if late == self._late else 0             # at two beats: a computer that slept is late at one
        self._late = late
        if slow != self._said:
            with open(self.path, "wb") as fh:
                fh.write(b"%d" % slow if slow else b"")
            self._said = slow
            if slow and self.on_slow is not None:
                self.on_slow()
        touch(self.path)

    def stop(self, remove=True):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        if remove:
            try:
                os.remove(self.path)
            except OSError:
                pass


def slow_since(path):
    """When the pass a running coordinator is in began (seconds), if that is over a minute ago;
    else None."""
    try:
        with open(path, "rb") as fh:
            text = fh.read(20)
    except OSError:
        return None
    return int(text) if text.isdigit() else None


def is_fresh(path, stale_seconds, now=None):
    """True when `path` was touched less than `stale_seconds` ago."""
    try:
        return (time.time() if now is None else now) - os.stat(path).st_mtime < stale_seconds
    except OSError:
        return False
