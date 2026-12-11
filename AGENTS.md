# Agent instructions

## Branching strategy

- Treat `main` as the integration branch; do not make feature changes directly
  on it.
- Before starting work, inspect `git status` and the current branch. Preserve
  unrelated local changes; do not discard or hide them without permission.
- For each new, independent task, fetch the latest `main` and create the topic
  branch explicitly from `origin/main`:

  ```sh
  git fetch origin main
  git switch -c feat/<short-name> origin/main
  ```

- Use an appropriate prefix such as `feat/`, `fix/`, `docs/`, or `chore/`.
  Do not base a new, independent branch on whichever topic branch happens to
  be checked out. Only stack branches when the user explicitly requests it.
- For work that belongs to an existing PR, continue on that PR's branch rather
  than creating a separate branch from it.

## Before opening or updating a PR

- Fetch the latest `main`, confirm it is an ancestor of the topic branch, and
  inspect the commits and diff that the PR would include:

  ```sh
  git fetch origin main
  git merge-base --is-ancestor origin/main HEAD
  git log --oneline origin/main..HEAD
  git diff --stat origin/main...HEAD
  ```

- If the ancestry check fails, inspect the branch graph before changing
  history. Do not assume that matching file trees mean the branches share the
  same history. Prefer a normal merge of `origin/main` into an already
  published topic branch; do not rebase or force-push shared work without the
  user's explicit direction.
- Do not use an `ours` merge to hide duplicate or conflicting history. Resolve
  conflicts against the actual changes, then run the relevant tests before
  updating the PR.
