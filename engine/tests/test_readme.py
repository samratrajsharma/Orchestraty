"""engine/README.md says what the code does: the extras it names exist, and its settings give
the cache folder the command-line tools use."""
from __future__ import annotations

import re


def test_the_readme_names_only_extras_there_are(project_root):
    readme = (project_root / "README.md").read_text(encoding="utf-8")
    pyproject = (project_root.parent / "pyproject.toml").read_text(encoding="utf-8")
    section = pyproject.split("[project.optional-dependencies]", 1)[1].split("\n[", 1)[0]
    extras = set(re.findall(r"^([A-Za-z0-9_-]+)\s*=", section, re.M))
    named = set(re.findall(r"`([A-Za-z0-9_-]+)` extra", readme))
    assert named and named <= extras, named - extras


def test_the_readme_gives_the_cache_the_command_line_tools_use(project_root, sample_repo_path, tmp_path,
                                                                monkeypatch, capsys):
    from orch_engine import context
    monkeypatch.delenv("ORCH_DATA_DIR", raising=False)
    monkeypatch.delenv("ORCH_USE_CACHE", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert context.main(["--repo", sample_repo_path]) == 0
    assert (tmp_path / ".orchestraty" / "cache").is_dir()           # where the tools keep it by default
    readme = (project_root / "README.md").read_text(encoding="utf-8")
    row = next(line for line in readme.splitlines() if line.startswith("| `ORCH_DATA_DIR`"))
    assert "`~/.orchestraty/cache`" in row and "--data-dir" in row, row
