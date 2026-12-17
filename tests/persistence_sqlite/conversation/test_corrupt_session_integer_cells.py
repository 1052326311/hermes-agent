"""Regression coverage for malformed integer cells in session records (#171373)."""

import logging
import sqlite3

from persistence.conversation.sessions import NewSession, SessionQuery, SessionWindow
from tests.persistence_sqlite.conftest import store_for


def test_corrupt_integer_cells_degrade_one_session_row(backend, scope_a, caplog):
    sessions = backend.open(scope_a).sessions
    sessions.create(NewSession("bad", "cli"))
    sessions.create(NewSession("good", "cli"))

    with sqlite3.connect(store_for(scope_a)) as connection:
        connection.execute(
            """
            UPDATE sessions
            SET git_metadata_generation = 'unknown',
                compression_fallback_streak = 'fallback',
                compression_ineffective_count = 'llm',
                compression_overload_streak = 'overloaded',
                rewind_count = 'rewound',
                transcript_revision = 'revision',
                runtime_revision = 'runtime',
                runtime_generation = 'generation'
            WHERE id = 'bad'
            """
        )
        connection.execute(
            "UPDATE sessions SET git_metadata_generation = '7', runtime_revision = '8' WHERE id = 'good'"
        )

    with caplog.at_level(logging.WARNING, logger="persistence.sqlite.conversation.sessions"):
        listed = {
            entry.session.session_id: entry.session
            for entry in sessions.list_sessions(SessionQuery(), SessionWindow(limit=10))
        }
        bad = sessions.get("bad")

    assert bad is not None
    assert listed["bad"].session_id == bad.session_id == "bad"
    assert [
        bad.git_metadata_generation,
        bad.compression_fallback_streak,
        bad.compression_ineffective_count,
        bad.compression_overload_streak,
        bad.rewind_count,
        bad.transcript_revision,
        bad.runtime_revision,
        bad.runtime_generation,
    ] == [0] * 8
    assert listed["good"].git_metadata_generation == 7
    assert listed["good"].runtime_revision == 8
    assert "corrupt compression_ineffective_count 'llm' on session bad" in caplog.text
