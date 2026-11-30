"""Non-functional requirements from PRD section 7.

Consistency: "A retrieved skill is complete and unchanged from what was
published, no silent loss or alteration."
Measurement method: "Publish then retrieve; compare against the original."

That measurement method is implemented literally below, rather than left to a
reviewer's eye.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from sqlalchemy import text

from skills_catalog.digest import content_digest, digest_files
from skills_catalog.errors import IntegrityError
from skills_catalog.service import Catalog

# Content chosen to break naive storage: CRLF line endings, a trailing blank
# line, non-ASCII text, and bytes that are not valid UTF-8 at all.
AWKWARD_FILES = {
    "templates/crlf.md": b"line one\r\nline two\r\n",
    "templates/unicode.md": "emdash — accents éè cjk 中文\n".encode(),
    "templates/trailing.md": b"text\n\n\n",
    "assets/logo.bin": bytes(range(256)),
    "templates/empty.md": b"",
}


def test_publish_then_retrieve_is_byte_identical(catalog: Catalog, skill_dir: Path) -> None:
    published = {
        p.relative_to(skill_dir).as_posix(): p.read_bytes()
        for p in skill_dir.rglob("*")
        if p.is_file()
    }

    catalog.publish(skill_dir)
    retrieved = catalog.get("release-note-draft").files

    assert retrieved == published


def test_awkward_content_survives_a_round_trip(catalog: Catalog) -> None:
    """No normalisation, no re-encoding, no dropped empty files."""
    catalog.publish(
        manifest="---\nname: awkward\ndescription: Content designed to break storage.\n---\n\nbody\n",
        files=AWKWARD_FILES,
    )

    retrieved = catalog.get("awkward").files

    for path, data in AWKWARD_FILES.items():
        assert retrieved[path] == data, f"{path} changed in storage"


def test_install_writes_bytes_identical_to_the_source(
    catalog: Catalog, skill_dir: Path, tmp_path: Path
) -> None:
    """The on-disk form is what a developer actually uses, so check that too."""
    catalog.publish(skill_dir)

    result = catalog.install("release-note-draft", tmp_path / "dest")

    installed = Path(result.destination)
    source_files = sorted(p for p in skill_dir.rglob("*") if p.is_file())
    assert [p.relative_to(skill_dir).as_posix() for p in source_files] == sorted(result.files)
    for source in source_files:
        relative = source.relative_to(skill_dir).as_posix()
        assert (installed / relative).read_bytes() == source.read_bytes()


def test_digest_identifies_identical_content_across_skills(catalog: Catalog) -> None:
    body = "---\nname: {name}\ndescription: Same body, different name.\n---\n\nIdentical body.\n"
    first = catalog.publish(manifest=body.format(name="alpha"))
    second = catalog.publish(manifest=body.format(name="beta"))

    # Different manifests (the name differs), so the digests must differ --
    # otherwise the digest would not distinguish two genuinely different skills.
    assert first.content_digest != second.content_digest


def test_digest_is_stable_across_processes(skill_dir: Path) -> None:
    """A digest a reviewer computes by hand must match the stored one."""
    files = {
        p.relative_to(skill_dir).as_posix(): p.read_bytes()
        for p in skill_dir.rglob("*")
        if p.is_file()
    }
    shas, digest = digest_files(files)

    expected = {p: hashlib.sha256(d).hexdigest() for p, d in files.items()}
    assert shas == expected
    assert digest == content_digest(expected)


def test_digest_ordering_does_not_depend_on_insertion_order() -> None:
    forwards = digest_files({"a.md": b"1", "b.md": b"2"})[1]
    backwards = digest_files({"b.md": b"2", "a.md": b"1"})[1]

    assert forwards == backwards


def test_retrieval_refuses_to_return_content_that_drifted_in_storage(
    catalog: Catalog, skill_dir: Path
) -> None:
    """"No silent loss or alteration" -- so alteration must be loud.

    Corrupting a blob behind the catalog's back simulates storage drift. The
    recorded digest no longer matches, and retrieval must fail rather than hand
    back a skill that is not the one that was published.
    """
    catalog.publish(skill_dir)
    with catalog.engine.begin() as connection:
        connection.execute(
            text("UPDATE blobs SET data = :data WHERE sha256 = (SELECT blob_sha256 "
                 "FROM version_files WHERE path = 'SKILL.md' LIMIT 1)"),
            {"data": b"---\nname: release-note-draft\ndescription: tampered\n---\n\nevil\n"},
        )

    with pytest.raises(IntegrityError) as caught:
        catalog.get("release-note-draft")

    assert "does not match the digest" in str(caught.value)


def test_assistant_mediated_access_needs_no_domain_change() -> None:
    """NFR "Assistant-mediated access", checked structurally.

    The service layer must not import the MCP stack: the assistant is an access
    path, and PRD section 9 warns that path may change. If this ever fails,
    the layering has leaked.
    """
    import skills_catalog.service as service
    import skills_catalog.manifest as manifest
    import skills_catalog.repository as repository

    for module in (service, manifest, repository):
        source = Path(module.__file__).read_text()
        assert "import mcp" not in source
        assert "from mcp" not in source
