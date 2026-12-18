"""Where Orchestraty keeps its state.

One folder per user and environment, never inside a repository or a synced folder:

* Windows: ``%USERPROFILE%\\.orchestraty``. Not under AppData: the Claude desktop app is a
  packaged app, and a packaged app's writes there go to its own private copy, which a
  terminal never sees, so the folder would split in two.
* Elsewhere: ``$XDG_STATE_HOME/orchestraty``, by default ``~/.local/state/orchestraty``.

``ORCH_HOME`` overrides both. Windows and each WSL distribution have their own folder.
"""
import os
import stat

ENV_VAR = "ORCH_HOME"
WINDOWS_FOLDER = ".orchestraty"
POSIX_FOLDER = "orchestraty"


def state_root(environ=None, windows=None):
    """The state folder for this user and environment (absolute, not created)."""
    environ = os.environ if environ is None else environ
    windows = os.name == "nt" if windows is None else windows
    override = environ.get(ENV_VAR, "")
    if override:
        return os.path.abspath(os.path.expanduser(override))
    if windows:
        home = environ.get("USERPROFILE") or os.path.expanduser("~")
        return os.path.join(home, WINDOWS_FOLDER)
    base = environ.get("XDG_STATE_HOME", "")
    if not os.path.isabs(base):          # the XDG rule: a relative value is ignored
        base = os.path.join(environ.get("HOME") or os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, POSIX_FOLDER)


def relative_override(environ=None):
    """ORCH_HOME when it is set to a relative path (after ~ is expanded), else "". orch refuses one:
    it would put a state folder in each folder orch runs from, a repository among them."""
    environ = os.environ if environ is None else environ
    override = environ.get(ENV_VAR, "")
    return override if override and not os.path.isabs(os.path.expanduser(override)) else ""


class State:
    """The parts of one state folder."""

    def __init__(self, root=None):
        self.root = os.path.abspath(root) if root else state_root()

    def make(self):
        """Create the folder, open to this user only: it holds the record of their agents' work and
        copies of their files. One made by an earlier version, or with other rights, is closed to
        others too. On Windows the profile folder's own access list does that."""
        os.makedirs(self.root, mode=0o700, exist_ok=True)
        if self.open_to_others():
            try:
                os.chmod(self.root, 0o700)
            except OSError:                                # orch doctor says so
                pass

    def open_to_others(self):
        """Whether other users of this computer may open the folder, as its rights say (never
        on Windows, where they say nothing)."""
        try:
            return os.name != "nt" and bool(stat.S_IMODE(os.stat(self.root).st_mode) & 0o077)
        except OSError:
            return False

    def _in(self, *parts):
        return os.path.join(self.root, *parts)

    @property
    def hooks(self):
        return self._in("hooks")

    @property
    def hook_script(self):
        return self._in("hooks", "hook.py")

    @property
    def launch(self):
        """How the hook script starts the coordinator: the interpreter, then the import path."""
        return self._in("hooks", "launch.txt")

    @property
    def spool(self):
        return self._in("spool")

    @property
    def record(self):
        return self._in("record.sqlite")

    @property
    def config(self):
        return self._in("config.json")

    @property
    def lock(self):
        return self._in("coordinator.lock")

    @property
    def alive(self):
        """Touched by the coordinator every few seconds; a stale one means it is not running."""
        return self._in("coordinator.alive")

    @property
    def spawned(self):
        """Touched by a hook just before it starts the coordinator, so hooks do not start a
        crowd of them."""
        return self._in("coordinator.spawned")

    @property
    def info(self):
        return self._in("coordinator.json")

    @property
    def stop(self):
        return self._in("coordinator.stop")

    @property
    def rescan(self):
        """Made by orch ui's Refresh: the coordinator looks at every worktree again at once."""
        return self._in("coordinator.rescan")

    @property
    def rescanned(self):
        """Written by the coordinator once the pass a Refresh asked for is done: that Refresh's
        id and how many sessions the pass found, so orch ui can say what it found."""
        return self._in("coordinator.rescanned")

    @property
    def unwatched(self):
        """Kept by the coordinator: the repositories, not watched, that agent sessions work in
        now, and how many (no session id, no event), so orch status and orch ui can say so."""
        return self._in("unwatched.json")

    @property
    def mod(self):
        """Orchestraty's Claude Code mod, copied here by orch init."""
        return self._in("mod")

    @property
    def status(self):
        """The status the coordinator keeps current for the mod, as orch status --json gives it."""
        return self._in("status.json")

    @property
    def numbers(self):
        """The short numbers orch findings gave in the last 24 hours, for orch label."""
        return self._in("finding-numbers.json")

    @property
    def backups(self):
        return self._in("backups")

    @property
    def logs(self):
        return self._in("logs")
