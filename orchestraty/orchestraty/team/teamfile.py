"""``shadows/<key>.team.json``: what team sync keeps about one repository beside its shadow, such as
the last answer of the anonymous-read probe. Only team sync makes the file, so a solo user never
has one; ``orch uninstall`` removes it with the shadows.

The coordinator's loop and its team threads (the fetch, the record push) all keep parts of it, so
each change is made under one lock in the process, and never from a read that failed: one writer
never undoes another's part. Windows refuses for a moment to replace, or to open, a file another
handle has open (a reader on another thread, ``orch status``, a virus scanner); both wait that
out, for up to ``BUSY_SECONDS``."""
import json
import os
import threading
import time

BUSY_SECONDS = 2.0
_WRITING = threading.Lock()


def read(shadow, strict=False):
    """The file's contents, {} when it is missing or cannot be read. With `strict`, a file that is
    there but cannot be opened raises OSError instead, for a caller that would start over on {}."""
    try:
        data = _waiting(_load, shadow.team_path)
    except FileNotFoundError:
        return {}
    except OSError:
        if strict:
            raise
        return {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def update(shadow, **parts):
    """Replace some of the file's top-level parts, keeping the rest; written whole, then renamed
    into place, so a reader never sees half of it. Raises OSError, with the file as it was, when
    the file is there but cannot be read or replaced."""
    with _WRITING:
        data = read(shadow, strict=True)
        data.update(parts)
        os.makedirs(os.path.dirname(shadow.team_path), exist_ok=True)
        tmp = f"{shadow.team_path}.{os.getpid()}.tmp"         # another process's write has its own
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, sort_keys=True)
                fh.write("\n")
            _waiting(os.replace, tmp, shadow.team_path)
        except BaseException:
            _remove(tmp)
            raise
        return data


def _load(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _waiting(action, *args):
    """action(*args), again while the file is in use (PermissionError), for up to BUSY_SECONDS."""
    deadline = time.monotonic() + BUSY_SECONDS
    pause = 0.005
    while True:
        try:
            return action(*args)
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(pause)
            pause = min(pause * 2, 0.1)


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass
