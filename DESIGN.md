# Design notes

The PRD says it cares more about thinking than about how much got shipped, so
this is the reasoning, including the parts I decided against and the places the
result is weaker than I would like.

## What the problem actually is

The pain in the PRD is not "there is no registry". It is that **a skill's only
copy is on its author's machine, so every share is a hand-made copy that starts
drifting immediately.** Both halves matter: a central store fixes the first, and
only immutable versioning fixes the second. A design that nails publish and
retrieve but lets the latest version be overwritten in place would recreate the
original problem with extra steps.

That reading drove four decisions.

## 1. The assistant is an access path, not the system

PRD decision D1 makes an AI assistant the access path, and section 9 adds the
caveat that "if that isn't available, the access model changes". So MCP must be
an adapter, not an architecture.

```
cli.py   mcp_server.py        <- adapters: signatures, formatting, error text
            \   /
          service.py          <- the five use cases, the transaction boundary
         /     |     \
repository.py search.py manifest.py
            |
   models.py + migrations     <- schema, owned by Alembic
```

`service.py` is the whole product. `mcp_server.py` holds no logic — it is tool
signatures, error translation and text formatting, which is why the CLI could be
written in an hour without touching anything beneath it. The CLI is not a
convenience; it is the evidence that the layering holds, and a test asserts the
domain modules never import `mcp`.

**Rejected:** putting the catalog behind HTTP and having the assistant call it
over REST. It adds a service to run and secure for a system whose authentication
is explicitly out of scope, and MCP is what the assistants already speak.

## 2. Storage is swappable by construction

This started as the user's requirement — use SQLAlchemy "so we can change db
system if needed later" — and it turned out to shape more than the persistence
module.

- `models.py` is the single definition of the schema; Alembic owns evolution.
  `create_all` is used nowhere, including in tests, because two ways to create a
  schema is how the two drift apart. Tests run the same `upgrade head` a
  reviewer's first run does, the migration's `downgrade` is tested, and an
  autogenerate diff must come back empty — so adding a column and forgetting the
  migration fails CI rather than surfacing in production.
- Only portable types and constructs: no raw SQL anywhere above `db.py`, no
  dialect-specific DDL. A test greps for the tempting ones.
- `db.py` is the one module permitted to know which backend it is talking to.
  It has exactly one such branch — `PRAGMA foreign_keys=ON` for SQLite, which
  otherwise ignores foreign keys *silently*, so the referential integrity
  declared in the models would be enforced on Postgres and quietly not on the
  default backend. That asymmetry is precisely the class of bug a portability
  claim hides, so a test asserts the pragma stays behind its dialect guard.

**The consequence I did not expect:** full-text search had to go. SQLite's FTS5
was the obvious implementation and would have given better ranking today, but
full-text is where dialects diverge hardest — FTS5, Postgres `tsvector`, MySQL
`MATCH` — so adopting it would have made search the one thing blocking the swap.
Instead search sits behind a `SearchIndex` port with a dialect-free
implementation: SQL narrows candidates with case-insensitive `LIKE`, then
ranking happens in Python where it is readable and testable. An FTS5 or
`tsvector` index drops in behind the same interface when relevance starts
mattering more than portability. I think that is the right call for a catalog
that will hold tens of skills, and the wrong one at ten thousand.

## 3. "Complete and unchanged" is checkable, not asserted

NFR-Consistency promises "no silent loss or alteration" and gives the
measurement method as "publish then retrieve; compare against the original".
Rather than leave that to inspection:

- every file is stored content-addressed by SHA-256;
- every version carries a `content_digest` over its sorted `{path: sha}` set;
- retrieval recomputes the digest and **refuses** to return content that no
  longer matches what was recorded at publish time;
- `install` recomputes it a third time from the bytes as written to disk.

So comparing two skills is comparing two strings, and alteration is loud rather
than silent. A test corrupts a blob behind the catalog's back and asserts
retrieval fails.

One sub-decision worth calling out: **the manifest's raw bytes are stored as a
file like any other.** The `description` and `body` columns are a *projection*
for search, not the source of truth. Re-rendering `SKILL.md` from parsed fields
would have normalised formatting and silently dropped any frontmatter key this
version of the parser does not model — so a skill carrying, say,
`allowed-tools:` would come back subtly different from what was published. A
test pins that. It is also why the YAML subset I parse can stay deliberately
small: the parse validates and feeds search, and never has to round-trip.

## 4. Versions are immutable, and re-publishing is idempotent

Integer version per skill name, starting at 1. Publishing an existing name
inserts; nothing is ever updated in place.

Two judgment calls inside that:

