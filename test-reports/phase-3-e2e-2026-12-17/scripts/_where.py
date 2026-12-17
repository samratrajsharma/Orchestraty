"""Where these end-to-end scripts find the repository and keep their sandboxes.

ORCH_E2E_DIR: a scratch folder (default: <temp folder>/orch-e2e). Sandboxes go in its tmp/
folder; h.py expects the 0.3.0 wheel installed in its venv030/ folder, and
upgrade_015_to_030.py the 0.1.5 and 0.3.0 wheels in its dl_015/ and dl_pypi/ folders.
ORCH_REPO: the checkout of Orchestraty (default: the repository this file is in).
Importing this module puts the repository's scripts/ folder (smoke.py, two_machines.py) on sys.path."""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.environ.get("ORCH_REPO") or os.path.abspath(os.path.join(HERE, *[os.pardir] * 3))
SP = os.environ.get("ORCH_E2E_DIR") or os.path.join(tempfile.gettempdir(), "orch-e2e")
os.makedirs(os.path.join(SP, "tmp"), exist_ok=True)
if os.path.join(REPO, "scripts") not in sys.path:
    sys.path.insert(0, os.path.join(REPO, "scripts"))
