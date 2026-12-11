"""The cycle collector waits while an index is built, and runs again after it."""
import gc
import threading

import pytest

from orch_engine import collector, pipeline
from orch_engine.config import Config


@pytest.fixture(autouse=True)
def collector_on():
    gc.enable()
    yield
    gc.enable()


def _spy(monkeypatch, name):
    """Whether the collector was on each time pipeline's `name` ran."""
    seen, real = [], getattr(pipeline, name)

    def run(*a, **k):
        seen.append(gc.isenabled())
        return real(*a, **k)
    monkeypatch.setattr(pipeline, name, run)
    return seen


def test_a_first_index_parses_and_binds_with_the_collector_paused(git_repo, tmp_path, monkeypatch):
    parses, graphs = _spy(monkeypatch, "parse_file"), _spy(monkeypatch, "build_graph")
    idx = pipeline.build_index_at(git_repo["path"], "HEAD", Config(data_dir=str(tmp_path), use_cache=False),
                                  use_cache=False)
    assert idx.parsed_files and parses and not any(parses) and graphs == [False]
    assert gc.isenabled()


def test_a_folder_is_indexed_with_the_collector_paused(sample_repo_path, tmp_path, monkeypatch):
    parses, graphs = _spy(monkeypatch, "parse_file"), _spy(monkeypatch, "build_graph")
    pipeline.build_index(sample_repo_path, Config(data_dir=str(tmp_path), use_cache=False), use_cache=False,
                         register=False)
    assert parses and not any(parses) and graphs == [False]
    assert gc.isenabled()


def test_a_pause_leaves_the_collector_off_when_it_was_off():
    gc.disable()
    with collector.paused():
        assert not gc.isenabled()
    assert not gc.isenabled()


def test_pauses_nest_and_cross_threads():
    started, release = threading.Event(), threading.Event()

    def build():
        with collector.paused():
            started.set()
            release.wait(10)
    thread = threading.Thread(target=build)
    with collector.paused():
        with collector.paused():
            thread.start()
            assert started.wait(10)
        assert not gc.isenabled()
    assert not gc.isenabled()                      # the other thread's build still holds it
    release.set()
    thread.join(10)
    assert gc.isenabled()


def test_the_collector_runs_again_after_a_build_that_fails():
    with pytest.raises(ValueError):
        with collector.paused():
            raise ValueError("a file the engine cannot read")
    assert gc.isenabled()
