# Skills Catalog — implementation plan

## Context

The attached PRD is a time-boxed
(~4 h) build exercise. The problem: a developer's reusable AI-assistant "skill"
lives only on their own machine, so every share is a hand-made copy that
immediately drifts. There is no single source of truth.

The exercise asks for one working loop: **Developer 1 publishes a skill once →
Developer 2's AI assistant discovers and retrieves the identical skill, with no
file or repo handoff → re-publishing creates a new version and keeps history
visible.** All technical choices are the builder's, and the brief states
explicitly that *thinking* is weighted above volume shipped.

Greenfield build in `/home/user` (currently empty, not a git repo).

Decisions taken with the user: Python + official MCP SDK; SQLAlchemy 2.x ORM as
the single schema definition with Alembic migrations, so the database can be
swapped later; search kept portable behind an interface rather than bound to
SQLite FTS5.

Environment verified: Python 3.13.18, `mcp` 2.3.0 installed, pytest 9.1.1,
`uv` present; `sqlalchemy==2.1.9` and `alembic==1.20.1` resolve and install
cleanly. Note `mcp` 2.x renamed `FastMCP` → `MCPServer`
(`from mcp.server.mcpserver import MCPServer`); code targets the v2 API, pinned
`mcp>=2,<3`.

## Design rationale (the part being graded)

Four decisions drive the build:

1. **The assistant is an access path, not the system.** PRD §9 says "if that
   isn't available, the access model changes" — so the domain core must not
   depend on MCP. Layering: `models`/`repository` → `service` (use cases) → two
   thin adapters (`mcp_server`, `cli`). The MCP server is a tool-signature shim
   over the service; an HTTP or web adapter would be the same shape.

2. **Storage is swappable by construction.** SQLAlchemy declarative models are
   the one schema definition; Alembic owns evolution. No dialect-specific DDL,
   types, or SQL — so SQLite → Postgres is a connection-URL change
   (`SKILLS_CATALOG_DB_URL`), not a rewrite. This is also why search is
   *not* built on FTS5: a portable `SearchIndex` port with an ILIKE-based
   default keeps the swap genuinely free, and FTS5 / Postgres `tsvector` become
   drop-in implementations behind the same interface. Documented as the
   next step, not built.

