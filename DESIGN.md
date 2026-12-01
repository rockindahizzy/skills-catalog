# Design notes

These notes cover the decisions behind the build, what I'd build next and what
is still unverified. I built it with an AI coding assistant, from a plan I
reviewed before any code was written. The first plan, which I rejected, and the
one I approved are in [docs/](docs/).

Publishing, discovery through an assistant, retrieval and versioning all work on
a single machine. Sharing one catalog between two machines needs a database both
can reach, and I've only run SQLite, so that part is untested.

## The assistant reaches the catalog over MCP

MCP is what assistants already speak, and the server is a thin adapter over a
service layer that knows nothing about MCP, so the access path can change
without touching the catalog. The CLI is a second adapter over the same service,
mainly so a reviewer can try it without setting up an assistant.

```
cli.py   mcp_server.py        <- adapters
            \   /
          service.py          <- use cases, transaction boundary
         /     |     \
repository.py search.py manifest.py
```

A skill is a `SKILL.md` plus supporting files, which is the Agent Skill
convention assistants already use, so an installed skill works without
conversion.

## "Complete and unchanged" is checked

Every file is stored under its SHA-256 and every version carries a digest over
its files. Retrieval recomputes the digest and refuses to return content that
doesn't match, and `install` hashes the directory it wrote and compares again.
The original bytes of `SKILL.md` are stored as written, so frontmatter the
parser doesn't understand survives a round trip.

## Versions are never overwritten

Publishing an existing name always adds a version, except when the content is
identical to the latest, so a retried command doesn't pad the history. The PRD
asks for the change to be visible, and the history alone only lists which files
changed, which for a skill that is a single file says very little. A diff
between any two versions shows what changed inside the files, and it defaults to
the latest version against the one before it.

## Search matches words and leaves meaning to the assistant

Word matching can't tell that "outage" means "incident", and the usual answer is
embeddings, which would add a model dependency to something that has to run from
a short README. The caller is already a language model, so the tool description
asks it to send key words with likely synonyms, and when nothing matches in a
small catalog the reply says so and then lists every skill, labelled as not
being search results. One known weakness is that a single matching word in a
description counts as a hit, so "unit tests for the release pipeline" returns
the release notes skill.

## The database is swappable, because sharing needs it

SQLite is the default so that it runs on a reviewer's machine with nothing to
set up, but a SQLite file is only shared between people who can open the same
file, so a team catalog needs a database server. Every query goes through
SQLAlchemy and the schema is managed by Alembic, with the aim of making Postgres
a URL change. The cost was search quality, as I passed over SQLite's FTS5
because full-text search is different on every database. This is the largest
piece of work whose payoff I haven't shown, since nothing has been run against
Postgres.

## Checked with a real assistant

I ran the server under a headless Claude Code session (Sonnet 5.5) with only
this MCP server attached and a catalog of three skills, and asked each question
once the way Developer 2 would, without naming any tools.

| Developer 2 asked | What the assistant called | Outcome | Full exchange | Catalog call |
| --- | --- | --- | --- | --- |
| "is there a skill for writing release notes?" | `search_skills` | Found `release-note-draft` | 2.6 s | 26 ms |
| "get me the release-note-draft skill" | `get_skill` | Returned v2, summarised in its own words | 7.8 s | 25 ms |
| "do we have anything for writing up an outage?" | `search_skills`, adding "incident" and "postmortem" itself | Found `incident-postmortem` | 2.4 s | 27 ms |
| "is there a skill for translating docs into French?" | `search_skills` | Answered no, listed the three skills as non-matches | 3.5 s | 31 ms |
| "what changed in the release-note-draft skill recently? and show me the original version" | `list_skill_versions`, `diff_skill_versions`, then `get_skill` for v1 | Showed the one added line and the v1 text | 6.8 s | 18 to 37 ms |
| "install the release-note-draft skill into `<dir>`" | `install_skill` | `diff -r` against the published directory was clean | 3.3 s | 28 ms |

The full exchange runs from the question to the finished answer, and the catalog
call is the MCP round trip by itself, so nearly all of the wait is the model.
One run per question on one model is enough, I believe, to show the path works,
and too little to say how often an assistant picks the right tool. "Get me the
skill" came back as a summary in the assistant's own words, where an earlier run
of the same question returned the text as written, so `install_skill` is the
only route that guarantees an unchanged copy.

## Answering Q1: what I would build next

The next thing I would build is a deployed server, so that the catalog is truly
multi-user. Today each assistant starts its own server process on the
developer's machine and the only shared part is the database, which means a team
has to stand up Postgres and hand every developer a connection string, and I
haven't run that setup. I think the catalog should be one hosted service that
every assistant connects to by URL, so that joining it is a single line of
configuration.

Most of that work is in three places. The server needs an HTTP transport next to
stdio, and with it authentication, which the PRD defers but which I don't
believe a service reachable over a network can go without. The second is that
`install_skill` writes to the disk of whichever machine the server runs on, so a
hosted server would have to return the files and leave the writing to the
assistant, with another route for the large and binary files that `get_skill`
doesn't inline. The third is running on Postgres, which the code is written for
and which is still unproven.

After that I would build a way to tell whether a skill is actually succeeding
for the people who retrieve it, since today the catalog can hand over an exact
copy and has no record of whether it was ever used. The hard part, in my
opinion, is collecting that signal without it becoming annoying, and I think the
answer is to avoid asking the developer anything. Every search, retrieve and
install already passes through the catalog as a tool call, so logging them costs
nothing, and a hosted server makes that easier still, as every call arrives in
one place and authentication gives each one an identity. Two signals are useful
straight away: a search with no results shows a skill somebody wanted and
couldn't find, and a search with results and no retrieve afterwards suggests the
descriptions aren't doing their job.

What the catalog can't see is whether anyone keeps using a skill, as `install`
writes a copy to disk and the catalog never hears from that developer again. The
cheapest recurring touchpoint I can see is an update check, where the assistant
periodically asks whether its installed skills have newer versions. The catalog
learns who still has which version as a side effect, and the same call closes a
gap in the current build, which is that an installed copy starts drifting again
as soon as a new version is published.

Two smaller items follow from those: a way to withdraw a bad version, and a
record of who published each one, which authentication would mostly provide.

## Known gaps

The install, the 91 tests and the README quick start have been run in a fresh
virtual environment on Python 3.11, 3.12 and 3.14.

- Nothing has been run against Postgres, so sharing a catalog across machines is
  undemonstrated.
- The server speaks stdio and has to run on the developer's own machine, as
  `install_skill` writes to the disk of whichever machine the server runs on.
- The assistant check was six questions with one run each.
- There's no delete, no record of who published a skill, and search doesn't
  correct typos.