- **Re-publishing byte-identical content returns the existing version** instead
  of creating a no-op one. A retried command or an idempotent CI step should not
  inflate a history a human has to read. But this compares against the *latest*
  version only — deliberately reverting to an older version's content is a real
  publishing event and does get a new number. A test pins both halves.
- **History reports what changed**, not just that something did: files added,
  changed and removed between consecutive versions, derived by comparing file
  digests. PRD Goal 2 asks for the change to be *visible*; retaining rows and
  calling it history would meet the letter of it and not the point.
- **Concurrent publishes retry instead of failing.** Version numbers are
  read-then-incremented, so two publishes of the same skill can compute the same
  next number. The unique constraint on `(skill_name, version)` is what makes
  that safe — the database rejects the loser rather than letting the history
  fork — and the loser then opens a fresh transaction, re-reads, and takes the
  next free number. Because the retry re-runs the identical-content check, two
  developers publishing the *same* bytes concurrently end with one version
  rather than two identical ones. Only sustained contention raises, as
  `PublishConflict`, and nothing is stored when it does.

  The residual: an attempt cannot tell a version conflict from any other
  constraint violation without parsing dialect-specific error text, which is
  exactly the kind of backend coupling the rest of the design avoids. So any
  database integrity error is retried. A genuine constraint bug would therefore
  be attempted five times before surfacing — wasteful, but it still surfaces,
  and it cannot silently succeed. Choosing a bounded waste over dialect-specific
  string matching is the trade I made; a test pins that behaviour.

## Deliberately not built

Beyond the PRD's own out-of-scope list (authentication, de-duplication):

- **No delete or unpublish.** An immutable store with a delete button is not
  immutable. Yanking is a Phase 2 item below, and it is a different feature
  from deletion.
- **No ownership or authorship.** Section 8 assumes a trusted set of
  developers. I note below why this is the first thing I would add.
- **Blobs live in the database**, not on a filesystem or object store, so the
  whole catalog is one movable file and the README stays short. That is right
  for this exercise and wrong once skills carry large binaries; the content
  addressing means moving blobs out later does not change the schema's shape.
- **Search does not stem, correct typos or know synonyms.** It answers the
  PRD's example query correctly and behaves identically on every backend.

One thing I did add unasked: **path validation at publish time.** Catalog
contents get written onto another developer's disk by `install`, so a supporting
file path containing `..` is a real hazard even with authentication deferred.
Rejecting it on the way in means it never enters the catalog, rather than
relying on every future reader to re-check; `install` re-checks anyway.

## Answering Q1: what matters most once the core loop works

The PRD leaves this open as a judgment call. Ranked, with reasoning:

1. **Provenance — who published this, and when.** The moment a skill is shared,
   the consumer's real question is "should I let this instruct my assistant?".
   Right now the catalog cannot answer who wrote anything. It is also the
   natural precursor to the authentication deferred in section 8: you cannot
   build permissions on top of a store with no notion of an author.
2. **Deprecation / yanking a version.** Retrieval defaults to latest, so one bad
   latest version silently poisons every consumer, and immutability means you
   cannot take it back. Versioning without a way to say "not that one" is a
   trap, and a deprecation flag is a much smaller change than it looks.
3. **Update propagation.** This is the most interesting gap, because it is the
   PRD's own problem recursing: `install` writes a *copy*, so the instant
   Developer 2 installs a skill, drift is back — their copy is pinned to v2
   forever and nothing tells them v3 exists. The catalog fixed sharing and left
   staying-in-sync untouched. The fix is a pinned digest in the installed
   directory plus a `check_updates` tool the assistant can call, which is also
   what makes the digest work in decision 3 pay off twice.
4. **Search quality, from usage signal.** Ranked above the de-duplication the
   PRD defers, because a skill nobody can find is worse than two similar skills
   both of which surface. "Which skills get retrieved after which queries" is
   the signal, and it only exists once the loop is in use.

## What I would do next, honestly

- **Actually run it on Postgres.** The portability is structural and
  test-enforced, but "no dialect-specific code" is an argument, not a passing
  test on a second backend. Parameterising the suite over two database URLs is
  maybe an hour, and until that is done the claim is one step short of proven.
- **Large-file handling.** `get_skill` inlines text files up to 20 KB and tells
  the assistant to use `install_skill` beyond that, which is a reasonable guard
  but not a real streaming story.
- **Richer manifest validation** — description length, frontmatter schema — once
  there is evidence about what developers actually get wrong.

## Scope and time

Kept to the ~4 hour box. The order was persistence and migrations, then the
domain core, then the two adapters, then tests, then these notes; search ranking
and the history change-summary were the places I would have cut first if it had
run long. The one thing I would not have cut is this file.
