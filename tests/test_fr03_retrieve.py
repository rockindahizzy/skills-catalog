"""FR-03: Retrieve a skill through an AI assistant.

Acceptance criteria:
  AC1 A developer can retrieve a named skill.
  AC2 The retrieved skill is complete and unchanged from what was published
      (manifest + supporting files).
  AC3 Retrieving a skill that doesn't exist returns a clear "not found".
"""

from __future__ import annotations

from pathlib import Path

import pytest

from skills_catalog.errors import SkillNotFound, ValidationError, VersionNotFound
from skills_catalog.service import Catalog


def test_ac1_retrieves_a_named_skill(catalog: Catalog, skill_dir: Path) -> None:
    catalog.publish(skill_dir)

    payload = catalog.get("release-note-draft")

    assert payload.name == "release-note-draft"
    assert payload.version == 1
    assert payload.is_latest


def test_ac2_manifest_and_supporting_files_come_back_unchanged(
    catalog: Catalog, skill_dir: Path
) -> None:
    published = {
        p.relative_to(skill_dir).as_posix(): p.read_bytes()
        for p in skill_dir.rglob("*")
        if p.is_file()
    }
    catalog.publish(skill_dir)

    payload = catalog.get("release-note-draft")

    assert payload.files == published
    assert payload.manifest_text == (skill_dir / "SKILL.md").read_text()


def test_ac2_frontmatter_keys_the_parser_ignores_still_survive(catalog: Catalog) -> None:
    """"Unchanged" has to mean unchanged, including parts we do not model.

    The manifest's raw bytes are stored, so an unrecognised key round-trips
    rather than being dropped by a re-render.
    """
    manifest = (
        "---\n"
        "name: forward-compatible\n"
        "description: Carries a key this version does not model.\n"
        "allowed-tools: Bash, Read\n"
        "---\n\n"
        "Body.\n"
    )
    catalog.publish(manifest=manifest)

    assert catalog.get("forward-compatible").manifest_text == manifest


def test_ac3_unknown_skill_gives_a_clear_not_found(catalog: Catalog) -> None:
    with pytest.raises(SkillNotFound) as caught:
        catalog.get("no-such-skill")

    message = str(caught.value)
    assert "no-such-skill" in message
    assert "no skill named" in message.lower()


def test_unknown_version_names_what_is_available(catalog: Catalog, skill_dir: Path) -> None:
    catalog.publish(skill_dir)

    with pytest.raises(VersionNotFound) as caught:
        catalog.get("release-note-draft", 7)

    assert caught.value.available == [1]
    assert "Available versions: 1" in str(caught.value)


def test_install_writes_a_ready_to_use_directory(catalog: Catalog, skill_dir: Path, tmp_path: Path) -> None:
    """FR-03's postcondition is 'ready to use', which means on disk."""
    catalog.publish(skill_dir)
    destination = tmp_path / "skills"

    result = catalog.install("release-note-draft", destination)

    installed = Path(result.destination)
    assert installed == destination / "release-note-draft"
    assert sorted(result.files) == ["SKILL.md", "templates/release-note.md"]
    for path in result.files:
        assert (installed / path).read_bytes() == (skill_dir / path).read_bytes()


def test_install_refuses_to_clobber_a_non_empty_directory(
    catalog: Catalog, skill_dir: Path, tmp_path: Path
) -> None:
    catalog.publish(skill_dir)
    destination = tmp_path / "skills"
    catalog.install("release-note-draft", destination)

    with pytest.raises(ValidationError):
        catalog.install("release-note-draft", destination)

    catalog.install("release-note-draft", destination, overwrite=True)  # explicit is fine


def test_install_can_write_an_earlier_version(
    catalog: Catalog, skill_dir: Path, tmp_path: Path
) -> None:
    catalog.publish(skill_dir)
    (skill_dir / "SKILL.md").write_text(
        (skill_dir / "SKILL.md").read_text() + "\nAn extra instruction.\n"
    )
    catalog.publish(skill_dir)

    result = catalog.install("release-note-draft", tmp_path / "old", version=1)

    assert result.version == 1
    assert "An extra instruction." not in (Path(result.destination) / "SKILL.md").read_text()
