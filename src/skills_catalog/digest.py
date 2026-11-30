"""Content hashing: how "complete and unchanged" becomes checkable.

PRD NFR-Consistency asks that a retrieved skill be "complete and unchanged from
what was published, no silent loss or alteration", and gives the measurement
method as "publish then retrieve; compare against the original". Rather than
leave that to a reviewer's eye, every file is keyed by the SHA-256 of its bytes
and every version carries a digest over its whole file set. Comparing two
skills then reduces to comparing two 64-character strings, and retrieval can
verify storage did not drift under it.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping

#: Bumped if the canonical form below ever changes, so old digests stay
#: interpretable instead of silently comparing unequal.
DIGEST_VERSION = "1"


def blob_sha256(data: bytes) -> str:
    """The content address of one file's bytes."""
    return hashlib.sha256(data).hexdigest()


def content_digest(file_shas: Mapping[str, str]) -> str:
    """A digest over a version's complete ``{path: blob sha}`` set.

    The canonical form is deterministic and unambiguous: paths sorted, and each
    record NUL-separated so that no path containing a delimiter can be arranged
    to collide with a different file set.
    """
    hasher = hashlib.sha256()
    hasher.update(f"skills-catalog/v{DIGEST_VERSION}\n".encode())
    for path in sorted(file_shas):
        hasher.update(path.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(file_shas[path].encode("ascii"))
        hasher.update(b"\n")
    return hasher.hexdigest()


def digest_files(files: Mapping[str, bytes]) -> tuple[dict[str, str], str]:
    """Hash each file and the set as a whole."""
    shas = {path: blob_sha256(data) for path, data in files.items()}
    return shas, content_digest(shas)
