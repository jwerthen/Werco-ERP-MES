# Labor AI

Labor AI learns how long work takes from the shop's own labor history and uses what it learned to:

- **remind operators** on the floor screens about clocks they probably forgot (`/kiosk`, the crew
  station, Time Clock `/shop-floor`, Check In `/shop-floor/operations`);
- **tell supervisors** in-app (and by email where the catalog default says so) when clocks are still
  open after a shift ends;
- **suggest** a clock-out for a forgotten clock in Labor Review, and judge each unapproved entry;
- **approve** plausible labor and **close** forgotten clocks on its own, once an Admin turns that on;
- **fill blank** setup / run estimates on operations that are not complete.

It is a **deterministic statistical learner, not a language model.** It makes no `run_llm_task`
call, adds no prompt, sends nothing to Anthropic and works with the company's AI egress
(`Company.allow_ai_egress`) **off**. Every guess carries a sample count and an uncertainty, and every
explanation is templated text built from the evidence. No explanation ever contains a person's name.

Owner rulings of 2026-12-05 set the design:

1. **Hybrid autonomy.** Labor AI approves entries that match what it has learned (or are plainly
   plausible) and closes forgotten clocks when it is confident. Anything unusual waits for a person,
   with a suggested fix. Every automatic change is audit-logged as Labor AI and can be undone. This
   **amends owner ruling 3 (2026-11-05) for labor only**: the `AIActionApplier` single door, the
   `AIRecommendation` no-auto-tier rule and the Accept & apply allowlist are untouched (see
   [AI_ALWAYS_ON.md](AI_ALWAYS_ON.md#design-posture)).
2. **Reminders go to screens and supervisors.** No SMS: none of the three new catalog events is
   SMS-eligible.
3. **Estimates fill blanks only.** A learned estimate never overwrites a value a person entered, and
   any later edit by a person makes the estimate theirs for good.

Owner ruling of **2026-12-07**: *overlapping clocks are not an issue and are never on their own a
reason to need a person.* Operators routinely hold several clocks open at once — several laser
nests on one laser, a fitter on four fit-up jobs — so:

- an overlap or a concurrent batch no longer sends an entry to a person: the closed-entry reasons
  `overlap` and `concurrent_batch` are no longer emitted (they stay in the vocabulary so older
  ledger rows still read), and an open clock in a batch is judged like any other open clock. The
  one exception is opt-in: on a work center an **Admin listed as single-job** (none by default), a
  later clock-in on that same machine is a handoff, so a closed clock that ran past it gets
  `overlap_same_machine` with a one-click correction to that clock-in rather than being approved at
  a length the shop's own setting gives to the next job;
- an overlapping entry is checked against what it learned on the **same basis the learner uses** —
  its share of the time, not its wall-clock length ([Approving labor](#approving-labor));
- **no work center is single-job by default**; only an Admin's explicit list makes one
  ([Single-job work centers](#single-job-work-centers));
- the learner learns from overlapping and batched entries, laser nests included
  ([What it learns, and from what](#what-it-learns-and-from-what)).

Every other reason a person is needed is unchanged: a reviewer's own labor, Labor AI's own closes, a
revoked approval, a deleted work order, a long entry, conflicting evidence, a **Still working**
answer and the backlog guard.

Two further owner rulings of **2026-12-07** (learner version `labor-learner-3`):

- **A. A laser nest is learned from its own history, not from its sheet size.** Two nests on the
  same sheet can differ ten-fold in cut time, so a nest is judged (approve, "above usual", the
  learned clock length of an open clock) **only** against its own key — the CNC program or nest file
  at that laser — and never pulled toward a sheet average. Per-sheet time is the nest's total
  machine time ÷ the sheets it cut, and expected time is linear in sheets
  ([Per-nest keys and per-sheet math](#per-nest-keys-and-per-sheet-math)). A nest that has never run
  has no learned check (it falls to the rules-only check); its sheet size at that laser is used
  **only** to fill a blank estimate for scheduling, and the estimate says so.
- **B. Work recorded after the fact is found automatically and never feeds an average.** When
  someone forgot to run the ERP and taps the sheets in afterwards ("4 sheets in 0 min"), Labor AI
  detects it on read — no person marks it — approves it by the rules when its own operator closed
  it, and leaves its operation out of every learned rate, the cycle-time learner and the delivery
  prediction ([Backfill detection](#backfill-detection)).

The 2026-12-07 overlap ruling (C) stands: overlaps never on their own need the owner.

Code: `backend/app/services/labor_*.py` (`labor_ai_*`, `labor_stats`, `labor_samples`,
`labor_shift`, `labor_standards_service`, `labor_estimate_fill_service`), `clock_prompt_service.py`,
`jobs/labor_ai_jobs.py`, the router `api/endpoints/labor_ai.py`, migration `137_labor_ai`. API
contract: [API.md → Labor AI](API.md#labor-ai). Roles and credentials:
[RBAC_PERMISSIONS.md → Labor AI](RBAC_PERMISSIONS.md#labor-ai).

---

## What it learns, and from what

**Every operation type**, not just laser nests. A sample is one **completed** operation of a
non-cancelled, non-deleted work order finished in the last 365 days, together with its labor time
entries (setup / run / rework / inspection). The rate it learns is hours per unit, where units are
the operation's own `quantity_complete + quantity_scrapped` (a scrapped unit still took time).

Each sample is filed under a **key**, from most to least specific. An operation is "laser" when a
laser nest backs it.

| Operation | Key chain (first key with enough history wins) | Hours basis |
|---|---|---|
| Laser nest | **CNC program at one laser** (`laser_program`), or the nest **file** at one laser when there is no program number (`laser_file`; synthetic `nest-p001` split names and run-count tokens such as `x4` / `qty 4` are ignored) → **sheet + work center** (`laser_sheet_wc`: material, thickness, sheet size at one laser) → **laser work center** (`laser_wc`, per sheet, any material). Only the nest's own key ever **judges** it; the sheet row may **fill a blank estimate** (n ≥ 3), `laser_wc` never does (ruling A) | Machine time: the job's time at the machine, counted once however many people worked it, shared with the other jobs held open at that machine at the same time **in proportion to each job's expected machine time** — sheets booked × that nest's own learned minutes per sheet — when every job open then has its own history; by the sheets each booked per hour when none of them has; evenly otherwise (one with history beside one without, or one that booked nothing). An entry recorded after the fact takes no share |
| Every other operation | **part + operation + work center** (`part_op_wc`) → **part + operation** (`part_op`) | Person time: each person's run time, split evenly across any jobs they held open at once, so crew size and concurrency do not distort it |
| Any work center | **work center** (`work_center`) | Not a rate. Typical **clock length** (median and 90th percentile of entry hours) — used only as a fallback for "longer than usual" and for the rules-only approval check |

Every laser key carries the **work center**, so the same program on two lasers is two keys (their
speeds differ). Thickness in a key is normalized to the thousandth of an inch, so `3/16`, `0.1875`
and `0.188` are one key (gauges stay as written, `10 GA` → `10ga`); an explicit inch mark is one
spelling, so `3/16"`, `3/16 in` and `0.1875"` are one key (`0.188"`) — but it is never assumed, so
`0.188"` and a bare `0.188` stay two keys. The nest file name has its run-count tokens stripped, so
`PANEL-A x4.nc` and `PANEL-A.nc` are one nest; only a whole token counts (`PANELqty5` is left
alone, as the CNC-file parser leaves it) and `Sheet N` is kept (`JOB-A Sheet 1` and `JOB-A Sheet 2`
are usually two nests). Known merge risk: `BRKT RUN 2` and `BRKT RUN 3` are one key, because
`run N` is how the parser reads a run count. The key text is
`cnc=…|mat=…|th=…|sheet=…|wc=<id>` and the label reads `CNC 1234 · 304 SS · 0.25 · 144x60 on
Laser North`.

The operation part of a key is the digits of `operation_number`; when there are none, or when two
operations of one work order share them (`10A` / `10B`), it is `seq:<sequence>:<name>`. Part keys
never borrow from work-center numbers. An operation with no part and no nest gets no rate key.

**What it refuses to learn from.** A whole operation is dropped (not just the bad entry — dropping
one entry would leave the rest covering every unit and bias the rate low) when any of its entries is:
a paper back-entry or import; still open; closed by Labor AI from an estimate; corrected by a
supervisor (except a correction to the same person's next clock-in at a single-job machine); closed
by someone else's completion or hold when the person had evidently moved on or the entry is
unusually long; or implausibly long (over the Labor Review long-entry limit, or more than 2 h past
its shift end). Overlapping another clock is **not** a reason (owner ruling 2026-12-07). It is also
dropped with no quantity, no run entry, under
a minute of run time, a desk completion whose labor covers under half the units, or run time split
more than 80/20 across work centers. Two rejections are new with rulings A and B:
`backfill_detected` (any entry on the operation was recorded after the fact —
[Backfill detection](#backfill-detection)) and, on a laser nest, `untimed_sheets` (its timed
entries booked under 90% of the sheets it cut, so dividing the timed hours by every sheet would
understate the per-sheet rate). A `source = backfill` / `import` entry is still never learned from.
Backfilled entries are also left out of the work center's clock-length statistics and take no share
of a real clock they overlap. `GET /labor-ai/settings` → `state.last_learn_summary` reports every
rejection by reason.

A **concurrent batch** is one person's entries at one work center on two or more operations whose
clock-ins chain within 5 minutes of each other **and** whose intervals actually overlap (each entry
starts while an earlier one is still open). Clock-ins alone are not enough: a one-minute clock on the
wrong job followed by the right one is a correction, not a batch. A batch is **learned** (owner
ruling 2026-12-07; it used to be rejected), **per operation**: every nest in a laser batch learns
its own nest key on its share of the machine time (ruling A — a batch is no longer pooled into one
sheet-level sample), and every operation of a part batch learns on its split time.

**Training labels.** A Labor AI close or a person's correction is an estimate and never trains a
rate, so accepting a suggestion cannot teach Labor AI its own guess. The one exception is a close or
correction to the next clock-in on the same single-job machine — the same rule the learner applies
when it truncates a handoff itself.

## The statistics, in plain words

- Rates are compared on a log scale (a job that took twice as long is as far off as one that took
  half). With five or more samples, outliers beyond three robust spreads are trimmed first.
- **Small samples are pessimistic about contamination**: with two or three samples that disagree by
  more than 2×, the centre is the smaller value(s), because a forgotten clock, lunch or an
  interruption only ever adds time; the key is marked `inconsistent`.
- **Shrinkage (part keys only).** A part key with few samples is pulled toward its parent (a
  part-op-work-center toward its part-op), by an amount learned from the shop's own spread once
  enough keys exist. The parent is recomputed without the child's own samples. **A nest key is
  never shrunk** (ruling A): its centre is the robust median of its own jobs' per-sheet rates.
- **Usual range** is a 90% predictive band around the shrunk rate. It is wide at one sample
  (about ×0.5 to ×2) and narrows with history.
- **Size scaling (part keys only).** Expected hours grow with quantity on a learned log–log slope,
  clamped to 0.25×–4× the typical job, so a run of 3 pieces is not judged by a run of 30. Laser keys
  are **linear** in sheets (slope fixed at 1, never fitted) — see below.
- **Setup** is learned separately (median, 10th and 90th percentiles) and used only once two jobs
  had a setup entry. When an entry is judged, learned setup is counted only for the operation's
  **first** entry (over all its entries, however long ago the first one was); a later entry on the
  same operation is judged on run time alone.
- When an entry being judged is itself one of a key's samples, it is left out of that key first
  (leave-one-out), so an entry never vouches for itself.
- **Gates are sample counts, not a blended confidence.** Filling an estimate needs, for example,
  two jobs on the exact key (or one with a parent of three); a learned approval needs three jobs on
  the exact key or its parent. The `confidence` figure shown in the UI is display only; no rule
  uses it.

## Per-nest keys and per-sheet math

A nest key's rate is hours per sheet: for each job, the nest's machine time (its share, as above)
÷ the sheets it cut (good + scrap), and the key's centre is the median of those per-job rates.
Expected time for a run is that rate × sheets — linear, with no size slope and no clamp, because
every sheet of one nest is the same cut. The usual range is the same 90% band, around the nest's
own rate. Each key also stores **pooled totals** (every kept job's hours, sheets and job count),
served by `GET /labor-ai/standards` as `hours_total` / `units_total` / `totals_jobs` and
`pooled_hours_per_unit`.

Worked example — CNC 1234 on Laser North has three clean jobs:

| Job | Machine time | Sheets | Per sheet |
|---|---|---|---|
| 1 | 1.0 h | 2 | 0.50 h |
| 2 | 1.2 h | 2 | 0.60 h |
| 3 | 0.9 h | 2 | 0.45 h |

The learned rate is the median, **0.50 h/sheet (30 min)**; the pooled figure is 3.1 h ÷ 6 sheets =
0.517 h/sheet. A 20-sheet run of the same nest is expected to take 0.50 × 20 = **10 h**; a 4-sheet
entry of 2.2 h (0.55 h/sheet) is inside the usual range and approvable, and the explanation reads
"… CNC 1234 … usually runs 30 min/sheet (3 jobs, 6 sheets)". Two nests held open at once on one laser
for the same hour share it by the machine time each needed, so neither nest is dragged onto the
other's rate: CNC 1234 (30 min/sheet) cutting 1 sheet beside CNC 5678 (3 min/sheet) cutting 10
gets 30 min of the hour, and so does CNC 5678 — splitting by sheets alone would have given CNC 1234
5 min and called it "quicker than usual". The rates are the previous learn's (leave-one-out, so a
job never weights itself); two never-run nests split by sheets booked, and a nest with history
beside one without splits evenly. Whatever the split, an overlap is never by itself a reason for a
person to look: the **low** side ("quicker than usual", the low veto) is judged on the entry's own
unshared clock time, and only the high side on its share (which is never more than its own
time).

A nest that has never run has no key of its own, so it gets **no learned check** (approval falls to
the rules-only check, and an open clock gets no learned duration). Its estimate may be filled from
its sheet size at that laser ([Estimate fill](#estimate-fill)). A learn must run after deploying
`labor-learner-3` before any nest key (now carrying the work center) exists.

**Labor Review → Learned times** opens on laser nests (`key_group=nest`; the **Show** picker switches
to laser sheets & machines, part operations, work center clock length, or everything, kept in the URL
as `std_group`, and picking a **Kind** pins its own group). Each row shows the work center, jobs,
**Typical** (the median per-sheet rate, e.g. 30 min/sheet), **Pooled** (Σ hours ÷ Σ sheets, with the
division as its hover / screen-reader text), **Total** sheets, **Total hours**, the usual range and
the **Last run** in Central time. **Export page** writes the visible page through the shared CSV
serializer.

## Backfill detection

"Backfill" here is labor recorded **after** the work — someone forgot to run the ERP and taps the
sheets in afterwards. It is derived on every read, never stored, never marked by a person, and
`TimeEntry.source` is neither read nor rewritten for it. Only a **closed** labor entry that booked
pieces or sheets can be backfill; the first signal that matches names it:

| Signal | Rule |
|---|---|
| `laser_instant` | A laser nest entry under **2 minutes** of clock time **and** under **1 minute per sheet** |
| `far_below_learned` | Hours per unit under **10%** of the low edge of the learned band for that exact work (needs learned history; any operation) |
| `quick_chain` | One of **3 or more** quick entries (each under 2 min, pieces booked) by one person on **3 or more different operations**, clock-ins at most **10 minutes** apart |

A non-laser entry is **never** backfill on its duration alone — a 30-second deburr of one piece is
real work.

Where it is honoured:

- **Learner:** an operation with any backfilled entry is rejected (`backfill_detected`); backfilled
  entries are left out of clock-length statistics and of every overlap share.
- **Approval:** a backfilled entry its own operator closed (or closed by their own completion) is
  ready to approve by the rules with reason `backfill_detected`, confidence 0.5 and evidence
  `backfill_signal`, after the usual approve delay — no learned band, veto or overlap check applies,
  because its clock time is not real. One someone else closed needs a person
  (`not_operator_closed`). The explanation reads "Recorded after the work (4 sheets in 0 min);
  approvable by the rules, not used for learning." **Only a quick entry** (under 2 minutes of clock)
  takes this path. A longer entry flagged `far_below_learned` (14 h with 5,000 pieces, or 3 h with
  500 where 50 h was expected) is real clock time with a suspicious count: it stays out of learning,
  but every normal rule still applies — the long-entry rule (`long_entry`), the veto
  (`outside_history`), the listed single-job handoff — and it never carries the Backfill badge.
- **Labor Review:** each row carries `backfill_detected` and `backfill_signal` (the
  **Backfill** badge — neutral, in the Flags column, with the description "Recorded after the work —
  not used for learning" plus the signal's reason read to a screen reader; a CSV export adds a
  **Backfill** column beside **Flags**; like the informational flags it does not tint the row). This is separate from the older `backfill` review flag, which marks a
  `source = backfill` / `import` entry; that flag is now informational like `overlap` and is not
  counted by `flagged_only`.
- **Cycle-time learner and delivery prediction:** operations holding a backfilled entry are left out
  of their actual-vs-estimate ratios.

What it never catches: a single quick non-laser entry; a laser entry of 2 minutes or more, or of
1 minute per sheet or more, when the nest has no learned history; a real clock that was simply left
running over several jobs and closed at once; and anything whose time was invented plausibly. The
cycle-time learner, the delivery prediction and Labor Review rows for already-approved entries apply
only the `laser_instant` and `quick_chain` signals (the relative one needs the learned standards,
which only the learner and the assessment hold) — so a row badged **Backfill** for
`far_below_learned` while pending loses the badge once it is approved, while `laser_instant` and
`quick_chain` rows keep theirs. The cycle-time learner and the delivery prediction pass the
backfilled operations of the last 90 days to the database as one `NOT IN` list; it grows with how
often backfill happens and is a candidate for an anti-join if it ever gets large.

## The two automatic verbs, and what Labor AI never does

Labor AI has exactly **two** automatic writes, and each goes through the **same single writer** a
person uses:

| Verb | Writer | Stamped |
|---|---|---|
| Close a forgotten open clock | `labor_review_service.apply_clock_out` (the Labor Review set-clock-out body) | `time_entries.clock_out_source = 'labor_ai'` |
| Approve a closed entry | `labor_review_service.apply_time_entry_approval` (the approve / unapprove body) | `approval_source = 'labor_ai'`, `approved_by` NULL (shown as "Labor AI") |

The system actor is `LaborActor.labor_ai()`; audit rows are written by `LaborAiAudit` with `user_id`
NULL and `extra_data = {actor: "labor_ai", labor_ai_version, trigger, triggered_by_user_id,
decision_id}`. A close's row also carries its `anchor` and `confidence`, and the entry's
`operator_stopped_confirmed_at` when the operator had answered **I already stopped** (read under the
lock), so the authority for an `operator_stopped` close is on the audit record. The close and approve
audit rows are **required** (nothing is saved when they cannot be written). The work order's
soft-delete flag is re-checked under the lock (a soft delete bumps no time-entry `version`): a close
of an entry whose work order was deleted in the meantime is refused **409** and left to a person.
Labor AI never constructs an `AIActionApplier` and shares no code with it
(`tests/test_ai_apply_single_door.py` greps for it).

Labor AI **never**:

- edits pieces, scrap, notes, entry type or source;
- changes the times of a closed entry (a correction is always a person's);
- touches an approved entry;
- re-approves an entry a person unapproved (`approval_source = 'revoked'`, or an unapprove audit row
  from before migration 137);
- closes or corrects an entry a person closed or corrected;
- approves **its own closes** — those always wait for a person (bulk approve makes it one click);
- approves the labor of anyone who can review labor (Admin, Manager, Supervisor, Quality, a platform
  admin or superuser) — segregation of duties;
- acts on a soft-deleted work order, a break or downtime entry, a paper back-entry or import, or a
  clock the operator said they are still working on;
- acts on a clock that was already due before automatic closing was turned on (backlog guard,
  below).

**Never twice.** Each automatic action inserts a `labor_ai_decisions` row under the row locks, and
the unique key `(company_id, time_entry_id, action, mode)` makes a repeat impossible. Labor AI takes
its locks with `SKIP LOCKED`: when a person is editing the same entry, the person wins and Labor AI
skips it until the next sweep. Lock order is settings (share) → operation → work order → entry →
decision → job cost → audit, the same order a person's correction takes.

## Single-job work centers

A **single-job** work center runs one job at a time, so clocking in to the next job there means the
previous one ended. Only on these does Labor AI treat "the same person clocked in to another job on
this machine" as hard evidence of when the earlier clock ended, or as an upper bound on it. **The
default is none** (owner ruling 2026-12-07; until then it was every active laser work center):
operators routinely run several jobs at once on any machine, lasers included. An Admin can list
work centers with a checkbox list in Admin → Labor AI; an empty or unset list means none. Every
reader — the assessment, the sweep, the floor prompts, the kiosk single-job pre-check and the
learner — takes the list from `labor_shift.single_job_work_center_ids`.

The handoff only counts when the next clock-in is at least 5 minutes later, the person did nothing
on the earlier job after it, and they did not tap **Still working** after it.

## Which shift a clock belongs to

Every "shift end" on this page — the assessment, the floor prompts, the open-clock digest and the
learner's "more than 2 h past its shift end" rule — comes from one helper,
`labor_shift.entry_shift`, and it is anchored on the **clock-in**:

1. no shift running at the clock-in (at that work center) → **early arrival**: the first shift
   starting within 60 minutes after the clock-in; else no shift — the idle rule applies (4 hours
   with no activity), which also covers overtime and weekend clock-ins when shifts are configured;
2. one shift running and no hand-off → that shift. The only candidates are the shifts running at the
   clock-in and a shift starting within 60 minutes after it **that begins before a running shift
   ends** (a configured hand-off overlap). So a clock never drifts onto an adjacent shift as time
   passes: a 14:00 or 15:00 clock-in on a 07:00–15:30 shift is still that shift's forgotten clock at
   17:00, even with a 15:30–24:00 second shift;
3. in a hand-off (two or more candidates) → the one the clock overlaps most, ties to the outgoing
   shift. A closed clock is measured over its real clock-in to clock-out; an open clock over its
   clock-in to the latest candidate's end — the shift with the most time left — so its shift **never
   changes while it stays open**. With a 06:00–16:00 day shift and a 15:30–24:00 second shift, a
   15:20 clock-in (an early arrival into the hand-off) or a 15:40 one belongs to the second shift from
   the moment it is made. The cost: a day-shift worker who clocks onto a job in that window and walks
   out is flagged after the second shift ends, not the day shift.

With no shifts configured, every clock takes the idle rule.

## Closing a forgotten clock: hard and soft evidence

| Evidence (anchor) | Kind | Close confidence |
|---|---|---|
| The next clock-in on the same single-job machine (`next_clock_in_same_wc`) | **Hard** | 0.95 |
| The operator's own **I already stopped** answer (`operator_stopped`) | **Hard** | at least 0.8 |
| Learned duration from clock-in (`learned_duration`; on an overlapping clock, converted from its learned share back to wall-clock time — an open clock over its raw clock, a closed one re-checked for being too long on the basis it is judged on, see [Approving labor](#approving-labor)) | Soft | 0.5–0.9 |
| Shift end (`shift_end`) | Soft | 0.75 only with real activity in the 45 min before shift end; 0.55 otherwise |
| The operation's completion (upper bound only) | Soft | 0.6 |
| Last activity + 15 min, or idle with no shift (`last_activity`, `idle_no_shift`) | Soft | 0.45 |

A completed operation is only an **upper bound** (force-complete stamps `actual_end` without closing
entries, often days later), and a work order's `updated_at` is never evidence. A later clock-in by
the same person is a bound **only when it is on the same machine and that machine is a listed
single-job work center**; a clock-in anywhere else, or on an unlisted machine, is an overlap, not an
end (owner ruling 2026-12-07). A suggestion is
always clamped between the person's last activity and the earliest upper bound, and never later than
now.

**Contradictory evidence always goes to a person.** When a lower bound (the person's own activity,
a production booking, or a **Still working** answer) is later than an upper bound or than the
chosen close, the clock is `needs_review` with reason `conflicting_activity`, confidence at most
0.5, and is never closed automatically. **I already stopped** does not override this: it is hard
evidence of an upper bound only, so a stopped answer over conflicting evidence keeps the reason
`operator_stopped` without its hard anchor or its 0.8 confidence, and the circuit breaker and
preview do not count it as a hard close. The one-click suggested fix that a person can Accept is
never earlier than the latest moment the person was known to be working. The sweep re-checks this
under the row lock: it refuses a close that carries `conflicting_activity`, or that is earlier
than the entry's `still_working_confirmed_at` as read under the lock.

**When it acts.** A hard handoff is due 30 minutes after the next clock-in. A soft close is due at
the shift end plus `auto_close_grace_minutes` (default 240), so overtime workers who cannot see the
kiosk warning are not cut off; with no shift, after 4 idle hours plus the grace. The close is
backdated, so waiting loses nothing. Any report on the operation after the shift ended (by anyone),
or the person's own activity after it, sends the clock to a person instead. Only a close with
confidence ≥ 0.75 is automatic; the rest go to Labor Review with the suggestion.

**Circuit breaker (soft closes only).** When more soft closes fall due in one sweep than
`max(25, 3 × the median daily soft closes over the last 14 production days)`, none of them closes:
they are recorded as shadow rows, the sweep reports `paused`, and Admins and Managers get
`labor_ai.paused`. Hard-evidence closes still happen. Approvals are capped at 200 per sweep.

## Approving labor

A closed, unapproved entry is **ready to approve** (`auto_approvable`) when, after every refusal
above, either:

- **learned check** — its hours, on the same basis the learner used, fall inside the usual range for
  its key (exact or one step up, three or more jobs, not `inconsistent`) at its own pieces + scrap,
  and no one else worked the same operation at the same time. Person-basis keys use its share of
  the person's time (split evenly across the jobs held open at once); laser keys its share of the
  machine time (in proportion to each nest's expected machine time, as the learner stores it; the
  low side is judged on the entry's own unshared time, so an overlap alone never makes it look
  quick). A laser nest is judged **only**
  on its own nest key (ruling A): with fewer than three jobs on it, it falls to the rules check
  even when its sheet size has history; or
- **rules-only check** (no usable history yet) — the operator closed it (or it closed by their own
  completion), it booked pieces or scrap, it is no longer than the work center's usual clock length
  (or 4 h with no history), and it ended within an hour of its shift end.

Entries over the long-entry limit, long zero-piece entries and hours outside a third to three times
the learned expectation always need a person. **An overlap does not** (owner ruling 2026-12-07),
except a closed clock that ran past a later clock-in on the same **Admin-listed single-job** machine
(`overlap_same_machine`, one-click correction to that clock-in; never with the default empty list). An
entry above its usual range gets a suggested correction (opened pre-filled in the **Edit** dialog,
never one-click); on an overlapping entry the suggested clock-out is the moment its share of the
concurrent time reached the top of that range, counted segment by segment as the overlap actually ran
(weighted exactly as the judged hours were), so an overlap that starts or ends partway through moves
it only for the time it covered. On a laser nest weighted by expected machine time the nest's weight
is its own sheets per hour of its own clock, so a shorter clock with the same sheets weighs more;
the suggested clock-out is the one at which the **corrected** entry's share equals the top of the
range, so accepting it re-judges inside the range instead of producing another suggestion. When that
moment is not strictly inside the clock, no correction is offered and the entry still goes to a
person. A closed entry over the long-entry limit converts its learned share back to a suggested end
the same way (its own effective time, weighted as it is judged); when that end is at or after its
clock-out, no correction is offered and the explanation names no time.

An approvable entry is approved **`auto_approve_after_hours` (default 24) after its clock-out**,
because approval locks the entry against production corrections.

**Backfilled entries** (ruling B) are checked right after the reviewer / revoked / Labor-AI-close
rules: approved by the rules when their own operator closed them, otherwise `not_operator_closed`
([Backfill detection](#backfill-detection)). An entry with `source = backfill` or `import` is no
longer forced to a person on that account alone; it goes through the same rules as any other entry
(it is still never learned from).

## Shadow mode, the preview and the backlog guard

Learning, suggestions, prompts, alerts and estimate fill are **on** by default. **Automatic approve
and automatic close are off by default and run in shadow**: whatever Labor AI would have done is
recorded once in `labor_ai_decisions` as `mode = 'shadow'` and shown in Labor Review ("Labor AI is
reviewing in shadow mode. It would close N and approve M right now.") and in the daily summary.

| Raw verdict | Its switch off | Its switch on |
|---|---|---|
| `auto_closable` | **needs a person** — keeps its suggestion; **Accept** (the row's Labor AI suggestion button) closes it at Labor AI's time | closed by the sweep |
| `auto_approvable` | **ready to approve** — a person bulk-approves | approved by the sweep |

`labor_ai_assessment_service.effective_verdict` is the one helper behind every view, count, alert and
summary.

**Turning it on.** Admin → Labor AI. Switching auto-close or auto-approve on opens a confirm showing
`GET /labor-ai/preview`: how many clocks it would close now (and how many on hard evidence), how
many entries it would approve, how many clocks already due will stay with people, and — once there
are 20 comparisons — how far its suggestions were from the times people set.

**Backlog guard.** Turning auto-close on stamps `auto_close_enabled_at` — and so does turning the
master switch (`enabled`) back on while auto-close is on, because nothing is swept while Labor AI is
off. A clock that became due before that instant is never closed automatically
(`automation_backlog`); people clear the backlog.

## Undoing an automatic action

| What Labor AI did | How a person undoes it | Effect on Labor AI |
|---|---|---|
| Approved an entry | **Unapprove** in Labor Review (`POST /shop-floor/time-entries/{id}/unapprove`) | `approval_source = 'revoked'`; the decision row becomes `reverted`; Labor AI never approves that entry again |
| Closed a clock | **Correct** in Labor Review (`POST /shop-floor/time-entries/{id}/set-clock-out`) with the real time and a reason | The decision row becomes `overridden` with the final time and the entry's `clock_out_source` becomes `supervisor`. Labor AI never changes those times again; it may still approve the entry later, but only through the learned check (the rules-only check requires an operator's own close) |
| Closed and then approved | Unapprove, then correct | Correcting an approved entry is refused 409 ("Labor AI approved this entry at … Clear the approval to correct it.") |
| Filled an estimate | Edit the operation's setup / run hours | `estimate_source` becomes `manual` for good; Labor AI never refreshes it |
| Anything going forward | Admin → Labor AI: switch the automation (or Labor AI) off | The settings `PUT` takes the row `FOR UPDATE` and every automatic action re-reads it `FOR SHARE`, so nothing in flight acts after the switch-off commits |

An operator whose clock Labor AI already closed and who then tries to clock out gets **400**
"Labor AI closed this clock at {time}. Clock in again to report the rest, and ask a supervisor to
correct the earlier time." (**409** with the same text when the close raced their clock-out).

## The ledger (`labor_ai_decisions`)

| Mode | Written | Status |
|---|---|---|
| `automatic` | Under the row locks of each automatic close / approve | `applied` → `overridden` (a person set the clock-out) / `reverted` (a person unapproved) |
| `shadow` | Once per entry and action while the switch is off | `recorded` → `compared` (a person later acted; `final_clock_out` filled) / `moot` |
| `reviewed` | Inside a person's own set-clock-out, when Labor AI had a suggestion | `recorded` (`via_accept` true when **Accept** was used) |

Accuracy (median and 90th-percentile gap between Labor AI's time and the person's) is computed only
over edits and shadow comparisons where the person did **not** just accept the suggestion; the
acceptance rate is reported separately. Evidence on a row never names a person. Suggestions
themselves are computed on read and never stored.

## Estimate fill

Labor AI fills `setup_time_hours` and `run_time_hours` on an operation when **all** hold: it is not
COMPLETE or SKIPPED; its work order is not deleted or terminal; `estimate_source` is NULL; setup,
run **and** per-piece time are all zero or empty (any non-zero value means a person touched it, so
an operation with only one half filled is left alone); the company has Labor AI and fill on; and a
learned key passes the fill gate.

- `run_time_hours` = expected hours at the operation's target quantity (sheets for a nest), machine
  hours for laser, single-person hours otherwise. `setup_time_hours` = the learned setup median once
  two jobs had setup, else 0. `run_time_per_piece` stays 0 (it is OEE's ideal cycle).
- Stamps `estimate_source = 'learned'`, `estimate_filled_at`, and `estimate_basis` (the key's label
  and job count, e.g. `CNC 1234 · 304 SS · 0.25 · 144x60 on Laser North (7 jobs)`). Work Order
  Detail shows a "Learned (n jobs)" chip.
- **A nest that has never run** is filled from its sheet size at that laser (n ≥ 3 jobs), never from
  the laser work center as a whole, and the basis says so: `Estimated from 304 SS · 0.25 · 144 x 60
  on Laser North (3 jobs) — this nest has not run yet`. A nest whose own key exists but does not
  pass the fill gate (inconsistent history with fewer than four jobs) is filled the same way and says
  `— too little consistent history on this nest` instead. Once the nest's own key passes the fill
  gate, the nightly refresh moves the estimate onto it even when the hours barely changed.
- **Refresh** runs nightly only, on operations still `learned`, PENDING or READY, with no time
  entry: it rewrites only when run or setup moved more than 10% (and 0.01 h). A standard that
  vanished or dropped below its gate leaves the learned value in place. **Labor AI never zeroes an
  estimate.**
- **Manual flip.** A person changing setup, run or per-piece time through
  `PUT /work-orders/operations/{id}` sets `estimate_source = 'manual'` permanently. Re-saving the
  same values does not flip it. `estimate_source` is in no request schema.
- Each operation is its own savepoint with a **required** audit row (`labor_ai_estimate_fill` /
  `labor_ai_estimate_refresh`, `resource_type = work_order_operation`, user NULL) carrying
  `change_reason` "Labor AI filled a blank estimate from learned history", the basis, job count,
  units, key, trigger and `routing_change_exception: "labor_ai_estimate_fill"`. A concurrent edit by
  a person skips that operation.
- **Where it runs:** right after a laser nest package import and a manual nest add (after their
  CREATE audit rows, in a savepoint that never fails the import); every 15 minutes for operations
  created in the last 2 days (the sweep); and nightly for everything (fill + refresh).
- Duplicated work orders and templates copy the values but **not** the provenance: a copied learned
  value lands with `estimate_source` NULL and is treated as a person's.
- The cycle-time learner and delivery prediction ignore `learned` estimates, so a learned value is
  never fed back as a standard. The scheduler's one-hour placeholder for a zero estimate stops
  applying to filled operations.

**The named routing-change exception.** `setup_time_hours` / `run_time_hours` are routing content:
on a released work order a person's change needs a typed reason and an API token is refused (owner
decision 2026-11-25). Owner ruling 2026-12-05 #3 authorizes Labor AI to fill and refresh blank or
learned estimates on any non-complete operation, released work orders included. It is a system
path, not a credential path: no request field asks for it or chooses its values (a nest import or
manual nest add — open to a full API token — triggers a fill of only its own new, blank nest
operations), it writes only zero → learned or learned → learned, and every write carries its reason
and basis. See
[RBAC_PERMISSIONS.md → Credential policy](RBAC_PERMISSIONS.md#credential-policy-for-judgment-writes).

## Prompts and answers (floor screens)

`GET /shop-floor/my-active-job` carries `clock_prompts` for the caller's own open clocks, most urgent
first; the crew station's queue roster carries a closed-vocabulary `prompt_kind` per person.

| Prompt | When |
|---|---|
| `open_on_closed_work` | Still clocked in to a finished operation or a finished work order |
| `superseded_same_machine` | Clocked in to another job on the same machine, and an Admin listed it as single-job (none by default) |
| `past_shift_end` | Past the shift end (or idle 4 h with no shift) |
| `longer_than_usual` | Open longer than the learned upper range for this job (information only) |
| `not_clocked_in` | Desk screens only: an operator with labor in the last 14 days, no open clock, while a shift is running |

The operator answers with **Still working** (quiets prompts and the autopilot for
`still_working_hold_minutes`, default 120) or **I already stopped** (hard evidence: Labor AI or a
supervisor sets the time; the answer never sets a clock-out itself, so nobody can backdate through
it). The **I already stopped** answer is the sole authority for an `operator_stopped` close, so its
`time_entry_clock_prompt_answer` audit row is **required**: when it cannot be written the route
answers **503** and saves nothing. The still-working answer's row is best-effort. See
[KIOSK.md → Clock prompts](KIOSK.md#clock-prompts-labor-ai) for the screens. Prompts follow
`operator_prompts`; with Labor AI off they reduce to the plain past-shift-end calendar rule.

## Supervisor alerts

| Event | When | Default channels | Link |
|---|---|---|---|
| `labor.clocks_open_after_shift` | Once per shift that ended with clocks still open 30 min later (once per production day with no shifts); a clock that becomes due after that digest (a later no-shift clock, an expired still-working hold) goes out in a follow-up digest of only the new clocks — each clock is announced once | in-app | `/labor-review?view=needs_you&status=open` |
| `labor_ai.daily_summary` | 6:20 AM, the previous production day; skipped when every count is 0 | in-app | `/labor-review?view=needs_you` |
| `labor_ai.paused` | The breaker paused automatic closes; only while auto-close is on; once per production day | in-app | `/labor-review?view=needs_you` |

Bodies carry counts, company-local times, shift names and work-center names only — never a person's
name, part number, operation name or explanation. None is SMS-eligible; none emails (owner request
2026-12-22). A saved preference, an Admin Email Recipients list, or a job queued before that change
cannot turn Labor AI email back on. Operators get no notifications (screens reach them). See
[NOTIFICATIONS.md](NOTIFICATIONS.md#labor-ai-alerts).

## Settings (Admin → Labor AI)

| Setting | Default | Range / note |
|---|---|---|
| `enabled` | on | Master switch. Off: no sweep writes, fills or alerts; no assessment on reads; prompts reduce to the calendar rule. The nightly learner still runs. |
| `operator_prompts` | on | Floor prompts and roster chips |
| `supervisor_alerts` | on | The open-clock digest and daily summary |
| `fill_estimates` | on | Estimate fill and refresh |
| `auto_approve` | **off (shadow)** | |
| `auto_close` | **off (shadow)** | Turning it on (or `enabled` back on while it is on) stamps `auto_close_enabled_at` |
| `single_job_work_center_ids` | NULL = **none** (owner ruling 2026-12-07) | An explicit list; active work centers of the company only (422 otherwise) |
| `auto_close_grace_minutes` | 240 | 60–720 |
| `still_working_hold_minutes` | 120 | 15–480 |
| `auto_approve_after_hours` | 24 | 0–168 |
| `learning_break_windows` | none | ≤ 6 company-local daily windows (`start_minute` 0–1439, `minutes` 1–120); learning only — payroll and hour totals never subtract them |

Every approval threshold, confidence cut-off and breaker is a **code constant**, so no Admin can widen
them. A missing settings row means these defaults (`GET` returns `version: 0`). The `PUT` is Admin
only, signed in as themselves, compare-and-swap on `version`, with a required audit row
(`labor_ai_settings_update`).

## Crons and the lease

| ARQ cron | Schedule (shop time, America/Chicago) | Does |
|---|---|---|
| `labor_ai_sweep_job` | every 15 min at :02 / :17 / :32 / :47 | Per enabled company: assess, close / approve or record shadow, fill recent operations, then the open-clock digest and the paused alert |
| `learn_labor_standards_job` | 1:45 AM | Rebuild every company's learned standards, then the nightly fill + refresh |
| `labor_ai_daily_summary_job` | 6:20 AM | The daily summary, when `enabled` and `supervisor_alerts` |

None creates a PO or work order. **They run only when the worker's `WORKER_CRON_JOBS` arms them**;
production runs an allowlist, so see
[DEPLOYMENT_RUNBOOK.md → Labor AI](DEPLOYMENT_RUNBOOK.md) for the deploy order. Until the sweep runs,
Labor Review shows "Labor AI's background sweep is not running" (`labor_ai_sweep_stale`, no sweep
for an hour) and nothing automatic happens. Without the crons, an Admin's **Run now**
(`POST /labor-ai/run`) learns, fills and sweeps synchronously, without alerts.

A per-company **lease** (`labor_ai_state`, 20 minutes) serializes the sweep, the nightly learn and
Run now: a held lease makes the cron skip that company and Run now answer **409** ("Labor AI is
already running for this company. Try again in a few minutes."). The first sweep for a company with
no standards learns first, inside the same lease. A long pass renews its lease between phases (after
the learn, after the estimate pass) and every 25 sweep actions; a pass that finds its lease taken
stops writing (Run now then answers **409** with a detail saying what already ran and was saved,
and still writes its audit row with `stopped_after`). GETs never learn.

## Data model (migration `137_labor_ai`)

- `labor_ai_settings` (one row per company, written only by the audited `PUT`; none seeded),
  `labor_ai_state` (lease, last-run summaries and the open clocks already announced to supervisors;
  never audited), `labor_time_standards` (the
  derived cache — physically replaced by each learn, like `ai_usage_events`), `labor_ai_decisions`
  (the ledger; `time_entry_id` is a plain foreign key with no cascade). All four are tenant tables
  with deny-by-default RLS.
- `time_entries`: `clock_out_source` (`operator`, `operation_complete`, `operation_hold`,
  `supervisor`, `labor_ai`), `approval_source` (`person`, `labor_ai`, `revoked`),
  `still_working_confirmed_at`, `operator_stopped_confirmed_at`. Every clock-out writer stamps its
  source (`tests/test_time_entry_clock_out_writers.py` holds the list).
- `work_order_operations`: `estimate_source` (`learned` / `manual`), `estimate_filled_at`,
  `estimate_basis`.
- Every added column is nullable with no default and **no backfill**: NULL is the truthful "before
  137". The learner classifies older entries from evidence (a pre-137 set-clock-out audit row makes
  one a supervisor's close).
- The downgrade is lossy (standards, ledger, provenance and prompt answers). For a code rollback,
  **stamp** to `136_wo_template_plan_snapshot` instead: pre-137 code ignores the extra columns.

## Known gaps

- Labor Review's `open_past_shift_end` flag keeps its old definition (only a shift running at the
  clock-in), so an early arrival (clock-in up to 60 minutes before a shift) and an overtime or
  weekend clock-in with no running shift are not flagged there even though Labor AI attributes them
  ([Which shift a clock belongs to](#which-shift-a-clock-belongs-to)).
- A duplicated work order or a template copy carries a learned estimate as if a person entered it
  (conservative: never refreshed, never mislabeled).
- Learned times never feed the per-piece ideal cycle OEE uses.
- "Usually clocked in by now" nudges for people who have not started need a shift roster and are not
  built.
- Backfill detection does not see a changed nest geometry under the same program number or file
  name; a re-cut nest keeps its old history until its samples age out.

## FAQ

**Does Labor AI need AI egress on?** No. It never calls an outside service.

**Will turning on auto-close close last month's forgotten clocks?** No. Only clocks that become due
after it was turned on (backlog guard).

**Why does an entry Labor AI closed still sit in "Needs you"?** Labor AI never approves its own
estimated closes; a person reviews them (bulk approve makes it one click).

**Why was a supervisor's own clock not approved?** Reviewers' labor is always approved by another
person.

**Can an agent or API token drive Labor AI?** No. The settings write, Run now, bulk approve and the
clock-prompt answer refuse every API token and are not MCP tools; the reads (settings, preview,
summary, learned standards, the Labor Review list) are tools.
