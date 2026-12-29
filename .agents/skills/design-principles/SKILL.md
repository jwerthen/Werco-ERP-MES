---
name: design-principles
description: Durable Werco ERP-MES decision rules. Read when choosing UX, shop-floor, laser-nest, work-order, quality, quoting, data, or deploy behavior.
---

# Design principles

Read this file fresh. Prefer a mechanical check (test, type, lint, CI) over adding prose here.

## Shop floor / kiosk

1. **One HOLD / NEED HELP control on operator and crew kiosks.** Separate HOLD and ANDON buttons confused operators. (#503)
2. **A page still raises Andon and always-notifies Jon Werthen Jr.** Floor calls must reach him even when he is already in the audience. (#500, #503)
3. **Crew station records pieces in one viewport flow; full good count finishes the step; scrap does not.** Confirmation banners trapped operators on LAS-01. (#493)

## Laser nests and assemblies

4. **A laser-cutting work order stays labeled Laser Nest after an assembly is tagged.** Assembly labels replaced the old Nest package fallback. (#505)
5. **Nest assembly pickers offer top-level main assemblies only; the API refuses a sub-assembly tag.** A nest belongs to the main assembly, not a part that makes it up. (#502)
6. **One assembly per laser nest work order; set, change, or clear stamps every live nest on that job.** Planners work by job, not by nest row. (#501)
7. **Nest list and detail reads show stored assembly identity and never parse a PDF.** List and kiosk reads must stay cheap and deterministic. (#494)

## Work orders

8. **Link a parent assembly from a searchable picker; never ask for a typed numeric id.** Planners cannot type internal ids for jobs such as WO-20261208-082. (#504)
9. **Stale drafts and late-risk jobs are triaged in Flow Cockpit with the existing release, cancel, and archive verbs.** Those jobs were scattered across drafts, due dates, and scheduling. (#499)

## Quality / AS9100 traceability

10. **A capability tile never reads Capable when `study_valid` is false.** Cpk ≥ 1.33 on an unstable or tiny sample is a false quality signal. (#506, #507)
11. **Quote handoff refuses package-identity drift even when totals match.** The same numbers can hide a different file package. (#506)
12. **L3 export cues block cloud AI on the RFQ.** Controlled technical data must not go to a cloud model. (#510)

## Data integrity

13. **Unknown quote cost buckets stay unknown and block approval.** An incomplete RFQ must not look finished. (#509)
14. **Starter rates stay labeled uncalibrated guardrails until shop-reviewed.** Defaults are not Werco shop data. (#509)
15. **Labor AI alerts stay in-app and never email.** Labor AI mail was unwanted noise. (#497)
16. **The auth cache never stores password, PIN, or badge hashes; a Redis miss loads the live row.** A cache must not weaken identity. (#498)

## UX

17. **Long work-order and part labels stay fully readable in pickers.** Clipped numbers such as M3-100S-90S-36PF-B-HSG cannot be chosen safely. (#502, #504)
19. **Every UI/UX change ships with before and after screenshots in the PR.** Jon reviews visual changes from screenshots. (Jon standing rule 2026-12-17; `docs/CLOUD_AGENTS.md`; #499–#505)

## Ops / deploy

18. **Required CI check names stay stable when the suite is sharded.** Branch protection keys off those names. (#495)
20. **Production deploys only an exact-SHA, green `main`, and superseded releases are skipped.** What is live must be exactly what passed CI. (#204, `ebbe7fb0`, `ci-cd.yml`)
