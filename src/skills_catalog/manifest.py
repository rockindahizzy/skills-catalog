"""The skill format: ``SKILL.md`` plus optional supporting files.

We adopt the Agent Skill convention already used by Claude Code and similar
assistants -- a Markdown file whose YAML frontmatter carries ``name`` and
``description`` and whose body is the instruction text:

    ---
    name: release-note-draft
    description: Draft release notes from a list of merged pull requests.
    ---

    Given a list of merged PRs, group them by type and write ...

Using the real-world format rather than inventing one means a retrieved skill is
immediately usable: it drops into a skills directory and works.

Only a small, predictable subset of YAML is parsed (``key: value`` scalars, with
optional surrounding quotes). That is a deliberate limit, not an oversight: the
*raw* manifest bytes are what get stored and returned, so any frontmatter key
this parser does not understand still survives a publish/retrieve round trip
untouched. The parse exists to validate and to feed search, not to re-render.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .errors import ValidationError
from .models import NAME_LEN, PATH_LEN

#: The manifest's path within a skill. Stored as a file like any other.
MANIFEST_PATH = "SKILL.md"

#: Skill names are slugs: lowercase, digit- or letter-initial, hyphen-separated.
#: Constrained because the name is an identifier developers type at an assistant
#: and a directory name on retrieval.
NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]*$")

_FRONTMATTER = re.compile(r"\A---[ \t]*\r?\n(?P<meta>.*?)(?:\r?\n)?---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


@dataclass(frozen=True, slots=True)
class Manifest:
    """The validated, parsed view of a ``SKILL.md``."""

    name: str
    description: str
    body: str
    #: Frontmatter keys beyond name/description, kept so callers can show them.
    #: Not used for storage -- the raw bytes are stored verbatim.
    extra: dict[str, str]


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Split a manifest into its frontmatter mapping and its body.

    Raises ValidationError when the frontmatter block is missing or malformed,
    because a skill with no frontmatter has no name or description and so cannot
    be published (PRD FR-01 AC3).
    """
    match = _FRONTMATTER.match(text)
    if match is None:
        raise ValidationError(
            f"{MANIFEST_PATH} must start with a YAML frontmatter block delimited by '---' "
            "lines, carrying at least 'name' and 'description'.",
            field="frontmatter",
        )

    meta: dict[str, str] = {}
    for lineno, raw_line in enumerate(match.group("meta").splitlines(), start=2):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition(":")
        if not separator:
            raise ValidationError(
                f"{MANIFEST_PATH} line {lineno}: expected 'key: value' in the frontmatter, "
                f"got {raw_line.strip()!r}.",
                field="frontmatter",
            )
        meta[key.strip()] = _unquote(value.strip())

    return meta, text[match.end() :]


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def parse_manifest(text: str) -> Manifest:
    """Parse and validate a manifest.

    Every rejection names the offending field so the assistant relaying it can
    tell the developer exactly what to fix.
    """
    meta, body = parse_frontmatter(text)

    name = meta.get("name", "").strip()
    if not name:
        raise ValidationError(
            f"{MANIFEST_PATH} is missing a 'name'. Add 'name: <slug>' to the frontmatter.",
            field="name",
        )
    if not NAME_PATTERN.match(name):
        raise ValidationError(
            f"Skill name {name!r} is not a valid slug. Use lowercase letters, digits and "
            "hyphens, starting with a letter or digit (for example 'release-note-draft').",
            field="name",
        )
    if len(name) > NAME_LEN:
        raise ValidationError(
            f"Skill name is {len(name)} characters; the limit is {NAME_LEN}.", field="name"
        )

    description = meta.get("description", "").strip()
    if not description:
        raise ValidationError(
            f"Skill {name!r} is missing a 'description'. It is what another developer's "
            "assistant matches against when searching, so it cannot be empty.",
            field="description",
        )

    if not body.strip():
        raise ValidationError(
            f"Skill {name!r} has an empty body. The text after the frontmatter is the "
            "instruction the assistant follows, so it cannot be empty.",
            field="body",
        )

    extra = {k: v for k, v in meta.items() if k not in {"name", "description"}}
    return Manifest(name=name, description=description, body=body, extra=extra)


def validate_relative_path(path: str) -> str:
    """Normalise and check a supporting file's path.

    Catalog contents get written onto *another* developer's disk by
    ``install``, so a path that escapes the destination directory is a real
    hazard even though the PRD defers authentication (section 8). Rejecting at
    publish time means a malicious path never enters the catalog at all, rather
    than relying on every future reader to re-check.
    """
    if "\x00" in path:
        raise ValidationError(f"File path {path!r} contains a null byte.", field="files")

    normalised = path.replace("\\", "/").strip()
    if not normalised:
        raise ValidationError("A supporting file has an empty path.", field="files")
    if normalised.startswith("/"):
        raise ValidationError(
            f"File path {path!r} is absolute; supporting files must be relative to the "
            "skill directory.",
            field="files",
        )
    if re.match(r"^[A-Za-z]:", normalised):
        raise ValidationError(
            f"File path {path!r} has a drive letter; supporting files must be relative.",
            field="files",
        )

    parts = [p for p in PurePosixPath(normalised).parts if p != "."]
    if any(part == ".." for part in parts):
        raise ValidationError(
            f"File path {path!r} escapes the skill directory with '..'.", field="files"
        )
    if not parts:
        raise ValidationError(f"File path {path!r} does not name a file.", field="files")

    cleaned = "/".join(parts)
    if len(cleaned) > PATH_LEN:
        raise ValidationError(
            f"File path {cleaned!r} is {len(cleaned)} characters; the limit is {PATH_LEN}.",
            field="files",
        )
    return cleaned


def read_skill_directory(source: Path) -> dict[str, bytes]:
    """Read a skill directory into a ``{relative path: bytes}`` mapping.

    Everything under the directory is included, so a skill can ship templates,
    examples or scripts. Noise that is never part of a skill is skipped.
    """
    source = Path(source).expanduser()
    if not source.is_dir():
        raise ValidationError(
            f"{source} is not a directory. Publish a skill directory containing a "
            f"{MANIFEST_PATH}.",
            field="source_dir",
        )

    manifest_file = source / MANIFEST_PATH
    if not manifest_file.is_file():
        raise ValidationError(
            f"{source} has no {MANIFEST_PATH}. A skill is a {MANIFEST_PATH} plus optional "
            "supporting files.",
            field="source_dir",
        )

    skip_dirs = {".git", "__pycache__", ".venv", "node_modules", ".pytest_cache", ".DS_Store"}
    files: dict[str, bytes] = {}
    for entry in sorted(source.rglob("*")):
        if entry.is_dir() or entry.is_symlink():
            continue
        relative = entry.relative_to(source)
        if any(part in skip_dirs for part in relative.parts):
            continue
        files[validate_relative_path(relative.as_posix())] = entry.read_bytes()

    return files
