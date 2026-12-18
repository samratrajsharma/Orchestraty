"""Reading a project's own files: only regular ones, and never waiting for one.

A project can hold more than files. Opening a named pipe waits until something else opens its other
end, a device can wait for ever too, and one background process reads every project: one pipe in one
folder would stop it for all of them. What that process reads of a project's working copy is therefore
read through ``read``: looked at first, opened without waiting, and looked at again once open, since
the path can change in between.

``SECRETS`` names the files that usually hold secrets: none of them is copied into the state folder
(``livemap.snapshots``) or named in a record shared with teammates (``team.policy``).
"""
import errno
import os
import re
import stat

# Names of files, or of a folder above them, whatever their case; * stands for any characters.
SECRETS = (".env", ".env.*", "*.env", ".envrc", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore",
           "*.ppk", "*.kdbx", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", ".ssh", ".aws", ".gnupg",
           ".netrc", "_netrc", ".git-credentials", ".pypirc", ".npmrc", ".htpasswd", "credentials.json",
           "*.tfstate", "*.tfstate.*", "*.tfvars")
_SECRET = re.compile("(?:^|/)(?:" + "|".join(re.escape(name).replace(r"\*", "[^/]*") for name in SECRETS) + ")(?:/|$)",
                     re.I)

_FLAGS = os.O_RDONLY
for _name in ("O_BINARY", "O_NONBLOCK", "O_NOCTTY", "O_CLOEXEC"):     # each where this system has it
    _FLAGS |= getattr(os, _name, 0)


def _regular(st, path):
    if not stat.S_ISREG(st.st_mode):
        raise OSError(errno.EINVAL, "not a regular file", path)


def usually_secret(rel):
    """Whether a project's file (its posix path in it) is one that usually holds secrets."""
    return _SECRET.search(rel) is not None


def read(path, limit):
    """The bytes of the regular file at `path` (or at the end of a link there), at most `limit` + 1
    of them: more than `limit` says the file is larger. Raises OSError when it cannot be read or is
    anything but a regular file."""
    _regular(os.stat(path), path)                # first: opening some devices already does something
    fd = os.open(path, _FLAGS)
    with os.fdopen(fd, "rb") as fh:
        _regular(os.fstat(fd), path)
        return fh.read(limit + 1)


def read_text(path, limit):
    """The UTF-8 text of the regular file at `path`, its line ends as "\\n"; None when it cannot be
    read, is not UTF-8, is larger than `limit` bytes or is anything but a regular file."""
    try:
        data = read(path, limit)
        if len(data) > limit:
            return None
        text = data.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return text.replace("\r\n", "\n").replace("\r", "\n")
