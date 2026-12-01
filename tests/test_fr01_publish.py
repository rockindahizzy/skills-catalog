"""FR-01: Publish a skill.

Acceptance criteria from the PRD:
  AC1 A developer can publish a skill (manifest + any supporting files).
  AC2 A published skill is available to another developer, complete.
  AC3 A skill missing a name, description, or body is rejected with an
      explanation; nothing partial is stored.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from skills_catalog.errors import ValidationError
from skills_catalog.service import Catalog


def test_ac1_publishes_a_manifest_with_supporting_files(catalog: Catalog, skill_dir: Path) -> None:
    result = catalog.publish(skill_dir)

    assert result.name == "release-note-draft"
    assert result.version == 1
    assert result.created is True
    assert result.file_count == 2  # SKILL.md + the template


def test_ac1_publishes_an_inline_manifest_without_a_shared_filesystem(catalog: Catalog) -> None:
    """The catalog must be usable by a caller that has no directory to point at."""
    result = catalog.publish(
        manifest="---\nname: inline-skill\ndescription: Published inline.\n---\n\nDo the thing.\n",
        files={"templates/t.md": b"# template\n"},
    )

    assert (result.name, result.version, result.file_count) == ("inline-skill", 1, 2)


def test_ac2_published_skill_is_available_complete(catalog: Catalog, skill_dir: Path) -> None:
    catalog.publish(skill_dir)

    payload = catalog.get("release-note-draft")

    source = {
        p.relative_to(skill_dir).as_posix(): p.read_bytes()
        for p in skill_dir.rglob("*")
        if p.is_file()
    }
    assert payload.files == source


@pytest.mark.parametrize(
    ("field", "kwargs"),
    [
        ("name", {"name": None, "description": "d", "body": "b"}),
        ("description", {"name": "x", "description": None, "body": "b"}),
        ("body", {"name": "x", "description": "d", "body": ""}),
    ],
)
def test_ac3_missing_field_is_rejected_with_an_explanation(
    catalog: Catalog, tmp_path: Path, write_manifest, field: str, kwargs: dict
) -> None:
    root = write_manifest(tmp_path / "bad", **kwargs)

    with pytest.raises(ValidationError) as caught:
        catalog.publish(root)

    assert caught.value.field == field
    # An assistant relays this message verbatim, so it has to name the field.
    assert field in str(caught.value).lower()


def test_ac3_rejection_stores_nothing_partial(
    catalog: Catalog, tmp_path: Path, write_manifest
) -> None:
    """UC-01 exception: 'nothing partial is stored'."""
    root = write_manifest(tmp_path / "bad", name="half-stored", description=None)

    with pytest.raises(ValidationError):
        catalog.publish(root)

    assert catalog.count() == 0
    assert catalog.list_skills() == []


def test_name_must_be_a_slug(catalog: Catalog, tmp_path: Path, write_manifest) -> None:
    root = write_manifest(tmp_path / "bad", name="Release Notes!")

    with pytest.raises(ValidationError) as caught:
        catalog.publish(root)

    assert caught.value.field == "name"


def test_directory_without_a_manifest_is_rejected(catalog: Catalog, tmp_path: Path) -> None:
    empty = tmp_path / "no-manifest"
    empty.mkdir()

    with pytest.raises(ValidationError) as caught:
        catalog.publish(empty)

    assert "SKILL.md" in str(caught.value)


@pytest.mark.parametrize("bad_path", ["../escape.md", "/etc/passwd", "a/../../b.md", "C:/x.md"])
def test_supporting_file_paths_cannot_escape_the_skill_directory(
    catalog: Catalog, bad_path: str
) -> None:
    """Catalog contents get written to another developer's disk by install.

    Authentication is out of scope (PRD section 8), but a path that escapes the
    destination is rejected at publish time so it never enters the catalog.
    """
    with pytest.raises(ValidationError) as caught:
        catalog.publish(
            manifest="---\nname: evil\ndescription: Tries to escape.\n---\n\nbody\n",
            files={bad_path: b"x"},
        )

    assert caught.value.field == "files"


@pytest.mark.parametrize(
    ("frontmatter", "expected"),
    [
        ("description: >-\n  Extract text from PDFs.\n  Use when: the user has one.",
         "Extract text from PDFs. Use when: the user has one."),
        ("description: |\n  Deploy services\n  to kubernetes", "Deploy services\nto kubernetes"),
        ("description: Deploy services\n  to kubernetes", "Deploy services to kubernetes"),
        ("description: Does things\nallowed-tools:\n  - Read\n  - Bash", "Does things"),
        ("allowed-tools:\n- Read\n- Bash\ndescription: Does things", "Does things"),
    ],
)
def test_frontmatter_shapes_real_skills_use_are_accepted(
    catalog: Catalog, frontmatter: str, expected: str
) -> None:
    """Folded, literal and wrapped descriptions, and list-valued keys."""
    manifest = f"---\nname: real-skill\n{frontmatter}\n---\n\nbody\n"

    catalog.publish(manifest=manifest)

    payload = catalog.get("real-skill")
    assert payload.description == expected
    assert payload.manifest_text == manifest


def test_a_nested_key_cannot_override_the_skills_name_or_description(catalog: Catalog) -> None:
    manifest = (
        "---\nname: outer\ndescription: The real description\n"
        "metadata:\n  name: inner\n  description: nested one\n---\n\nbody\n"
    )

    result = catalog.publish(manifest=manifest)

    assert result.name == "outer"
    assert catalog.get("outer").description == "The real description"


def test_a_manifest_that_is_not_utf8_is_rejected_with_an_explanation(
    catalog: Catalog, tmp_path: Path
) -> None:
    root = tmp_path / "binary-skill"
    root.mkdir()
    (root / "SKILL.md").write_bytes(b"\xff\xfe---\nname: x\n")

    with pytest.raises(ValidationError, match="UTF-8"):
        catalog.publish(root)

    assert catalog.count() == 0
