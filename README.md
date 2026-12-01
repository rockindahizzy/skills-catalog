# Skills Catalog

A shared catalog for reusable AI-assistant skills. Publish a skill once, and
anyone on the team can ask their AI assistant to find it and install an
identical copy. Publishing again creates a new version and keeps the history.

It runs as an MCP server, so the assistant searches, retrieves, installs and
publishes on request, and there is a CLI for doing the same by hand.

Design decisions, trade-offs and known gaps are in [DESIGN.md](DESIGN.md).

## Install

Requires Python 3.11+. The package is not on PyPI, so install it from a checkout
of this repository. Run the commands below from the repository root:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

This puts a `skills-catalog` command in `.venv/bin`, which is on your `PATH`
while the virtual environment is active.

The catalog is a database chosen by `SKILLS_CATALOG_DB_URL`, defaulting to a
SQLite file at `~/.skills-catalog/catalog.db`. Migrations run automatically on
first use, so there is nothing else to set up.

## Quick start

```bash
# Publish a skill
skills-catalog publish examples/release-note-draft

# Find it
skills-catalog search "writing release notes"

# Install it, ready to use
skills-catalog install release-note-draft ~/.claude/skills

# Edit it and publish again
echo "- Link the full changelog at the end." >> examples/release-note-draft/SKILL.md
skills-catalog publish examples/release-note-draft

# Both versions are kept
skills-catalog history release-note-draft
skills-catalog get release-note-draft --version 1

# See what changed between them
skills-catalog diff release-note-draft
```

Undo the example edit with `git checkout examples/release-note-draft/SKILL.md`.

## Use it from an AI assistant

Register the MCP server once. The assistant starts the server itself, without
your virtual environment active, so give it the full path to the command.

Claude Code, from the repository root:

```bash
claude mcp add --scope user skills-catalog -- "$(pwd)/.venv/bin/skills-catalog" serve
```

`--scope user` makes the catalog available in every project. Leave it out to
register it for the current project only.

Any MCP client, by config:

```json
{
  "mcpServers": {
    "skills-catalog": {
      "command": "/absolute/path/to/skills-catalog/.venv/bin/skills-catalog",
      "args": ["serve"],
      "env": { "SKILLS_CATALOG_DB_URL": "sqlite+pysqlite:////absolute/path/catalog.db" }
    }
  }
}
```

Then ask in plain language:

| You ask | The assistant calls |
| --- | --- |
| "Is there a skill for writing release notes?" | `search_skills` |
| "Do we have anything for writing up an outage?" | `search_skills`, adding synonyms such as "incident" and "postmortem" |
| "Install the release-note-draft skill" | `install_skill` |
| "What changed in release-note-draft recently?" | `list_skill_versions` and `diff_skill_versions` |
| "Publish the skill in ./my-skill" | `publish_skill` |

A search returns text for the assistant to relay:

```
1 skill(s) match 'release notes changelog':

- release-note-draft (v2) -- Draft release notes from a list of merged pull requests, grouped by change type, using the team's standard template.

Use get_skill to read one, or install_skill to write it to disk.
```

Search matches words, so the assistant is told to send key words with likely
synonyms. When nothing matches in a small catalog, the reply says so and lists
what is published, so the assistant can judge the descriptions itself.

### Tools

| Tool | Purpose |
| --- | --- |
| `search_skills` | Find skills matching a described need |
| `list_skills` | Everything in the catalog |
| `get_skill` | Read a skill; latest version unless one is named |
| `list_skill_versions` | Version history and which files changed |
| `diff_skill_versions` | What changed inside the files between two versions |
| `install_skill` | Write a skill to disk and verify it against the published digest |
| `publish_skill` | Publish a skill or a new version |

Use `install_skill` when you need the exact published files. `get_skill` hands
the text to the assistant, which may summarise it when it replies.

The server speaks stdio, so each assistant starts its own server process on the
developer's machine. A team shares a catalog by pointing every machine at the
same database (see [Using a different database](#using-a-different-database)).

## Skill format

A skill is a directory with a `SKILL.md` and any supporting files. This is the
Agent Skills layout, so an installed skill works from a skills directory as it
is:

```
release-note-draft/
  SKILL.md                  # frontmatter: name, description; body: instructions
  templates/release-note.md # optional supporting files, any depth
```

```markdown
---
name: release-note-draft
description: Draft release notes from a list of merged pull requests.
---

Group merged PRs by change type and fill in `templates/release-note.md`.
```

- `name` is a lowercase slug (letters, digits, hyphens).
- `name`, `description` and a non-empty body are required. A skill missing any
  of them is rejected with an explanation and nothing is stored.
- Other frontmatter keys are kept as written. Files are stored and returned
  byte for byte.

## Versions

- Versions are numbered per skill, starting at 1. Publishing an existing name
  adds a version and never overwrites one.
- Publishing content identical to the latest version creates nothing.
- `get` and `install` return the latest version unless `--version N` is given.
- `diff` shows what changed between two versions as a unified diff, by default
  the latest against the one before it.
- `install --overwrite` replaces an installed copy, removing files the new
  version no longer has.

## CLI

```
skills-catalog publish <dir>              publish a skill, or a new version
skills-catalog search <words...>          find skills matching a need
skills-catalog list                       list everything
skills-catalog get <name> [--version N]   print a skill
skills-catalog history <name>             version history with which files changed
skills-catalog diff <name> [--from N] [--to M]
                                          what changed between two versions
skills-catalog install <name> <dir>       write a skill to disk
skills-catalog serve                      run the MCP server on stdio
skills-catalog migrate                    apply migrations and exit
```

`--db-url` overrides `SKILLS_CATALOG_DB_URL` and goes before the command, as in
`skills-catalog --db-url <url> list`.

## Using a different database

All queries go through the SQLAlchemy ORM and the schema is managed by Alembic,
so another backend is a URL change:

```bash
export SKILLS_CATALOG_DB_URL="postgresql+psycopg://user:pass@localhost/skills"
pip install psycopg
skills-catalog migrate
```

Only SQLite is tested so far.

## Development

```bash
pytest
```

The suite runs against a temporary SQLite database per test, and
`tests/test_mcp_end_to_end.py` starts the real server as a subprocess and talks
to it over MCP.

```
src/skills_catalog/
  service.py      use cases; the only class the adapters call
  mcp_server.py   MCP adapter
  cli.py          command-line adapter
  manifest.py     SKILL.md parsing and validation
  search.py       word-matching search
  repository.py   queries
  models.py       schema, applied by migrations/
```
