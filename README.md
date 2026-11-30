# Skills Catalog

A shared catalog for reusable AI-assistant skills. Developer 1 publishes a skill
once; Developer 2 asks their AI assistant, which discovers and retrieves the
identical skill. Re-publishing creates a new version and keeps the history.

No file handoff, no repo cloning, no divergent copies.

See [DESIGN.md](DESIGN.md) for the reasoning behind the design, the trade-offs,
and what I would build next.

## Install

Requires Python 3.11+.

```bash
pip install -e ".[dev]"
```

The catalog is a database chosen by `SKILLS_CATALOG_DB_URL`, defaulting to
`~/.skills-catalog/catalog.db` (SQLite). Migrations run automatically on first
use, so there is nothing else to set up.

## 60-second demo

```bash
# Developer 1 publishes a skill
skills-catalog publish examples/release-note-draft

# Developer 2 looks for one
skills-catalog search "is there a skill for writing release notes?"

# ...and retrieves it, ready to use
skills-catalog install release-note-draft ~/.claude/skills

# Developer 1 edits it and publishes again
echo "- Link the full changelog at the end." >> examples/release-note-draft/SKILL.md
skills-catalog publish examples/release-note-draft

# Nothing was overwritten
skills-catalog history release-note-draft
skills-catalog get release-note-draft --version 1
```

Undo the demo edit with `git checkout examples/release-note-draft/SKILL.md`.

## Use it from an AI assistant

This is the access path the product is actually about. The catalog is an MCP
server; register it once and the assistant can search, retrieve, install and
publish on request.

Claude Code:

```bash
claude mcp add skills-catalog -- skills-catalog serve
```

Any MCP client, by config:

```json
{
  "mcpServers": {
    "skills-catalog": {
      "command": "skills-catalog",
      "args": ["serve"],
      "env": { "SKILLS_CATALOG_DB_URL": "sqlite+pysqlite:////absolute/path/catalog.db" }
    }
  }
}
```

Then, in conversation:

> **Developer 2:** is there a skill for writing release notes?
> **Assistant:** *(search_skills)* Yes — `release-note-draft` (v2): Draft release
> notes from a list of merged pull requests...
>
> **Developer 2:** get me that one
> **Assistant:** *(install_skill)* Installed release-note-draft v2 to
> `~/.claude/skills/release-note-draft`, verified against the published digest.

### Tools

| Tool | Purpose |
| --- | --- |
| `search_skills` | Find skills matching a described need |
| `list_skills` | Everything in the catalog |
| `get_skill` | Read a skill; latest version unless one is named |
| `list_skill_versions` | Version history and what changed |
| `install_skill` | Write a skill to disk, ready to use |
| `publish_skill` | Publish a skill or a new version |

## Skill format

A skill is a `SKILL.md` plus any supporting files — the Agent Skill convention
assistants already use, so a retrieved skill drops straight into a skills
directory:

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

`name`, `description` and a non-empty body are required; a skill missing any of
them is rejected with an explanation and nothing is stored.

## CLI

```
skills-catalog publish <dir>              publish a skill, or a new version
skills-catalog search <words...>          find skills matching a need
skills-catalog list                       list everything
skills-catalog get <name> [--version N]   print a skill
skills-catalog history <name>             version history with what changed
skills-catalog install <name> <dir>       write a skill to disk
skills-catalog serve                      run the MCP server on stdio
skills-catalog migrate                    apply migrations and exit
```

## Tests

```bash
pytest
```

62 tests. Each `test_frNN_*.py` module maps to one functional requirement, and
each test is named after the acceptance criterion it covers.
`test_mcp_end_to_end.py` launches the real server as a subprocess and speaks MCP
to it, so the assistant-mediated path is tested rather than assumed.

## Using a different database

Every query goes through the SQLAlchemy ORM and the schema is owned by Alembic,
so switching backends is a URL change:

```bash
export SKILLS_CATALOG_DB_URL="postgresql+psycopg://user:pass@localhost/skills"
pip install psycopg
skills-catalog migrate
```

Postgres is untested here — see DESIGN.md, "What I would do next".
