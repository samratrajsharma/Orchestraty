"""Record schema 7: the tables of the commits sessions make, added when a record is opened.

Schema 7 only adds tables, as steps 2 to 6 did, so a record of 0.3.2 keeps every row; an older
Orchestraty refuses a schema 7 record, as it refuses any newer one."""
import sqlite3

from orchestraty.coordinator import record as record_module
from orchestraty.coordinator.record import SCHEMA, Record


def schema_6_record(path):
    """A record as 0.3.2 left it (schema 6), with a repository, a session and a teammate's branch."""
    db = sqlite3.connect(str(path))
    db.executescript(record_module._TABLES)
    for step in range(2, 7):
        for sql in record_module._MIGRATIONS[step]:
            db.execute(sql)
    db.execute("INSERT INTO meta VALUES ('schema', '6')")
    db.execute("INSERT INTO repos (key, common_dir, name) VALUES ('/r/.git', '/r/.git', 'r')")
    db.execute("INSERT INTO sessions VALUES ('A', 'claude', 1, '/r', '/r', 'main', 'c0', 0, 1, 2, 'live', '', '')")
    db.execute("INSERT INTO team_sessions (session_id, repo_id, remote, branch, people, writers, evidence) "
               "VALUES ('team-0123456789ab', 1, 'origin', 'feat/x', '[\"asha\"]', '[]', 'commits')")
    db.commit()
    db.close()


def rows(path, table):
    db = sqlite3.connect(str(path))
    try:
        return db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
    finally:
        db.close()


def columns(rec, table):
    return [r[1] for r in rec.db.execute(f"PRAGMA table_info({table})")]


def indexes(rec, table):
    return {r[1] for r in rec.db.execute(f"PRAGMA index_list({table})")}


def test_a_schema_6_record_is_brought_up_to_date_and_keeps_every_row(tmp_path):
    path = tmp_path / "record.sqlite"
    schema_6_record(path)
    kept = ("repos", "sessions", "team_sessions", "events", "changes")
    before = {t: rows(path, t) for t in kept}
    rec = Record(str(path))
    try:
        assert rec.meta_get("schema") == "8" == str(SCHEMA)
        assert all(rec.has_table(t) for t in ("session_commits", "session_ranges"))
        assert rec.db.execute("SELECT COUNT(*) FROM session_commits").fetchone()[0] == 0
    finally:
        rec.close()
    assert {t: rows(path, t) for t in kept} == before                 # every row as it was
    Record(str(path)).close()                                         # opening it again changes nothing
    assert {t: rows(path, t) for t in kept} == before


def test_a_new_record_has_the_commit_tables_indexed_by_commit_and_patch_id(tmp_path):
    rec = Record(str(tmp_path / "r" / "record.sqlite"))
    try:
        assert rec.meta_get("schema") == "8"
        assert columns(rec, "session_commits") == ["session_id", "repo_id", "commit_id", "patch_id", "commit_time",
                                                   "recorded", "how"]
        assert columns(rec, "session_ranges") == ["session_id", "repo_id", "base", "tip", "patch_id", "recorded"]
        assert {"session_commits_by_commit", "session_commits_by_patch"} <= indexes(rec, "session_commits")
        assert "session_ranges_by_patch" in indexes(rec, "session_ranges")
    finally:
        rec.close()