3. **"Complete and unchanged" should be checkable, not asserted.** Files are
   stored content-addressed by SHA-256; each version carries a `content_digest`
   over its sorted `(path, blob_sha)` set plus the manifest. NFR-Consistency's
   own measurement method ("publish then retrieve; compare against the
   original") becomes a one-line equality assertion, and retrieval verifies the
   digest before returning anything.

4. **Versions are immutable; publishing never overwrites.** Integer version per
   skill name from 1. Re-publishing byte-identical content returns the *existing*
   version rather than creating a no-op one — retries and idempotent automation
   shouldn't inflate history. History shows each version's timestamp, digest, and
   a files added/changed/removed summary against its predecessor, because Goal 2
   asks for the change to be *visible*, not merely for old rows to survive.

Skill format: Claude Agent Skill convention — `SKILL.md` with YAML frontmatter
(`name`, `description`), body is the instruction text, plus optional supporting
files at any depth. Using the real-world format means a retrieved skill is
immediately usable rather than needing translation.

## Files to create

```
/home/user/
  README.md                      short: install, run, 60-second demo, tests
  DESIGN.md                      decisions, trade-offs, answer to PRD Q1
  pyproject.toml                 mcp>=2,<3 · sqlalchemy>=2,<3 · alembic; dev: pytest
  alembic.ini
  .gitignore
  migrations/
    env.py                       reads SKILLS_CATALOG_DB_URL, target_metadata=Base
    script.py.mako
    versions/0001_initial.py     initial schema
  src/skills_catalog/
    __init__.py
    errors.py                    ValidationError, SkillNotFound, VersionNotFound
    manifest.py                  SKILL.md frontmatter parse/serialise + validation
    models.py                    SQLAlchemy declarative models — schema source of truth
    db.py                        engine/session from URL, migration runner, SQLite FK pragma
    repository.py                ORM data access: skills, versions, blobs, files
    search.py                    SearchIndex protocol + portable LikeSearchIndex
    service.py                   use cases: publish / search / get / history / install
    mcp_server.py                MCP tool surface (MCPServer, stdio)
    cli.py                       publish|search|get|history|install|serve|migrate
  examples/release-note-draft/   the PRD's own worked example
    SKILL.md
    templates/release-note.md
  tests/
    conftest.py                  tmp-path SQLite catalog fixture, migrated
    test_fr01_publish.py
    test_fr02_discover.py
    test_fr03_retrieve.py
    test_fr04_version.py
    test_nfr_consistency.py
    test_migrations.py           upgrade/downgrade + models-match-migrations
    test_mcp_end_to_end.py       drives the real server over stdio via mcp client
```

## Implementation steps

1. **`errors.py` + `manifest.py`** — parse `SKILL.md`: `---` frontmatter
   (minimal key/value parse, no PyYAML dependency), body after it. Validate
   `name` present and slug-shaped (`^[a-z0-9][a-z0-9-]*$`), `description`
   non-empty, body non-empty; each failure names the offending field (FR-01
   AC3). Reject unsafe supporting-file paths here — absolute, `..`, null bytes —
   since catalog files get written to another developer's disk by `install`.

2. **`models.py`** — declarative models, portable types only (`String`, `Text`,
   `Integer`, `LargeBinary`, `DateTime(timezone=True)`):
   - `Skill(name PK, created_at)`
   - `SkillVersion(skill_name FK, version, description, body, content_digest,
     published_at)`, `UniqueConstraint(skill_name, version)`
   - `Blob(sha256 PK, data)` — content-addressed, deduplicated across versions
   - `VersionFile(skill_name, version, path, blob_sha FK)`
   Blobs live in the DB rather than on disk so the catalog stays a single
   movable artifact (§9 "self-contained"); noted in DESIGN.md as a deliberate
   trade-off against large binaries.

3. **`db.py`** — engine + `sessionmaker` from `SKILLS_CATALOG_DB_URL` (default
   `sqlite:///~/.skills-catalog/catalog.db`); `PRAGMA foreign_keys=ON` via an
   event listener for SQLite only (it's off by default there, and silently so);
   `ensure_schema()` running `alembic upgrade head` programmatically via
   `alembic.command`, so the CLI and MCP server work first-run with no manual
   migration step.

4. **`migrations/`** — Alembic scaffold whose `env.py` takes the URL from the
   same env var and `target_metadata = Base.metadata`; one initial revision with
   a working `downgrade`.

5. **`search.py`** — `SearchIndex` protocol (`search(query, limit)`), plus
   `LikeSearchIndex`: tokenise the query, case-insensitive `ilike` across
   name/description/body, rank by matched-term count with name matches weighted
   above description above body, tie-break on recency. Scoped to each skill's
   latest version. Good enough for the demo and dialect-free.

6. **`repository.py` + `service.py`** — repository holds ORM queries; service
   holds the five use cases:
   - `publish(source_dir | manifest_text + files)` → `PublishResult(name,
     version, digest, created: bool)`, entirely inside one transaction so a
     rejected or failed publish stores nothing partial (UC-01/UC-04 exceptions)
   - `search(query, limit)` → name, description, latest version, published_at
   - `get(name, version=None)` → latest by default, specific version on request;
     verifies digest before returning
   - `history(name)` → every version with timestamp, digest, change summary
   - `install(name, dest_dir, version=None)` → writes manifest + files to disk,
     re-verifies digest, returns what it wrote

7. **`mcp_server.py`** — `MCPServer(name="skills-catalog", version=...)` with
   `@server.tool`:
   - `search_skills(query, limit=10)` — `readOnlyHint`; on no match returns an
     explicit "no skill matches …" message, since FR-02 AC3 requires the
     assistant to say so clearly
   - `get_skill(name, version=None)` — `readOnlyHint`
   - `list_skill_versions(name)` — `readOnlyHint`
   - `install_skill(name, dest_dir, version=None)` — the step that makes FR-03's
     "ready to use" literally true
   - `publish_skill(source_dir=None, manifest=None, files=None)` — from-disk and
     inline forms, so the server works with or without shared disk
   Not-found paths return clear messages, not opaque exceptions. Server
   `instructions` tell an assistant when to reach for the catalog.

8. **`cli.py`** — `argparse`: `publish`, `search`, `get`, `history`, `install`,
   `serve` (stdio), `migrate`. Developer 1 needs no assistant; Developer 2 gets
   the MCP server.

9. **Tests** — one module per FR, each test named for the acceptance criterion it
   covers, so the PRD → test mapping is obvious to a reviewer. Beyond the ACs:
   atomic-rejection, byte-exact round-trip, idempotent re-publish,
   earlier-version retrieval, path-traversal rejection, `upgrade`/`downgrade`,
   an autogenerate-diff-is-empty test proving models and migrations agree, and an
   end-to-end test launching the real MCP server as a subprocess over stdio and
   calling the tools through `mcp`'s client session.

10. **`README.md`** — what it is; `uv sync` / `pip install -e .`; seed the example
    skill; `claude mcp add skills-catalog -- <cmd>` plus raw `mcpServers` JSON;
    a 60-second demo walking UC-01 → UC-03; `pytest`; one line on pointing
    `SKILLS_CATALOG_DB_URL` at Postgres. Short by design (§9).

11. **`DESIGN.md`** — the four decisions with rationale, the deliberate omissions
    (no auth, no de-dup — §8), what I'd fix first with more time, and an answer
    to **Q1**, ranked with reasoning:
    1. *Provenance* (who published, when) — the first question anyone asks of
       executable instructions, and the natural precursor to the deferred auth.
    2. *Deprecation / yanking a version* — retrieval defaults to latest, so one
       bad latest poisons every consumer; versioning without a "not that one"
       signal is a trap.
    3. *Update propagation* — `install` is a copy, so the PRD's own drift problem
       reappears one layer down the moment someone installs. Needs pinned
       digests plus a `check_updates` call. The most interesting gap, because it
       is the original pain recursing.
    4. *Search quality from usage signal*, ranked above de-duplication: a skill
       nobody can find is worse than two findable similar ones.

12. **`git init`** plus coherent commits (persistence → core → adapters → tests →
    docs). No remote, nothing pushed — pushing is your call.

## Verification

- `pytest` — full suite; I will report actual output, including any failures.
- `alembic upgrade head` → `alembic downgrade base` → `upgrade head` on a scratch
  SQLite file, and an autogenerate diff that must come back empty.
- CLI walk-through of UC-01 → UC-04: `publish examples/release-note-draft`,
  `search "release notes"`, `get release-note-draft`, edit + re-publish,
  `history`.
- `install` into a temp dir then `diff -r` against `examples/release-note-draft`
  — NFR-Consistency demonstrated by hand, not only in a test.
- `test_mcp_end_to_end.py` exercises the assistant-mediated path against the real
  server process, not a mock.
- Optionally register the server in this session and drive it conversationally as
  Developer 2 would, if you want to see it live.

## Time budget (~4 h)

persistence + migrations ~1 h · core + service ~45 m · MCP + CLI ~1 h ·
tests ~45 m · docs ~45 m. That is tight against four hours; if it slips, the
first things to drop are the inline-publish form, the change summary in
`history`, and the autogenerate-diff test. Publish / discover / retrieve /
version, the portability seam, and the docs are not negotiable.
