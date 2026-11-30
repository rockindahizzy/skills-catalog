---
name: release-note-draft
description: Draft release notes from a list of merged pull requests, grouped by change type, using the team's standard template.
---

# Release note draft

Use this skill when asked to turn merged pull requests into release notes.

## Steps

1. Collect the merged PRs for the release range. If the user has not said which
   range, ask for the two tags or the date window before writing anything.
2. Classify each PR into exactly one group: **Added**, **Changed**, **Fixed**,
   **Deprecated**, **Removed**, **Security**. If a PR fits two, pick the one a
   reader would most care about.
3. Rewrite each title as a user-visible outcome, not an implementation detail.
   "Bump lodash to 4.17.21" becomes "Fixed a prototype-pollution advisory in a
   dependency" — or is dropped if users cannot observe it at all.
4. Fill in `templates/release-note.md`. Leave a group out entirely rather than
   writing "none".
5. Put anything requiring action from the reader — migrations, config changes,
   breaking changes — at the top under **Upgrade notes**, before the groups.

## Rules

- One line per change, in the past tense, no trailing full stop.
- Never invent a PR number or an author; if a reference is missing, leave the
  placeholder and flag it.
- Keep the whole thing under 400 words. If it runs longer, the release was too
  big to describe — say so rather than padding.
