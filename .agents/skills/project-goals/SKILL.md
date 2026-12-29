---
name: project-goals
description: How Werco ERP-MES measures success overall and for each major subsystem. Read when judging whether a change helps the shop, quality record, quote, or release.
---

# Project goals

Success is a shop that can run, stop, and prove a job, with records an AS9100 auditor can trust. Tenant isolation, audit, RBAC, and traceability are correctness, not features.

## Overall

- A planner can find the job, the assembly, and the late or stale work without tribal ids.
- An operator can run, count, hold, and page without extra jargon or trapped screens.
- Quality and quote numbers stay honest: invalid, unknown, or uncalibrated never look finished.
- A merge to `main` is not done until required checks are green.

## Shop floor / kiosk

- One HOLD / NEED HELP path; page reaches the always-notify list. (#500, #503)
- Record pieces without a confirmation trap; full good count finishes; scrap does not. (#493)

## Laser nests and assemblies

- Every laser-cutting WO stays identifiable as Laser Nest. (#505)
- Untagged nests are findable; a tag is a top-level main assembly, one per laser WO. (#496, #501, #502)

## Work orders

- Parent assembly is picked, not typed. (#504)
- Stale drafts and late-risk jobs are visible and actionable in one cockpit. (#499)

## Quality / AS9100

- Capability verdicts only on a valid study. (#506, #507)
- FPY can show hidden-factory rework hours and scrap-reason coverage. (#508)

## Quoting

- Unknown stays unknown; uncalibrated stays labeled; L3 blocks cloud AI. (#509, #510)
- Nesting results are independently validated; due dates use real load. (#511, #512)
- Completed jobs accumulate estimate-vs-actual variance without mutating rates. (#508)

## Data / ops

- Labor AI stays in-app. (#497)
- Auth cache cannot restore a stale identity. (#498)
- Required checks stay named when CI is sharded. (#495)
