# ADR-0001: Record architecture decisions

- Status: Accepted
- Date: 2026-12-07

## Context

The project is expected to grow from one teleoperated robot into a swarm.
Important choices about control boundaries, communication, and safety need to
remain understandable as the implementation evolves and contributors change.
A single architecture overview describes the current design, but does not
preserve the rationale or history behind decisions.

## Decision

Record significant architecture choices as numbered Markdown ADRs in
`docs/adr/`. Each record includes its status, date, context, decision,
alternatives considered, and consequences. Keep the ADR with the related code
change in the same pull request when practical.

Accepted ADRs are historical records and are not rewritten when a decision
changes. Add a new ADR and mark the earlier record as superseded.

## Alternatives considered

- Keep all decisions only in `docs/ARCHITECTURE.md`: this makes rationale and
  decision history difficult to maintain without obscuring the current design.
- Record decisions only in pull requests or issues: this scatters durable
  project rationale across discussions and makes it harder to find alongside
  the architecture.

## Consequences

- Contributors can understand both the current architecture and why it was
  chosen.
- New decisions require a small amount of documentation and a monotonically
  increasing sequence number.
- `docs/ARCHITECTURE.md` remains the current overview; ADRs provide the
  decision history.
