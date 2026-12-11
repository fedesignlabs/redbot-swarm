# Copilot instructions

Follow the repository-wide guidance in [`AGENTS.md`](../AGENTS.md).

## Branching

- For a new, independent task, create a branch from the latest `origin/main`,
  not from the currently checked-out topic branch:

  ```sh
  git fetch origin main
  git switch -c feat/<short-name> origin/main
  ```

- Continue work for an existing PR on that PR's branch. Do not create a
  stacked branch unless the user asks for one.
- Before opening or updating a PR, verify
  `git merge-base --is-ancestor origin/main HEAD` and inspect
  `git log --oneline origin/main..HEAD` plus
  `git diff --stat origin/main...HEAD`.
- If the ancestry check fails, inspect the commit graph and integrate current
  `origin/main` carefully. Do not paper over history with an `ours` merge,
  rewrite a published branch, or force-push without explicit user direction.
