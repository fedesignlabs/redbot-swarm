# ADR-0017: Track requirements in the repository with test tags

- Status: Accepted
- Date: 2026-12-26

## Context

Requirements were spread across the vision, system design, ADRs and guides,
often mixed with planned behavior. They had no identifiers, so it was not
possible to tell which were tested, needed a bench check, or had no
verification. This matters most for the behavior that stops the motors.

## Decision

- Keep current requirements in [REQUIREMENTS.md](../REQUIREMENTS.md), each with a
  permanent ID, a status and its verification.
- Link automated tests with a `Verifies: <ID>` comment directly above the test.
- State missing verification as an explicit gap instead of leaving it out.
- Check the links in CI with `tools/check_requirements.py`.
- Record hardware runs in the same document.

## Alternatives considered

- Use a requirements management tool: rejected because it adds a separate
  system to maintain for a small project.
- List test names in the requirements table: rejected because the names would
  be duplicated and go out of date when tests are renamed.
- Use test framework markers: rejected because the project uses `unittest` and
  C tests, which have no common marker mechanism.

## Consequences

- Untested requirements are visible, and broken links fail CI.
- Changes to required behavior must update the requirement and its tags.
- The check cannot judge whether a test is adequate, or whether a bench
  procedure has been run. Both still need review.
- The initial list is not complete and must grow as features are added.
