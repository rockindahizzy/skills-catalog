"""Publishing under contention.

Version numbers are read-then-incremented, so two publishes of the same skill
can compute the same next number. The unique constraint on ``(skill_name,
version)`` makes the database reject the loser, which then retries.

These tests make the first attempt read a stale latest version, which is what a
loser in the race sees, and let the real insert hit the real constraint. The
assertions are about the recovery.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from skills_catalog import repository
from skills_catalog.errors import PublishConflict
from skills_catalog.service import PUBLISH_ATTEMPTS, Catalog

SKILL = "release-note-draft"


def _edit(skill_dir: Path, suffix: str) -> None:
    manifest = skill_dir / "SKILL.md"
    manifest.write_text(manifest.read_text() + suffix)


def _stale_reads(monkeypatch, stale, *, forever: bool = False) -> list[str]:
    """Make ``latest_version`` return ``stale`` on the first call (or always).

    Returns the call log, so a test can assert how many attempts were made.
    """
    real = repository.latest_version
    calls: list[str] = []

    def stale_first(session, name, **kwargs):
        calls.append(name)
        if forever or len(calls) == 1:
            return stale
        return real(session, name, **kwargs)

    monkeypatch.setattr(repository, "latest_version", stale_first)
    return calls


def test_a_publish_that_loses_the_race_retries_and_takes_the_next_free_number(
    catalog: Catalog, skill_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = catalog.publish(skill_dir)
    _edit(skill_dir, "\nSecond version.\n")
    catalog.publish(skill_dir)

    stale = SimpleNamespace(version=1, content_digest=first.content_digest)
    calls = _stale_reads(monkeypatch, stale)

    _edit(skill_dir, "\nThird version.\n")
    result = catalog.publish(skill_dir)

    assert len(calls) == 2, "expected exactly one retry"
    assert result.created is True
    assert result.version == 3, "the retry must take 3, not re-attempt 2"
    assert [entry.version for entry in catalog.history(SKILL)] == [1, 2, 3]


def test_losing_to_a_concurrent_publish_of_identical_content_is_a_no_op(
    catalog: Catalog, skill_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retry re-runs the identical-content check, so it cannot duplicate.

    Two developers publishing the same bytes at the same time should end with
    one version.
    """
    first = catalog.publish(skill_dir)
    _edit(skill_dir, "\nSecond version.\n")
    second = catalog.publish(skill_dir)

    stale = SimpleNamespace(version=1, content_digest=first.content_digest)
    calls = _stale_reads(monkeypatch, stale)

    # Publish exactly what version 2 already holds.
    result = catalog.publish(skill_dir)

    assert len(calls) == 2
    assert result.created is False
    assert result.version == second.version
    assert [entry.version for entry in catalog.history(SKILL)] == [1, 2]


def test_sustained_contention_fails_cleanly_and_stores_nothing(
    catalog: Catalog, skill_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every attempt losing is a clear domain error, not an opaque driver one."""
    first = catalog.publish(skill_dir)
    _edit(skill_dir, "\nSecond version.\n")
    catalog.publish(skill_dir)

    stale = SimpleNamespace(version=1, content_digest=first.content_digest)
    calls = _stale_reads(monkeypatch, stale, forever=True)

    _edit(skill_dir, "\nThird version.\n")
    with pytest.raises(PublishConflict) as caught:
        catalog.publish(skill_dir)

    assert len(calls) == PUBLISH_ATTEMPTS
    assert caught.value.attempts == PUBLISH_ATTEMPTS
    assert "Nothing was stored" in str(caught.value)
    assert [entry.version for entry in catalog.history(SKILL)] == [1, 2]


def test_a_conflict_leaves_no_orphaned_blobs_behind(
    catalog: Catalog, skill_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each attempt is one transaction, so a losing attempt's blobs roll back."""
    from sqlalchemy import func, select

    from skills_catalog.models import Blob

    first = catalog.publish(skill_dir)
    _edit(skill_dir, "\nSecond version.\n")
    catalog.publish(skill_dir)

    with catalog.engine.connect() as connection:
        before = connection.execute(select(func.count()).select_from(Blob)).scalar_one()

    stale = SimpleNamespace(version=1, content_digest=first.content_digest)
    _stale_reads(monkeypatch, stale, forever=True)

    _edit(skill_dir, "\nContent that never lands.\n")
    with pytest.raises(PublishConflict):
        catalog.publish(skill_dir)

    with catalog.engine.connect() as connection:
        after = connection.execute(select(func.count()).select_from(Blob)).scalar_one()

    assert after == before, "a failed publish must not leave blobs behind"


def test_an_integrity_error_that_is_not_a_version_conflict_still_surfaces(
    catalog: Catalog, skill_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retry must not swallow a genuine constraint problem indefinitely.

    A non-conflict database error is retried too, because the attempt cannot
    tell them apart without parsing dialect-specific messages, but it still ends
    as a failure.
    """
    from sqlalchemy.exc import IntegrityError as DatabaseIntegrityError

    def always_broken(*_args, **_kwargs):
        raise DatabaseIntegrityError("INSERT ...", {}, Exception("CHECK constraint failed"))

    monkeypatch.setattr(repository, "add_version", always_broken)

    with pytest.raises(PublishConflict):
        catalog.publish(skill_dir)

    assert catalog.count() == 0


def test_real_processes_publishing_the_same_skill_at_once_each_get_a_version(
    tmp_path: Path,
) -> None:
    """The tests above stage the race. This one runs it with separate processes."""
    import os
    import subprocess
    import sys

    url = f"sqlite+pysqlite:///{tmp_path / 'shared.db'}"
    env = {**os.environ, "SKILLS_CATALOG_DB_URL": url}
    writers = 6
    for i in range(writers):
        root = tmp_path / f"copy-{i}"
        root.mkdir()
        (root / "SKILL.md").write_text(f"---\nname: racer\ndescription: d\n---\n\nbody {i}\n")

    processes = [
        subprocess.Popen(
            [sys.executable, "-m", "skills_catalog.cli", "publish", str(tmp_path / f"copy-{i}")],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for i in range(writers)
    ]
    failures = [p.communicate()[1].decode() for p in processes if p.wait() != 0]

    assert not failures, failures[0]
    with Catalog.open(url) as catalog:
        history = catalog.history("racer")
        assert [entry.version for entry in history] == list(range(1, writers + 1))
        assert len({entry.content_digest for entry in history}) == writers
