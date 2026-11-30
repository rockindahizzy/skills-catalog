"""FR-04: Version a skill.

Acceptance criteria:
  AC1 Publishing a skill whose name already exists creates a new version; prior
      versions are retained.
  AC2 A developer can see a skill's version history.
  AC3 Retrieving a skill returns the latest version by default; an earlier
      version can be retrieved when asked for.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from skills_catalog.errors import ValidationError
from skills_catalog.service import Catalog


def _edit(skill_dir: Path, suffix: str) -> None:
    manifest = skill_dir / "SKILL.md"
    manifest.write_text(manifest.read_text() + suffix)


def test_ac1_republishing_creates_a_new_version_and_retains_the_old(
    catalog: Catalog, skill_dir: Path
) -> None:
    first = catalog.publish(skill_dir)
    _edit(skill_dir, "\nAlso mention the compare link.\n")
    second = catalog.publish(skill_dir)

    assert (first.version, second.version) == (1, 2)
    assert second.previous_version == 1
    assert catalog.get("release-note-draft", 1).version == 1  # still there


def test_ac1_nothing_is_overwritten_the_old_content_is_intact(
    catalog: Catalog, skill_dir: Path
) -> None:
    original = (skill_dir / "SKILL.md").read_text()
    catalog.publish(skill_dir)
    _edit(skill_dir, "\nA second instruction.\n")
    catalog.publish(skill_dir)

    assert catalog.get("release-note-draft", 1).manifest_text == original


def test_ac2_history_lists_every_version_with_what_changed(
    catalog: Catalog, skill_dir: Path
) -> None:
    catalog.publish(skill_dir)
    (skill_dir / "templates" / "security.md").write_text("# Security\n")
    catalog.publish(skill_dir)
    (skill_dir / "templates" / "security.md").unlink()
    catalog.publish(skill_dir)

    history = catalog.history("release-note-draft")

    assert [entry.version for entry in history] == [1, 2, 3]
    assert history[0].changes is None, "the first version has nothing to compare against"
    assert history[1].changes is not None
    assert history[1].changes.added == ["templates/security.md"]
    assert history[2].changes is not None
    assert history[2].changes.removed == ["templates/security.md"]


def test_ac2_history_reports_a_changed_file_as_changed(catalog: Catalog, skill_dir: Path) -> None:
    catalog.publish(skill_dir)
    _edit(skill_dir, "\nOne more rule.\n")
    catalog.publish(skill_dir)

    changes = catalog.history("release-note-draft")[1].changes

    assert changes is not None
    assert changes.changed == ["SKILL.md"]
    assert changes.added == [] and changes.removed == []


def test_ac3_get_returns_the_latest_by_default(catalog: Catalog, skill_dir: Path) -> None:
    catalog.publish(skill_dir)
    _edit(skill_dir, "\nNewest instruction.\n")
    catalog.publish(skill_dir)

    payload = catalog.get("release-note-draft")

    assert payload.version == 2
    assert payload.is_latest
    assert "Newest instruction." in payload.manifest_text


def test_ac3_an_earlier_version_can_be_asked_for(catalog: Catalog, skill_dir: Path) -> None:
    catalog.publish(skill_dir)
    _edit(skill_dir, "\nNewest instruction.\n")
    catalog.publish(skill_dir)

    payload = catalog.get("release-note-draft", 1)

    assert payload.version == 1
    assert not payload.is_latest
    assert payload.latest_version == 2
    assert "Newest instruction." not in payload.manifest_text


def test_republishing_identical_content_is_idempotent(catalog: Catalog, skill_dir: Path) -> None:
    """A retry should not inflate the history a developer has to read.

    See DESIGN.md: this compares against the latest version only, so a
    deliberate revert is still a real publishing event.
    """
    catalog.publish(skill_dir)

    repeat = catalog.publish(skill_dir)

    assert repeat.created is False
    assert repeat.version == 1
    assert len(catalog.history("release-note-draft")) == 1


def test_reverting_to_older_content_is_a_new_version(catalog: Catalog, skill_dir: Path) -> None:
    original = (skill_dir / "SKILL.md").read_text()
    catalog.publish(skill_dir)
    _edit(skill_dir, "\nA change we regret.\n")
    catalog.publish(skill_dir)

    (skill_dir / "SKILL.md").write_text(original)
    reverted = catalog.publish(skill_dir)

    assert reverted.created is True
    assert reverted.version == 3
    history = catalog.history("release-note-draft")
    assert history[2].content_digest == history[0].content_digest


def test_malformed_update_leaves_existing_versions_untouched(
    catalog: Catalog, skill_dir: Path, write_manifest
) -> None:
    """UC-04 exception: 'the existing version(s) are untouched'."""
    catalog.publish(skill_dir)
    write_manifest(skill_dir, name="release-note-draft", description=None)

    with pytest.raises(ValidationError):
        catalog.publish(skill_dir)

    assert [entry.version for entry in catalog.history("release-note-draft")] == [1]
    assert catalog.get("release-note-draft").version == 1


def test_versions_are_numbered_per_skill_not_globally(catalog: Catalog, skill_dir: Path) -> None:
    catalog.publish(skill_dir)
    catalog.publish(manifest="---\nname: other\ndescription: Another skill.\n---\n\nbody\n")

    assert catalog.get("other").version == 1
