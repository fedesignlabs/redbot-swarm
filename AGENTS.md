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

## Documentation

Update the affected documentation in the same change as the code. Each topic
has one home; link to it from elsewhere instead of repeating the details.

| Topic | Document |
| --- | --- |
| Setup, build, flash and everyday commands | `README.md` |
| CI jobs, pipeline diagram and how to run the checks locally | `docs/CI.md` |
| Current system: components, responsibilities and data flow | `docs/ARCHITECTURE.md` |
| Target design, roadmap and UART packet formats | `docs/SYSTEM_DESIGN.md` |
| Pico controller tasks, queues, interrupts and motor stop behavior | `firmware/pico2_controller/README.md` |
| Pins, wiring and electrical safety | `docs/WIRING.md` |
| Zenoh messages, deployment and acceptance checks | `docs/BUS.md` |
| Motion task setup, limits and API | `docs/MOTION_TASKS.md` |
| Current requirements, how each is verified, and bench records | `docs/REQUIREMENTS.md` |
| Why a significant decision was made | `docs/adr/` |

- Describe what the code does now, and label planned behavior as planned.
- When behavior, a command, a pin or a name changes, search all Markdown files
  for the old version and fix or remove what is out of date.
- Add an ADR for decisions that affect the structure, interfaces or long-term
  direction. Follow `docs/adr/README.md`; do not rewrite accepted ADRs.
- Changes with no effect on documented behavior, such as internal refactors,
  need no documentation update. Do not add change logs or summary files.

## Requirements

Follow `docs/REQUIREMENTS.md` for the format, IDs and test tags.

- When a change adds or alters behavior that users, other components or safety
  depend on, add or update its requirement in the same change. Internal
  refactors, tooling and documentation changes need none.
- A bug fix needs a regression test where practical. Add a requirement only if
  the expected behavior is not already covered by one.
- Verify each requirement with a tagged automated test where practical. Use a
  bench procedure for behavior that depends on hardware.
- If something cannot be verified yet, record it as a `Gap` with the reason and
  mention it in the PR. For behavior that moves or stops the motors, get the
  user's agreement before leaving a gap.
- Never record a bench result that was not measured on hardware, and never
  describe a bench procedure as passed without a bench record.

## Before opening or updating a PR

- Confirm that the documentation matches the change, using the table above.
- Confirm that new or changed behavior has a requirement, and run
  `python tools/check_requirements.py`. The check cannot detect a missing
  requirement or judge whether a test is adequate.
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
