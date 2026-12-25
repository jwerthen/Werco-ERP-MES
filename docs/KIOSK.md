# Operator Kiosk (`/kiosk`)

The operator kiosk (A0.3) is a touch-first, full-screen station screen for fixed shop-floor
terminals. It renders outside the normal app `Layout` and handles its own auth: an
unauthenticated visitor gets the badge-login screen, never a redirect to `/login`. It is
deliberately minimal — badge in, clock in to a queued job in two taps, record pieces
(auto-finishing when recorded good reaches the required quantity; Finish job remains on this
single-operator screen for a short close) / **Hold / Need Help** on the active job, and record process-sheet
step data (see [Process steps](#process-steps-process-sheets-capture)). No supervisor verbs (inspection,
labor approval, resume-from-hold, or any override) exist on this screen.

**Hold / Need Help.** On the running job the operator taps **Hold / Need Help**. One
modal asks why the job is stopping: Material Missing, Machine Down, Tooling Missing,
Quality Hold, Labor Unavailable, Engineering Question, Previous Operation, Other, or
Need Supervisor / Lead. Inside the same modal the operator chooses **Page lead & Jon now**
or **Hold only**. Machine Down, Tooling Missing, Quality Hold, Need Supervisor / Lead,
and Material Missing default to paging; Previous Operation, Labor Unavailable,
Engineering Question, and Other default to Hold only. The operator can flip that choice
in one tap. The footer states that the timer pauses, the downtime clock starts, and
whether lead and Jon will be paged immediately.

**Page lead & Jon now** calls `POST /shop-floor/andon/raise` (kiosk tokens stay inside
the `/shop-floor` fence) with the hold category, holds the operation, and files or flags
an open `WorkOrderBlocker` as an Andon call (SLA escalation and the always-notify ping).
**Hold only** uses the existing hold verb: the timer pauses and downtime starts, with no
urgent page. The crew station uses the same modal, then a badge scan so the badge holder
is the audit actor. A crew-station badge token can call `GET /shop-floor/andon`, but the
server omits each row's `title` (office-authored free text) and sets
`free_text_withheld: true`, the same withholding as hold and resume payloads. The live
board lists Andon calls ahead of ordinary holds and keeps every unresolved Andon call
visible. Acknowledge, On My Way, and Resolve stay on the office Live Andon board
(`/andon`) and Floor Exceptions. Each raise and each SLA escalation also pings the Admin
Settings Andon always-notify list (Werco default: Jon Werthen Jr., `jmw@wercomfg.com`).
Flagging an existing ordinary hold starts the Andon SLA at the flag, pings the
always-notify list, and does not send the original hold audience both the hold alert and
the Andon alert, whichever of those two events dispatches first. A later hold of the same
operation still notifies, and a rolled-back flag does not silence the hold alert.
Hold only is not an Andon call: it does not take the Andon SLA and does not extra-ping
that list.

On `/shop-floor/operations?kiosk=1` (the default operator landing, inside `Layout`), an
operator also sees the **Your First Shift** checklist card until they dismiss it. Progress
is saved through `GET`/`PUT /shop-floor/first-shift-checklist` so a badge-scoped token can
reach it. The dedicated `/kiosk` station screen stays outside `Layout` and does not show
that card.

A compact **Help** button stays on the kiosk header (badge login, workstation picker, and
the signed-in station bar) and on the crew-station header. It opens the Help drawer with
the role guides, glossary, and refusal poster, without leaving kiosk mode. Shop-floor
tablet chrome (`/shop-floor/...?kiosk=1`) keeps that same Help button visible below the
desktop breakpoint, where the rest of the office header cluster is hidden. While the
drawer is open, window-level badge capture is paused so a scan or Enter cannot sign in
or confirm a badge action under the overlay. Opening Help also clears a partial badge,
so the next scan cannot append to leftover characters. The drawer takes focus while it
is open and keeps Tab inside it. Closing restores the control that opened it; opening
from **Help & Tours** restores that menu trigger after the menu item unmounts. The
drawer closes when the path changes or the session ends. A query-string rewrite on
the same page leaves it open, so kiosk badge capture stays paused. Escape closes
Help unless a higher overlay is open. A dialog left open behind the drawer does
not keep Help open.

`/kiosk` now serves **two coexisting modes**, dispatched by URL param:

- `?work_center_id=N` — the **single-operator kiosk** documented in the sections below
  (one badge login bound to the terminal, one active job). Unchanged.
- `?station=<id>` — the **crew station** (multi-operator terminal): a shared-PIN station
  unlock, a live per-job crew roster, and per-badge JOIN/LEAVE/record pieces/hold/steps. See
  [Crew station mode](#crew-station-mode-kioskkiosk1stationid) at the end of this doc.

**Foundry redesign (2026-07-23).** Both modes render in a kiosk-scoped Foundry
instrument-panel theme: the `fd-*` Tailwind tokens are CSS-var-backed and a `.fd-scope-kiosk`
class on every kiosk root swaps in a darker palette — zero visual change anywhere else in the
app. The single-operator mode is fully redesigned: a **split running-job + queue hero** at
≥ 1100 px (stacked in portrait), a tabbed **GOOD | SCRAP** report overlay, hold and complete
overlay modals, a restyled two-column Employee ID sign-in, and a bottom compliance strip
(`AS9100D · ISO 9001 · ITAR · SYNC` — SYNC reads OK when online, `—` when offline). The header
clock and all timers run on **server-corrected time** (`server_time` rides both operator
reads). The crew station keeps its own layout and gains the palette, the restyled shared
components, and the badge-gated document viewer (see
[Drawing / nest viewer](#drawing--nest-viewer)). The badge-screen fallback is now also
enforced at the HTTP layer: the app's global 401 interceptor is kiosk-aware — on `/kiosk`
paths a dead session clears client-side and the request rejects **without navigating to
`/login`**, so the kiosk lands on its badge screen (this closed the old gap where an
unauthenticated nest-PDF preview bounced the terminal to the office login form).

Frontend: `frontend/src/pages/OperatorKiosk.tsx` and `frontend/src/pages/CrewStationKiosk.tsx`
(+ `frontend/src/components/kiosk/`, `frontend/src/utils/kiosk.ts`,
`frontend/src/hooks/useKioskIdleLogout.ts`, `frontend/src/hooks/useWakeLock.ts`,
`frontend/src/services/kioskStationClient.ts`). Every badge sign-on, on both modes and the desk
Login page's Employee ID tab, goes through the one floor-PIN client,
`frontend/src/services/badgeSignOn.ts` (`signOnWithBadge`, with `hooks/useFloorPinPrompt.ts` and
`components/auth/FloorPinPad.tsx`).

## Station URL and parameters

Each physical terminal is identified by its URL — there is no server-side station record:

```
/kiosk?kiosk=1&work_center_id=12&work_center_code=LASER1
```

| Param | Required | Meaning |
| --- | --- | --- |
| `work_center_id` | **Yes** | Numeric work-center id; drives the station queue (`GET /shop-floor/work-center-queue/{id}`). Without it the kiosk shows a "Station not configured" screen and does nothing. |
| `station` | — | **Routes to crew station mode instead** (server-side `kiosk_stations` id; see the crew-station section below). When present, none of the single-operator params in this table apply. |
| `kiosk=1` | Recommended | Arms the app-wide kiosk mode (persisted in `localStorage`; `kiosk=0` clears it). `/kiosk` is a kiosk-eligible path alongside `/shop-floor` and `/login`. |
| `work_center_code` | No | Display fallback for the station header until the work-center name resolves. |
| `dept` | No | Department tag read by the shared kiosk-mode helpers (`getKioskDept`); not used by the `/kiosk` screen itself. |
| `idle_logout_s` | No | Idle auto-logout override in seconds. Clamped to **30–600**; default **240** (4 minutes). Non-numeric values fall back to the default. |

**Lockdown recommendation.** Run each terminal in a dedicated kiosk-browser app (or the
OS kiosk/single-app mode) pinned to its station URL, e.g.
`/kiosk?kiosk=1&work_center_id=N`. The screen never navigates away on its own — login,
logout, and idle timeout all land back on the badge screen at the same URL, so a pinned
URL is all the station setup there is.

## Badge login

- Authentication is `POST /auth/employee-login` (employee ID or 4-digit badge ID → standard
  JWT access + refresh tokens). Successes, failures, and locked/disabled-account blocks are
  written to the audit trail (`EMPLOYEE_LOGIN_SUCCESS` / `EMPLOYEE_LOGIN_FAILED` /
  `EMPLOYEE_LOGIN_BLOCKED`); a locked or disabled account gets a 403.
- A keyboard-wedge badge scanner "types" the employee id and sends Enter — captured at the
  window level, so no input field has to be focused first (gloved operators never tap a
  field). Manual entry uses the on-screen number pad. The capture ignores keystrokes aimed at a
  real `<input>` / `<textarea>` / `<select>` / contenteditable, along with modifier chords and
  in-progress IME composition. No badge screen carries a text field today (they all key through the
  on-screen pad), so this changes nothing on them — it is there so that arming a capture on a screen
  that *does* carry one can never turn the operator's typing into a badge buffer and their Enter
  into a token mint. A scanner's Enter still submits when Chromium has left focus on the last
  tapped keypad key, because the wedge types the badge and its Enter as one burst. Enter on a
  focused keypad key also submits a badge that was typed on the keyboard or tapped in — the
  complete modal focuses the first key, and a tap leaves focus on the last one. An empty-buffer
  Enter on a focused keypad key is ignored, so it cannot type that key's digit. Backspace
  is a human edit, so a following Enter on Cancel, Back, Help, or another action control
  still activates that control. A later keyboard Enter on Cancel, Back, Help, or another
  action control is left to that control.
- Badge = identity: one operator per login, no shared accounts. Backend error details
  (invalid ID, locked account, ambiguous badge → 409) are shown verbatim on the badge screen.
- **A badge does not always resolve to a row — two outcomes are a 409, not a login.** The lookup
  matches `employee_id` exactly first, then falls back to 4-digit badge normalization, and that
  fallback reads at most **500** candidate rows ordered by `users.id`. Two or more rows normalizing
  to the scanned badge is the long-standing *"Employee ID is not unique. Please contact an
  administrator."* A candidate set **larger than the cap** is refused too, with its own wording —
  *"Employee ID could not be resolved. Please contact an administrator."* — because a partial window
  cannot establish uniqueness, and answering from one could clock a scan in against a **different**
  person's account. Both are admin data problems, not scanner faults: only a pathological badge set
  reaches the cap, and the fix is to clean up the duplicate badges (`PUT /users/{id}`), not to
  rescan. Same rule, one implementation, on `POST /auth/employee-login`, the crew station's badge
  mint, and the employee-ID path of `POST /auth/login`.
- **Floor PIN (AS9100D 8.5.2 / 7.5.3, migration `130`).** A badge is a printed card (its QR is the
  `employee_id` verbatim), so on its own it is weak evidence of who recorded a completion or an
  inspection. An Admin can give a person a **floor PIN** (Users → **Floor PIN**, 4–6 digits), and
  so can a Manager for Operator, Supervisor, Shipping and Viewer accounts; from then on that badge
  is challenged for it. After the upgrade nobody has a PIN and the company policy is off, so badge
  login works exactly as before until someone sets one.
  - **The challenge.** A badge whose user has a PIN answers **401** `floor_pin_required`
    ("Enter your PIN."). It is a challenge, not a failure: no audit row and no throttle charge. The
    kiosk draws the **PIN pad** over the badge screen, showing the scanned badge, and resubmits
    badge + PIN. The pad is masked, takes 4–6 digits from the on-screen number pad (a leading zero is
    kept) or a hardware keyboard, and the badge reader is off while it is up. **Cancel** (or Escape,
    or a tap outside the pad) returns to the badge scan and shows no error.
  - **A badge scanned into the pad is not a PIN.** The pad times keystrokes: a burst faster than a
    person types (a keyboard-wedge scan) is thrown away — the field is cleared, nothing is
    submitted, the rest of the burst and its Enter are swallowed — and the pad shows "Badge scanned
    — enter your PIN on the keypad." Without this, the next badge scanned at the station would be
    submitted as a wrong PIN against the person waiting at the pad.
  - **A wrong or locked PIN** is **401** "Invalid Employee ID or PIN", the same text for a wrong PIN and
    for every lock, and the pad stays up for another try. **Wrong PINs add up** until the person's
    next correct PIN (or an unlock, new PIN or clear in Users); a lock does not reset the count, so
    every 5th wrong PIN starts a longer lock. **Every lock expires on its own**; none is permanent:

    | Cumulative wrong PINs | Lock |
    |---|---|
    | 5 | 15 minutes |
    | 10 | 2 hours |
    | 15 | 24 hours |
    | 20 | 48 hours |
    | 25 | 96 hours |
    | 30, and every further 5 | 7 days (the cap) |

    A lock of **24 hours or more alerts the company's Admins** in the app (`floor_pin.lockout`,
    see [NOTIFICATIONS.md](NOTIFICATIONS.md#event-catalog)): someone may be guessing that PIN. The
    alert opens Users, which lists every currently locked floor PIN with its end time above the
    table. Each attempt is counted before the PIN is checked, and the attempt that reaches a tier
    sets that tier's lock in the same database statement, so attempts racing on one badge (two
    stations, a scripted burst) each spend a guess and none can run past a tier; a locked PIN is
    refused without being checked. A **right** PIN on the attempt that reached a tier clears the lock
    its own attempt set. The PIN lock is its own counter, separate from the password lockout: it
    never locks the person's password login, a password lockout never touches it, and the password
    **Unlock** (`POST /users/{id}/unlock`) does not clear it. **Unlock** in Users → **Floor PIN**
    lifts a lock in force, resets the count and keeps the PIN; setting a new PIN or clearing it does
    the same. Each is open to an Admin, or to a Manager for Operator / Supervisor / Shipping / Viewer
    accounts. Wrong and locked attempts are audited `EMPLOYEE_LOGIN_FAILED` with `error_message`
    "Wrong PIN" / "PIN locked" (never the value).
  - **The trade-off: anyone with a badge number can lock that person's PIN.** Badge numbers are
    printed on cards, so wrong PINs entered against someone's badge lock *their* PIN, up to 7 days
    at a time, and with the policy on, Employee ID sign-in is that person's only way in until the lock
    ends or someone unlocks it. That is why every lock expires and why the long ones alert the
    Admins; the cost of a permanent lock would be that anyone holding badge numbers could lock
    every PIN holder out.
  - **The policy.** Admin Settings → **Employee ID Sign-in** → *Require a PIN for Employee ID sign-in* (the
    company's `require_floor_pin`, default **off**). Off, a badge with no PIN signs in on the badge
    alone, as before. On, a badge with no PIN is refused **403** `floor_pin_not_set`, shown on the
    badge screen as "No PIN is set for this Employee ID. Ask a supervisor to set one." (audited "No PIN
    set"). A badge that has a PIN is challenged either way.
  - **After a promotion.** Promoting a person who had a PIN into Admin, Manager or Quality clears
    the PIN and flags the account: their badge is refused **403** `floor_pin_reset_required`,
    "Your role changed. Ask an Admin to set a new floor PIN.", **whatever the policy**, until an
    Admin sets a new PIN or clears it. Users → **Floor PIN** shows *New PIN needed (role
    changed)*.
  - **A walked-away pad cancels itself after 60 s** without a touch (never while a PIN is with the
    server), so an abandoned pad cannot hold the station with its badge reader off.
  - **What it records.** The session's tokens carry an `amr` claim, `["badge", "pin"]` or
    `["badge"]`, and every audit row the session writes carries it as `extra_data.auth_methods`
    (see [API.md → Badge sign-on and the floor PIN](API.md#badge-sign-on-and-the-floor-pin-as9100d-852)).
  - **A badge + PIN session lasts only as long as its PIN.** Its tokens also carry `pst`, the set
    time of the PIN it verified. Once that PIN is reset, cleared or cleared by a promotion, the
    session is refused **401** `floor_pin_reauth_required` on its next request. The kiosk then
    drops the session and lands on the badge screen with "Sign in again with your Employee ID and PIN."
    A PIN lock does not end a session that already signed in.
- Rate limit: **10/minute per IP** (raised from 3/minute for the Foundry redesign — a shift
  change cycles several badges through one shared station within a minute; still tight enough
  to keep online employee-id guessing impractical). On top of it, the per-IP failed-attempt throttle
  (**8** failures in **15 minutes** → **429** for 15 minutes) counts failed sign-ins (an unknown
  badge, a locked or disabled account); no PIN outcome counts toward it. **PIN attempts have their
  own per-IP budget** on this route: **60** in **15 minutes**. Each PIN attempt spends one unit
  when it is checked and a **correct** PIN gives it back, so only wrong PINs (and attempts against a
  locked PIN) stay spent. Once 60 are spent, **PIN sign-in from that address pauses** for 15
  minutes: PIN attempts answer **429**, and the pad shows it, takes no more PINs and offers only
  Back. Badge-only sign-ins, the PIN challenge and unknown-badge handling carry on. See
  [Rate limits](#rate-limits) for what that means for a shop behind one internet address.

## Idle auto-logout

- Default **240 s** of no activity (tap / key / scan / wheel), overridable per station via
  `?idle_logout_s=N` (clamped 30–600). The ceiling is intentionally below the global
  15-minute app idle redirect so the kiosk's badge screen — not a hard `/login` redirect —
  always wins.
- A countdown banner appears for the final 30 s; any touch resets the timer. While the operator still
  holds a job clock at this station it names it: *"Logging out in {n}s. You are still clocked in to
  {job}. Tap anywhere to stay logged in."* (Labor AI, 2026-12-05 — see
  [Clock prompts](#clock-prompts-labor-ai)). The idle logout itself still does not clock anyone out.
- The **floor-PIN pad** is not a session, so this timer does not apply to it: an open pad on the
  badge screen has its own **60 s** idle cancel (see [Badge login](#badge-login)).
- Logout is a **client-side token clear** (same as tapping LOG OUT). A server-side audit
  event for the idle logout itself is a known gap, tracked separately.
- **The timeout banks before it clears.** It blanks the screen state, then posts any pending
  [one-tap `+1 PIECE`](#one-tap-1-piece) count, and drops the credential only once that request has
  settled. The order is load-bearing: clearing the session first sends the flush out against a dead
  token, so an idle timeout would quietly destroy pieces the operator had already tapped and
  committed to. Nothing an operator can act through is on screen by then, so holding the token for one
  request costs nothing the logout was protecting — and the wait is **explicitly bounded** by a short
  timeout in the page, because the shared axios client sets no default one and an unanswered request
  would otherwise hold the session open indefinitely on an unattended tablet.

## Clock prompts (Labor AI)

Labor AI (2026-12-05, [LABOR_AI.md](LABOR_AI.md)) reminds operators about their **own** forgotten
labor clocks on the screens they already use (owner ruling 2: reminders go on screens — no SMS, no
notification to the operator). The prompts come from the `clock_prompts` list on
`GET /shop-floor/my-active-job` (contract: `docs/API.md` → Shop Floor → Labor AI → "Clock prompts"),
and the company's `operator_prompts` setting turns them off. Every word is server data rendered by one
component, `components/kiosk/ClockPromptBanner.tsx` (`kiosk` variant on the single-operator kiosk and
the crew station, `desktop` on Time Clock `/shop-floor` and Operations `/shop-floor/operations`); the
answer state is `hooks/useClockPrompts.ts`.

| `kind` | What the strip says (shape) | Buttons |
|---|---|---|
| `past_shift_end` | *"Still clocked in to {job} since {time} — your shift ends / ended {time}."* plus, when automatic close is on and Labor AI would close it, *"Labor AI will close it at {time}."* | Clock out · Report pieces · I already stopped · Still working |
| `longer_than_usual` | *"{operation} has been open {elapsed} — it usually takes about {expected}."* (information, not a warning) | Clock out · Still working |
| `superseded_same_machine` | *"You clocked in to {other job} at {time} but are still clocked in to {operation} on the same machine."* (only at a work center an Admin listed as single-job; none by default) | I already stopped · Still working on both |
| `open_on_closed_work` | *"{operation} is finished, but you are still clocked in to it."* | I already stopped |
| `not_clocked_in` | *"You're not clocked in to anything. Pick a job to start your clock."* — desk screens only | — |

- **Clock out** opens the screen's own clock-out flow (it stamps *now*). It is offered only while
  the clock is not stale (not more than an hour past the shift end, not superseded) and, on `/kiosk`,
  only for this station's own job; otherwise the strip says *"Clock out at {work center} or ask a
  supervisor."* — clocking out hours late at a different screen would book the wrong time.
  **Report pieces** appears only where the screen has a production-report flow.
- **Still working** answers `still_working`: the prompt, and Labor AI's automatic close of that
  clock, hold off for the company's `still_working_hold_minutes` (default 120). The screen hides the
  prompt locally for that hold (the answer response's `prompts_resume_at`, capped at 8 hours; 2
  minutes if the response carries none) until the next poll agrees.
- **I already stopped** answers `stopped` — the operator's word that the job ended, which lets Labor AI
  or a supervisor set the clock-out time. The strip stays, replaced by *"You told us you stopped. A
  supervisor or Labor AI will set the time."*, and offers no clock-out from then on. There is
  deliberately no time field: an operator cannot backdate a clock-out through a prompt.
- Answers are **non-optimistic** (nothing changes until the server accepts) and refusals show the
  server's text verbatim. The crew station posts the answer under the **badge** token of the operator
  whose sheet is open, never the station token; a standing API token is refused **403**.

**Kiosk logout confirm.** Tapping **LOG OUT** on the single-operator kiosk while the operator still
holds a job clock at this station's work center (break and downtime clocks do not count) opens
*"Still clocked in"* — *"You are still clocked in to {job}. Logging out does not clock you out."* —
with **Clock out first** (opens the clock-out flow for that job) and **Stay clocked in & log out**.
The idle timeout does not ask; its countdown names the open job instead (see
[Idle auto-logout](#idle-auto-logout)).

**Single-job pre-check.** Before a clock-in (or a crew **JOIN**) at a work center that runs one job at
a time, every floor screen — the kiosk, the crew station, Time Clock and Operations — checks the
operator's open jobs (`single_job_work_center` on each `active_jobs` row of `my-active-job`; the
screen never guesses) and, when one is open on the same work center, asks *"Clock out of {job}
first?"* — *"You are still clocked in to {job} on this machine, which runs one job at a time. Clock
out first, or keep both clocks running."* — with **Clock out first** and **Keep both**. It never
refuses: **Keep both** clocks in as before. Single-job work centers are the company's Labor AI
setting (`single_job_work_center_ids`; unset = **none** — owner ruling 2026-12-07 — so the check
fires only at a work center an Admin listed). Copy:
`utils/singleJobConflict.ts`.

**Crew roster chips.** On the crew station, each person on a job card's roster can carry a chip from
the queue read's `prompt_kind`: **Past shift** (`past_shift_end`), **Long** (`longer_than_usual`) or
**Other job** (`superseded_same_machine`). The chip is a closed vocabulary with no text.
**Disclosure:** the station token reads it, so a public floor screen shows that a named ("First L.")
operator's clock looks forgotten, overdue against the learned time, or superseded at this machine —
derived from timestamps the roster already shows, with no expected time, part or operation text. It
clears once the operator answers. The operator's own prompts (with buttons) appear on their badge
sheet.

## What operators can do

1. **Queue → confirm → clock in (2 taps).** The station queue lists the work center's
   operations; tapping a job shows a confirm card carrying the job's written guidance (see
   [Job instructions on screen](#job-instructions-on-screen)); CLOCK IN calls
   `POST /shop-floor/clock-in` (entry type `run`). When the operation carries
   process-sheet steps, the confirm card adds a **REVIEW STEPS 2/6** button so the
   operator can read the steps before starting (see
   [Process steps](#process-steps-process-sheets-capture)). A job whose **work order** is not
   released or is on hold stays in the queue with a **NOT RELEASED** / **WO ON HOLD** chip (from the
   row's `start_blocked_reason`); the card itself also shows that server reason and the next step
   (a supervisor releases or resumes the work order), so the operator does not have to open the
   confirm card or read a tooltip. The confirm card still shows the same server text and CLOCK IN
   is disabled and relabelled. If the hold lands while the confirm card is open, the clock-in's
   **409** is toasted verbatim and the kiosk returns to the queue and refreshes. A supervisor
   clears it — **Release** or **Resume Work Order** on the work order — never the operator;
   resuming an *operation's* hold does not lift a work-order hold. Queue and held rows also carry
   `clock_in_blockers` and `complete_blockers` (the same texts the write verbs refuse with), plus
   `steps_incomplete_reason` when required process-sheet steps are missing. Gauge currency is
   enforced when a measurement is recorded (`GAUGE_OUT_OF_CAL` on the steps panel); a gauge that
   later expires does not disable Complete.
   A held card shows a disabled **Complete** with `Operation is on hold and cannot be completed`.
   An unqualified clock-in leaves a small **Qual. gap** chip on the job; supervisors and managers
   also see the recorded `qualification_exceptions` messages.
2. **Running-job panel** (the split hero's left column while clocked in): WO number, part +
   **REV** chip (the new `part_revision` payload), quantity + progress bar, the job's written
   guidance (compact — [Job instructions on screen](#job-instructions-on-screen)), the laser-nest
   strip with its **VIEW NEST** button, a process-steps row (**PROCESS STEPS · 2/6 RECORDED**,
   when the operation carries steps) beside a **SCRAP / NCR** shortcut straight to the report
   overlay's scrap tab, and four telemetry tiles — **LAST REPORT** (time + good/scrap deltas
   of the operation's most recent report, from the new `last_report` payload), **AVG PER PC**
   (this session's pieces vs server-corrected elapsed time), **EST OP FINISH** (remaining ×
   average; "—" when unknowable), and **DOWNTIME** (the operation's blocker minutes, from
   `downtime_minutes`; amber when > 0). Its verbs:
   - **RECORD PIECES** — `POST /shop-floor/operations/{id}/production` with good/scrap
     deltas, entered in a tabbed **GOOD PCS | SCRAP / NCR** overlay. **Finish job** sits
     in that same overlay and opens the complete flow, so the running-job panel has one
     production verb. The GOOD tab leads with the
     [one-tap **+1 PIECE** lane](#one-tap-1-piece) — tap once per finished part and the piece
     records itself — above the numpad, the quick-adds `+5 +25` plus **FULL NEST n** when the
     operation's `component_quantity` is > 1, and a reported-so-far totals bar. `+1` is absent from
     that quick-add row wherever the lane renders and present where it does not (the lane's section
     explains why one `+1` may mean only one thing on a screen). The lane is GOOD-tab only — scrap
     takes an explicit reason and a deliberate entry, so a control that commits on a timer has no
     business there. Any scrap quantity **requires** an explicit reason picked
     from the scrap grid (no default; see "Scrap reason picker" below for what the grid
     contains and what is sent). This is no longer a kiosk-only guardrail: the server rejects
     a positive scrap delta with no reason (and the same rule on clock-out) with **422**, so
     reasonless scrap can't be posted around the UI. The scrap tab also carries an **OPEN
     NCR** toggle (pre-selected when the chosen scrap code is material/supplier-category —
     the operator can flip it either way): confirming sends `open_ncr` and the server files an
     **IN_PROCESS NCR** for exactly this report's scrap **in the same transaction** — no hold,
     no blocker, the machine keeps running (deliberate contrast with the process-step
     out-of-tolerance quality-hold, which does hold the job) — and the success toast quotes
     the real NCR number from the response. See `docs/API.md` → Shop Floor → "Scrap → NCR on
     the production report".
   - **FINISH JOB** — reached from **Finish job** inside Record pieces. Opens the summary overlay in **finish** mode: GOOD / SCRAP tiles (naming any
     NCR filed this session), sheet runs and run time, a steps banner, a **ROUTES TO** row from the
     `next_operation` payload (the next routing step; omitted on the last operation), and — when the
     operation has tied material — the [material deduction notice](#material-deduction-notice).
     Final-entry GOOD **pre-fills at what is still unaccounted for** (received − good − scrap, off
     the server's `upstream_quantity_short`), a one-tap honest finish for an operator who reports
     at the end — **unless anyone else is on the roster**, when it starts empty (some of those
     pieces may be the crewmate's unreported work). Under
     [owner ruling 1](#short-count-owner-ruling-1-2026-11-05) the overlay never lets a short count
     close: when the entry would leave units unaccounted it shows an amber **SHORT n** tile (`· RUNS`
     on a nest) and a status panel — *"n of m not yet accounted for — record finished pieces, report
     lost pieces as scrap, or leave Op N open"* (plus *"n never reached it — closed short upstream."*
     when an earlier stage closed short) and *"Pieces never started? They are not scrap — clock out
     and keep Op N open, and ask a supervisor to lower the quantity."* — with a **Report n as scrap**
     button that fills the scrap field and brings up the required reason grid, and the COMPLETE
     button stays disabled while short (its `aria-describedby` points at the panel). The one-tap
     fill is **withheld** while a crewmate is clocked in (*"Some of these may still be with
     {names}, who have not reported yet."* — their pieces are not scrap) and on a **pooled** job whose
     earlier operation already declared the loss (`upstream_short_uncredited`: *"n were already
     closed short at an earlier operation, but this job's operations are not sequenced … Do not
     report pieces you never received as scrap — ask a supervisor to turn on Sequential
     operations."*); scrap the operator really made can still be keyed. When the queue row's roster
     shows anyone **else** clocked in and the finish would close short, COMPLETE is disabled with
     *"{names} still clocked in — they must clock out with their count first"* and the leave-open
     row takes the primary look. The overlay's **Clock out · leave Op N open** row switches it to leave-open mode
     at any time, short or not (and **Complete Op N instead** switches back).

     Confirming clocks out first (`POST /shop-floor/clock-out/{id}` with the final good). Scrap that
     **covers a short** rides the close instead — `POST /shop-floor/operations/{id}/complete` with
     `quantity_scrapped` and its reason — because the close re-checks it against what is still
     unaccounted under the row lock and refuses an over-statement from a stale screen (a crewmate
     reported pieces since the overlay opened), where the clock-out cannot tell that from
     legitimate replacement scrap; only an entry that is a **full good count** on its own carries
     its scrap on the clock-out. Then: when the clock-out's `operation_status` is `complete` — a full
     good count completed the operation on its own — the kiosk is done and calls no `/complete`
     (that call used to come back "already complete" and turn every full count into an error
     toast); if scrap was being held for the close, it says the operation completed with the pieces
     already recorded and that scrap was **not** recorded. When the clock-out flagged missing step
     records it opens the steps view; otherwise it calls `/complete` with **no quantity**
     (`{source: "kiosk"}` plus any covering scrap) — the floor verb is a close that books the
     recorded good. The overlay's SHORT figures follow the live active job while it is open. A
     refusal of the clock-out itself (nothing landed) renders **inline** in the overlay, which stays
     open with the entry intact — e.g. *"Op 20 is already complete; clock out with 0 pieces…"* when
     the office closed the operation while the operator was still clocked in; set GOOD to 0 and keep
     it open. A scrim tap or Escape while the request is in flight does not close the overlay under
     it. If the clock-out lands but the close is refused, the kiosk says so and names the next step
     — *"Clocked out, but completing failed: … — Op N is still open; clock in and Complete again, or
     ask a supervisor."* — labor is closed either way. When scrap covering the short rode that
     refused close (the clock-out carried 0), the message says so — *"Clocked out, but completing
     failed (the n scrap was not saved): …"* — as the crew station does. On a **draft or held** work
     order (the queue row carries `start_blocked_reason`) the floor cannot clock back in, so the next
     step names the way out that exists, which differs by refusal. **Held:** *"Op N is still open;
     ask a supervisor to complete it from the work order page."* — never "resume it": the running
     operation is closable as it stands. **Draft:** *"Op N is still open; ask a supervisor to release
     the work order first — then it can be completed here or from the work order page."* — neither
     office surface offers Complete on a draft (the Work Order page hides it; the operations popup
     says to release first), so the work-order-page advice alone would dead-end. Any other refusal
     (e.g. terminal) gets *"Op N is still open; ask a supervisor."* and names no button. Draft vs held
     is read from the row's `work_order_status`, else from the server's reason text
     (`utils/startBlock.ts` → `startBlockKind`, the one copy shared with the crew station). Whether
     an entry is a full good count (so its scrap rides the clock-out) is the overlay's **own**
     reading of the live job it renders, handed to the kiosk with the confirm — never recomputed from
     the snapshot the overlay opened on, so a crewmate's report that lands while it is open cannot
     strand a real replacement scrap on a close that never runs. A completion refused with **409
     `STEPS_INCOMPLETE`** (required process-sheet steps missing conforming records) opens the steps
     view with the outstanding steps rendered inline (see
     [Process steps](#process-steps-process-sheets-capture)).

     The overlay carries the same **`+1 +5 +25`** (plus **FULL NEST n**) quick-add row as the report
     overlay — `components/kiosk/quantityQuickAdds.ts` is the single definition behind both, so the
     two rows can't drift. Two differences are load-bearing rather than cosmetic: the row applies to
     **GOOD only** (never scrap — it is captioned, each button names its target, and a tap re-points
     an open scrap numpad at good so the next digit can't land in the field the operator just left),
     and it is bounded by what clock-out will accept: the operation's **good ceiling**
     (`quantity_good_ceiling` — the target, less anything an upstream close declared short) less the
     good already recorded. Clock-out refuses **400** past it, so the row goes **disabled** once the
     field is there (captioned `QUICK ADD TO GOOD · MAX n`, or `· OPERATION IS ALREADY AT ITS TARGET`
     when nothing remains); recording MORE than that is an office over-count, not a tap here. When
     the queue holds a next job the finish CTA chains it — skipping any job carrying a
     `start_blocked_reason` (draft or on-hold work order) — and only after the operation actually
     closed (by the clock-out or by `/complete`) does the kiosk attempt clock-in to that job; a
     refusal is surfaced verbatim (non-optimistic) with the operator landing on the queue.
   - **HOLD** — a required blocker-category grid (material missing, machine down, tooling
     missing, quality hold, …; two-line reason tiles) plus an **optional note** field (sent
     as the blocker note whenever non-empty, any category), then
     `PUT /shop-floor/operations/{id}/hold` at `medium`
     severity. A kiosk hold files the same structured `WorkOrderBlocker` a supervisor would.
     What lifts it again is the **ON HOLD** queue section below.

   Beside HOLD sits **SUGGEST** (Unit Change Log PR 5a) — a suggestion to engineering about the part
   this job builds, **not** a hold: production keeps running, so the operation's status, the clock-in
   and every labor record are untouched and the queue is not refreshed. The overlay restates the job
   and takes an optional title, the suggestion itself and (PR 5c) an optional **photo**, and Send posts
   `POST /shop-floor/operations/{id}/change-suggestions` as the signed-in operator (a badge-only
   session may suggest). A photo goes up first, under the same session, to
   `POST /shop-floor/operations/{id}/change-suggestions/photo` (an image up to 10 MB, stored as a
   quality record on the work order) and the suggestion names it as `photo_document_id` — a separate
   evidence link, never the entry's drawing; the server links only the same person's photo from the
   same job. A retry after a failed send reuses that upload rather than storing a second copy;
   picking a different picture is a new submission (fresh idempotency key). The server derives the part, work order, unit #, component, BOM line and
   laser nest from the operation, so nothing else is picked here. A job with no part to suggest
   against (a part-less laser job whose operation names no component) is refused **409** *"…Tell a
   supervisor."*. Non-optimistic: success toasts the entry's `CL-` label and returns to the queue; a
   refusal stays in the overlay verbatim with the typed text intact. One idempotency key
   (`request_key`) is minted per open and re-sent on a retry of the same words, so a re-tap after a
   lost answer returns the suggestion already recorded instead of a second one; editing the words
   after a failed send takes a fresh key. Disabled offline. The office answers it on the part's
   Change Log tab (`docs/API.md` → Parts → "Suggesting from the kiosk"). The new suggestion notifies
   Admins, Managers and Engineering-grant holders (never Supervisors). The engineer's response reaches
   the author through the notification bell at a desk and, since PR 8, on the kiosk itself: the
   operator's own suggestions and the office's answers sit behind a **My suggestions** chip in the
   header (see [My suggestions](#my-suggestions-unit-change-log-pr-8)). The kiosk still shows no
   change-log thread or comments (`docs/API.md` → Parts → "Notifications, Action Inbox and comments").

   Beside and below the primary verbs the panel carries two **lower-emphasis** actions —
   deliberately styled apart so they can't be tapped by mistake:
   - **CLOCK OUT · KEEP OPEN** (owner ruling 1) — end this session with the pieces finished so far
     and leave the operation open for the next shift. It opens the same overlay as Finish job in
     **leave-open** mode, with GOOD pre-filled at **0** (the operator enters only what they finished
     this session, so walking away can never invent good pieces; switching from finish mode resets
     an untouched prefill with the hint *"Enter the pieces you finished this session"*). Confirm
     posts the clock-out only — never `/complete` — toasts *"Clocked out — Op N left open (n not yet
     accounted for)"* and never chains the next job. One honest exception the overlay states up
     front: a **full good count** still completes the operation on clock-out whichever verb was
     chosen (*"That is the full count — clocking out completes Op N."* — judged on the server's hard
     good ceiling), and that completion consumes the operation's tied material like any other, so
     the material notice appears in this mode exactly then. Always available — walking away must
     never require claiming the operation is finished. The button is 48 px tall.
   - **CORRECT OVER-COUNT** — opens a touch `KioskCorrectionScreen` (digits-only keypad, **no
     minus key**, plus a **required** correction-reason tile from a set **distinct from the scrap
     grid** — "Double-counted", "Scanned twice", "Wrong qty entered", "Mis-key / typo", "Wrong
     job", "Other"). Confirm posts `POST /shop-floor/operations/{id}/reduce-production` with
     `{quantity_delta, reason, source: "kiosk"}`. This **removes good pieces the operator
     OVER-reported** on the job they are actively working — a **miscount fix, not scrap** (nothing
     moves to scrap). What it can/can't do is enforced server-side, not in the UI: it only walks
     back **the operator's OWN unapproved labor** on the operation — their open clock-in first,
     then their own **earlier unapproved sessions**, newest-first (still never another operator's
     count, still never **approved** labor — a signed-off count needs a supervisor), only
     **before** the operation/WO is complete (a complete op/terminal WO is refused **409** "ask a
     supervisor"), and only up to what they recorded on the operation (**400** otherwise). Every
     walk-back is tamper-evidently audited with its reason. Like every kiosk verb it is
     **non-optimistic** — the count never moves locally; the screen keeps the entered quantity and
     renders the server's refusal verbatim as a prominent **inline alert** on the correction screen
     itself (not a toast), so the operator reads exactly why it was refused (see `docs/API.md` →
     Shop Floor → "Over-count correction").

**Scrap reason picker — company codes vs. legacy grid (Lean Phase 1).** What the required
scrap grid contains depends on whether the company has **active scrap reason codes** (the
tenant vocabulary behind `GET /quality/scrap-reason-codes` — see `docs/API.md` → Quality):
- **Codes mode** (one or more active codes): the grid renders the company's codes as
  "CODE — Name" tiles in display order; the tapped code is sent as the write's
  **`scrap_reason_code_id`**, plus an **optional** free-text "Detail" line sent as
  `scrap_reason` (narrative alongside the code).
- **Legacy fallback** (no active codes): the grid is the old hardcoded shop-standard reason
  list (no free text), sent as `scrap_reason` — companies that haven't adopted codes keep
  the pre-existing flow unchanged.

The single-operator kiosk fetches the codes at badge login (`GET /quality/scrap-reason-codes`,
**fail-soft**: a fetch error falls back to the legacy grid rather than ever blocking scrap
entry on the floor); the crew station gets them off its queue payload instead (see
[Crew station mode](#crew-station-mode-kioskkiosk1stationid)). Either a code or non-blank
text satisfies the server's scrap-requires-a-reason rule.

**What operators cannot do.** No overrides: backend gating (operation sequence /
predecessor not complete, on-hold, a work order that is not released or is on hold,
optimistic-lock 409s, qualification warnings, no-labor-recorded) is
surfaced **verbatim** in the error toast and never suppressed or retried around. There is
no resume-from-hold, inspection, or labor-approval verb on the kiosk.

**Completing needs somebody to have clocked in.** `POST /shop-floor/operations/{id}/complete`
refuses an operation carrying **no time entry at all** with **400** — *"Clock in to this
operation before completing it — no one has clocked in to it yet."* Neither kiosk flow can
trip this in normal use, and that is by design rather than luck: the gate asks whether the
**operation** has any labor on it, open **or closed**, not whether the caller is clocked in
right now. The single-operator COMPLETE clocks out first and completes second (its entry is
closed by then), and the crew station's signing badge often holds no entry of its own while
it auto-closes the crew's. What the gate stops is an operation closed that nobody ever
worked — reachable from the operations list when a job's items all
sit READY together (see "Routings and parallel work orders at clock-in" below). The scanner resolver reports
the same blocker, so a scanned traveler and the endpoint say the same thing. The office verb
`POST /work-orders/operations/{id}/complete` is deliberately exempt — desk cleanup of
never-clocked work stays a supervisor/quality call. See `docs/API.md` → Shop Floor →
"Shop-floor completion requires a labor record".

**Queue order and the RUN chip.** Both kiosk modes list the work center's queue in the order the
server returns it — the kiosk never re-sorts client-side. That order is:

1. jobs of work orders in the planner's **work-order plan** (Dispatch Board → Work orders view,
   `/dispatch`), in plan order — each planned work order's jobs stay together as one block, and
   inside a block they follow the planner's operation order. A work order that is **on hold** drops
   out of this group (as does a pending or held job of a planned one), so a held job never reads
   "RUN 1";
2. then jobs a manager ranked on a machine column (Dispatch Board → Machines view), in rank order;
3. then everything unranked, by work-order priority, then due date, then operation sequence.

A work order that is **on hold** keeps none of its ranks while the hold stands: its jobs drop out
of groups 1 **and** 2 into group 3 and carry no `RUN n` chip, even when the planner had ordered its
operations or a manager had ranked them on a machine column. The stored order is kept, so lifting
the hold puts the jobs back where the planner left them, chips included, with nothing to redo.

Jobs in groups 1 and 2 carry a `run_order` and render a **`RUN n`** chip (`KioskRunOrderChip`) on
the queue card and the crew job card, numbered 1..N with no gaps. Unranked jobs therefore always
sort **after** every ranked job, and carry no chip. With no work-order plan set, the order is exactly
what it was before the plan existed. The rank is
**advisory**: it tells the operator what the shop wants run next, but **any** queued job can still
be started. The rank itself never gates a clock-in; the backend gating (sequence /
predecessor, on-hold, a draft or on-hold work order, locks) stays the only thing that refuses one, still surfaced
verbatim as described above. Moving an operation to a different machine clears its machine rank; it
lands at the bottom of its own work order's block at the new machine when that work order is in the
plan, otherwise unranked at the tail of the new work center's queue until a manager re-ranks it
there. When the planner's change alters a machine's order, the floor is told on screen — see
[Dispatch notice (RUN NEXT strip)](#dispatch-notice-run-next-strip). This order
is not kiosk-only: the desktop shop-floor pages (`/shop-floor` "Time Clock" and
`/shop-floor/operations` "Operations") render the same server order verbatim and reuse the same
chip (`KioskRunOrderChip`, compact `size="sm"` — one implementation, do not fork), so an operator
sees one queue order everywhere: kiosk, crew station, desktop, and the manager's Dispatch Board.
Full ordering rule and the endpoint contract: `docs/API.md` → Shop Floor → "Dispatch run order" /
"Queue ordering" / "Desktop parity".

**Routings and parallel work orders at clock-in.** Whether earlier operations of a work order block
later ones is that work order's own setting (`sequential_operations`, set in
the office app on the work order):

- **A sequenced routing** — the default for every work order created since this shipped — unlocks one
  step at a time. An operation appears on the queue only once **every** earlier-sequence operation of
  that work order is complete (or skipped — a step a supervisor took off a released job, which never
  appears on the queue itself), its own work center included. A 4-operation weld assembly whose first
  three steps sit on one weld cell (Skid Fit → Wall Fit Up → Accessory Fit Up → Weld Out) offers the
  floor exactly one of them at a time, so the build order survives.
- **Sequential operations off (parallel)** — what every work order that predates it carries, and
  what a batch job wants — puts every operation of the work order on the queue together, on **every**
  work center, startable in any order: a work order carrying ~18 press-brake items as one operation
  each shows all 18 at once, and a brake-and-roll job shows its roll steps beside its brake steps.
  **No exceptions** — not even a hold: an ON_HOLD operation stops only itself, and its siblings stay
  on the queue and startable. To take the whole job off the floor, put the **work order** on hold.

**Changed 2026-11-30 (owner decision).** Sequential-off used to free only operations that shared a
work center; operations at a **different, downstream** work center still waited for their
predecessors. A brake-and-roll job's roll steps on BND-01 sat waiting behind its brake steps on
BRK-01 with sequencing off, and a held item used to hold every later item of the job; off now means
fully parallel with no hold exception (hold the work order to stop the job). An open work order picks
up the change on its next office/shop-floor read (see below).
**Laser-cutting WOs ignore the setting entirely** — they are always pools, and a held nest does not
hold its siblings (see "Laser nests at clock-in" below).

**If the queue disagrees with the office screen, open the work order in the office app once.** Promotion
runs at work-order release, at each operation completion, on operation resume, and on the reconciling
office/shop-floor reads — **not** on the kiosk queue read. So both of these need one office/shop-floor
read before the kiosk agrees:

- **A job showing one item of many.** A work order released *before* the pooling rule shipped cannot be
  released again, so it keeps the old one-at-a-time promotion until something reconciles it.
- **A job whose sequencing setting was just changed.** Switching a work order **to a pool** re-promotes
  the rest of its items on the next reconciling read. (Switching it **to a routing** takes effect
  immediately — the office app pulls the now-forbidden items back off the board as part of the change,
  and refuses the change outright if work is already under way out of sequence.)

Loading the work order on the Work Orders page (list or detail), or the desktop `/shop-floor` dashboard
or operations list, repairs it permanently and the kiosk reflects it on the operator's next poll.
Refreshing the kiosk alone will not fix it. Nothing else is needed — no re-release, no re-import, no
admin action.

One consequence worth knowing on the floor: **on a parallel work order, holding one item does not
stop its siblings** (since 2026-11-30). While item 3 of a batch is ON_HOLD the other 17 stay on the
queue and can still be started. To stop the shop building past a problem, put the **work order** on
hold — a held work order refuses every start. On a sequenced routing a held step still blocks every
later step, simply because it is not finished. A held laser **nest** never blocked its siblings.

A hold gates **starting**, not **finishing**. An operator already clocked in when a hold lands
can still clock out, and a clock-out whose good count covers every unit that reached the operation
completes it and consumes its tied material — `POST /shop-floor/clock-out/{id}` carries no predecessor or ON_HOLD
check. So a hold stops the *next* start, not the one on the machine. Don't read the containment as
stronger than that when a problem is found mid-run.

**Laser nests at clock-in.** A laser-cutting WO is a **dispatch pool**: every nest operation is
created READY, so all of a package's nests appear on their work center's queue at once, and
operators may run them in **any order** — laser WOs are exempt from the sequence/predecessor gate,
even when a package's nests are spread across different lasers (see `docs/API.md` → Laser Nests →
"Laser WOs are dispatch pools"). A manager can still rank nests on the Dispatch Board; as
everywhere else, that only orders the queue and shows a `RUN n` chip — it never gates which nest an
operator picks up. For laser-cutting operations the kiosk surfaces the active nest at
all three touch points so the operator can confirm the right sheet before cutting: the queue card
(`KioskQueueCard` — CNC#/nest name, the nest's assembly / unit part number when `nest_units` is
set, `completed`/`planned` runs, material•thickness, and a **PDF**
chip when a reference PDF is attached — tapping the chip opens the full-screen
[drawing / nest viewer](#drawing--nest-viewer) on the NEST tab without also firing the card's
clock-in confirm), the clock-in confirm card, and the running panel's nest strip (CNC#/nest,
material · thickness · sheet size, sheet-run count, and the **VIEW NEST** button into the same
viewer). The data is the `laser_nest` object that
`GET /shop-floor/work-center-queue/{id}` puts on each queue row and `GET /shop-floor/my-active-job`
puts on the active job — `null` for non-laser operations, and a soft-deleted manual nest never
appears (see `docs/API.md` → Shop Floor → "Laser-nest payload on operator reads" for the full
shape). The optional reference PDF is fetched **inline** through the fence-safe
`GET /shop-floor/documents/{id}/inline` on kiosk surfaces (the old `GET /laser-nests/{id}/document`
route remains for desktop callers); there is no approval workflow, and it never gates clock-in.

**Nest parts lines (Unit Change Log PR 6b, owner decision Q1, 2026-12-10).** Under the nest strip,
the single-operator kiosk and the desktop shop-floor / dashboard nest panels
(`LaserNestOperatorPanel`) list the parts the program cuts: find number, the **controlled** part
number and name, and the quantities (`×n/sheet` when the program's pieces divide exactly by its runs,
else the pieces across all runs, plus the job total). The data is the `parts` list on the same
`laser_nest` object. The crew station's open job shows one CNC strip instead of this panel, so the
parts list is not repeated there; **View nest** still badge-gates the drawing. What it deliberately does **not** show, decided server-side so no screen filters:

- **Only confirmed links.** A row the server merely proposed, or one nobody has matched, never
  reaches a floor screen — a planner confirms it first (import review or the office **Unmatched Nest
  Parts** worklist).
- **Never the raw reference text** read from the PDF (a DXF file name); the payload has no key for
  it.
- **Nothing when the PDF is hidden.** The lines were read out of the nest PDF, so they follow the
  PDF's visibility exactly: a nest with no PDF, or a PDF this reader may not open, sends `[]` and the
  panel draws nothing. An unattended crew-station tablet on its station token sees `standard` PDFs
  only, so it shows the lines of those nests only.

A text-less (scanned) nest PDF has no parts table and so no lines, unless a planner ran the explicit
AI read of it (PR 6d) — its rows are stored only as proposals, so they reach this panel only after a
planner confirms each one. See `docs/API.md` → Shop Floor → "Laser-nest payload on operator reads".

## Short count (owner ruling 1, 2026-11-05)

A short count at operation completion is **reported as scrap with a reason, or the operation stays
open** — it is never closed at the counted quantity. The server is the arbiter
(`POST /shop-floor/operations/{id}/complete` refuses **409** and writes nothing while any received
unit is unaccounted; see `docs/API.md` → Work Orders → "Short count at completion"); every floor
surface makes the same arithmetic visible before the tap, from the server's own figures
(`upstream_quantity_short`, `quantity_good_ceiling`, `quantity_unaccounted` on the queue row and
my-active-job — `frontend/src/utils/shortCount.ts` transcribes only the per-operation arithmetic and
a parity test holds it to the Python):

- **Nothing closes a short on its own.** A clock-out completes an operation only on a full **good**
  count of the units that can reach it (the hard ceiling — a stage short only by soft component feed
  is closed by an explicit COMPLETE, so replenished components can still be recorded); scrap never
  counts there, so an operator who scrapped two and is re-running replacements is never closed out
  from under them, and the desktop / phone cards keep **+1** until the good ceiling even after scrap
  has accounted for every piece. Every short close is an explicit
  COMPLETE by a named person — the single-operator kiosk, the desktop page's
  **Complete Op N after checking out**, or the office. The crew station has no Finish job or
  Complete verb: a short count stays open until recorded good reaches the required quantity
  or a supervisor closes it from the office.
- **Units never started are not scrap** (scrap consumes material). Leave the operation open and ask
  a supervisor to lower the work order's quantity (refused below what any stage already accounted
  for) or a nest's planned runs.
- **What reached the operation.** On a sequential routing, a stage closed short upstream lowers what
  the next stages can receive: the SHORT readout counts only what reached this operation, and the
  screen says how many *"never reached it — closed short upstream."* A component part's own stages
  always pass that credit along; on a **pooled** work order the whole-order stages do not. A later
  stage there must **not** report units it never received as scrap (that records the same loss twice
  and consumes material for runs that never happened): the screen and the close's refusal say so,
  and the remedy is a supervisor turning **Sequential operations** on (Work Order detail) before that
  stage closes.
- **An operation left open short holds the routing.** Later operations at other work centers stay
  off the board until it closes, and on a sequential work order so does every later operation at
  its own work center. That is the intended consequence of ruling 1: the shop either accounts for
  the pieces or a supervisor re-plans the quantity.
- **A crewmate still clocked in.** A short close clocks everyone still clocked in out without
  counting pieces they have not reported, so the single-operator overlay refuses it while the roster
  shows anyone else (they clock out with their count first). The crew station has no short-close
  confirm: signing out leaves remaining quantity on the job.
- **Serialized work orders** with required per-serial step records cannot close short yet (a
  scrapped serial has no step record and must never be given one): the close is refused 409 and a
  supervisor decides. Never record steps for a part that was scrapped.
- **No NCR and nothing automatic.** "Report n as scrap" only fills the scrap field the operator then
  confirms with a reason; filing an NCR stays the operator's explicit OPEN NCR toggle on REPORT
  PRODUCTION. A standing API token may not report scrap or close work short at all (403, owner
  decision 2026-11-07: a scrap count is quality evidence someone has to have seen). The kiosk and the
  crew station are people — a crew badge's scoped token is not an API token — so nothing here changes
  for them.
- **Scrap found after a close.** A completed operation refuses a clock-out carrying pieces (clock
  out with 0) and tells the operator to tell a supervisor about the extra pieces. What the
  supervisor can do depends on the case: scrap can be added to a completed operation only into
  pieces still unaccounted, so on a live work order, good pieces later found bad are corrected by
  lowering the good count (Correct count, reopening the operation — an operation nobody clocked in
  to included) and closing it again with the scrap; on a complete / closed / cancelled work order
  nothing at the operation can be corrected, and the bad pieces are recorded as a nonconformance
  (NCR) instead. Scrap from extra runs nobody recorded before the close has no door once the
  operation is complete — an open owner question (see `docs/API.md` → "Correcting a completed
  operation").
- **The desktop pages follow the same rules.** The desk Time Clock's **Clock Out** starts Quantity
  Produced at **0** — the pieces finished this session, like KEEP OPEN here — never at the remaining
  quantity, which was a full count that completed the operation (or a 400 above the good ceiling).
  The Operations page's **Check Out** judges against `my-active-job`'s figures when the operation is
  not on its loaded list (the "checked into" banner, My Work), and on a pooled job whose earlier
  operation already declared the loss its hint shows the same *"… were already closed short at an
  earlier operation …"* warning and *"Check out and leave it open."* instead of suggesting scrap.
  When the scrap covering a short rode a close that was refused after the check-out landed, its
  message adds *"(the n scrap was not saved)"*.

## Job instructions on screen

Before 2026-08-14 the kiosk rendered **no planning free text at all**. A "Unit #" the owner typed
into a work order's Notes field was invisible to the welder at the crew station — the note existed,
the operator could not reach it, and the only fix was walking to a desk. The kiosk now shows the
job's written guidance wherever it shows a single operation.

**The five fields**, in the order they render, labeled in shop language so an operator can tell
work-order-level authority from operation-level:

| On screen | Payload key | Where the office types it |
| --- | --- | --- |
| **Job Notes** | `work_order_notes` | Work order → Notes |
| **Special Instructions** | `work_order_special_instructions` | Work order → Special Instructions |
| **Operation Detail** | `operation_description` | The operation's description |
| **Setup** | `operation_setup_instructions` | The operation's setup instructions |
| **Run** | `operation_run_instructions` | The operation's run instructions |

They ride the reads the kiosk already makes — every `GET /shop-floor/work-center-queue/{id}` row
(queue **and** `held`) and every job on `GET /shop-floor/my-active-job` — so there is no extra call
and no new permission. Each value is the stored text **verbatim** or `null`; whitespace-only comes
back `null`. Line breaks and leading indentation survive (they are layout in a numbered
instruction), and the text is rendered as **text, never HTML**. See
[docs/API.md](API.md) → Shop Floor → "Written job guidance on operator reads" for the payload
contract.

**Where an operator sees them.** One component (`KioskJobNotes`) renders all three surfaces, so they
cannot drift into showing different subsets:

- **Crew station → Job detail** (tap a queue card). The block sits under the WO / part / op header
  and **above the crew roster** — it is what the operator opened the job to read. Each field is a
  one- or two-line strip. **More** appears only when that field's text overflows, and expands just
  that field. The station bar compacts while a job is open, and the CNC number is one strip (number,
  nest, material, thickness, sheet, a replaced nest's revision, and **View nest**) rather than a
  second card, so Join / Leave, Record pieces, Hold / Need Help, Suggest, and Back to jobs
  stay on a portrait tablet (800×1280 and 768×1024) without scrolling the page. A long CNC
  number or nest name truncates first, so an ordinary sheet size stays fully visible. A sheet
  size wider than about 40% of the row ellipsizes rather than pushing **View nest** off the row.
  Offline, dispatch, and unsaved-piece notices scroll with the job card, so a banner
  cannot push Hold, Back to jobs, or that keypad off the locked screen. The action grid stays
  put. Join / Leave, Record pieces, Hold / Need Help, Suggest, Back to jobs, View nest,
  Lock station, and a note's More control stay at least 48px. Record pieces auto-finishes
  the step when recorded good reaches the required quantity.
- **Single-operator kiosk → the CLOCK IN? confirm card.** Under the quantity line, above the
  laser-nest panel, so the guidance is readable *before* work starts. Same one- or two-line strips.
- **Single-operator kiosk → the running-job hero** (still clocked in). Compact size, above the
  process-steps row, still a short block that scrolls inside itself. Deliberately still on screen
  after clock-in: a note that vanishes the moment work starts is useless.

A job with no written guidance renders **nothing at all** — no heading, no empty panel — so those
jobs look exactly as they did before. The **held** card is not one
of the three surfaces: it still shows only the hold reason and RESUME (the keys ride held rows on
the wire because held rows are built from the same job-card helper).

> **Expect the three operation-level fields to be empty on most jobs.** Nothing in the app edits an
> operation's description / setup instructions / run instructions after the work order exists. The
> only writer is the work-order **create** form — which pre-fills them from the routing when the WO
> is built from one — and the app's two callers of `PUT /work-orders/operations/{id}` (the Dispatch
> Board and the WorkOrderDetail nest reassignment) send only `{work_center_id, version}`. The API
> accepts all three fields on that endpoint; there is simply no screen that sends them. So unless a
> job came from a routing that carried instructions, what an operator actually reads is the two
> **work-order-level** fields — and those *are* editable after creation, from the Notes / Special
> Instructions editor on the work-order detail page.

### Disclosure: this free text does reach a crew station

**Owner decision, 2026-08-14 — recorded here because it is an exception to the rule stated under
[Held work and RESUME](#held-work-and-resume).** The five guidance fields are free text and they
**are** sent to a station principal: the crew station's queue poll authenticates with the 24-hour
shared-PIN **station** token, so this text renders on an unattended, PIN-unlocked tablet with no
operator identity and no idle station logout. That is the point of the feature, not something that
slipped through. This is office-authored **planning** text whose entire purpose is to reach the
person doing the work, and the crew station is precisely the screen that could not see it — sending
the guidance only to a badged operator session would have left the reported bug unfixed. (The
running-job hero reads `GET /shop-floor/my-active-job`, which takes a user session — a desktop login
or the crew station's five-minute badge-minted operator token — so that surface always has an
identified caller.)

**This does not reopen the blocker rule.** A hold blocker's `note` and `title` are **still withheld**
from that same station principal (keys absent, not blanked), and that is deliberately untouched. The
two are different categories of text with different authors: a blocker note is operator-authored
**mid-incident**, about a problem, and reads like "NCR-1042 cracked welds, ACME rejected the lot" —
customer names and quality findings, exactly the class the wallboard withholds; the five guidance
fields are written in advance, by the office, specifically to be read at the machine. A single
backend test (`backend/tests/api/test_kiosk_operation_guidance.py`) asserts **both halves on the
same response**. Do not extend this exception to the
blocker's free text, and do not cite it as grounds for relaxing that withholding.

**The cost, stated plainly.** These fields are unconstrained free text — no vocabulary, no
server-side redaction. Work-order Notes is exactly where somebody writes *"per ACME PO 4501,
$12,500"*, and that would now be readable by anyone standing at the station. **The mitigation today
is convention about what goes in Notes, not enforcement.** The alternative — a per-station display
flag on the wallboard's `show_customer_names` pattern (server-enforced, off by default; see
[docs/WALLBOARD.md](WALLBOARD.md) → "Customer names — gated") — was considered and **deliberately
deferred**: it buys nothing until a shop actually needs a station that shows less, and a flag
defaulted off would have shipped the same invisible-note bug it was meant to fix. If the shop's
needs change, that is where to start.

## Unit # on screen

The **Unit #** is the build identity of a one-unit-per-work-order job — the weld assemblies, which
run one unit at a time. It is a **first-class field on the work order** (`work_orders.unit_number`,
migration `083`), typed on the work-order create form, supplied per draft by the work-order
template batch (`unit_numbers` on `POST /work-order-templates/{id}/use`), or edited later from the
work-order detail page, and it is **not a sixth guidance field**: it rides the operator payloads beside
`work_order_number`, **outside** `_job_guidance_fields`, whose five keys and whose recorded
2026-08-14 station disclosure are unchanged.

> **Unit # is a planning label. The SERIAL is the traceable identity.** Read this before treating
> the badge as a quality record. On a serialized work order the controlled per-unit identity is
> `serial_numbers` — validated (unique, non-empty, exactly one per unit, `count ==
> quantity_ordered`), and the thing process-sheet step records, SPC points and the CoC key on. The
> Unit # is deliberately none of that: it is free text, non-unique (a rework work order names the
> same unit as the original), editable after release, and clearable. It drives no key, no join and
> no derivation anywhere — it is display and search only.
>
> That distinction matters on screen because the Unit # renders **larger** than anything else on the
> kiosk hero and the TV tile, while the serial chips sit further down the steps panel. Bigger does
> not mean more authoritative here. If an inspector asks which unit a step record belongs to, the
> answer is the serial on that record, not the badge at the top of the card — and note that no
> quality record snapshots the Unit # it was captured under, so changing it after work is booked
> re-attributes nothing and is reconstructible only from the `audit_log` by timestamp.

This is the sequel to the section above, not a repeat of it. The 2026-08-14 guidance fix made the
Unit # **readable** but not **findable** — it was still one token in a paragraph of Notes: absent
from the queue card, absent from the work-order list, unsearchable, and impossible to put on the
shop TV, because Notes is unbounded free text of exactly the class the wallboard withholds from
unattended screens. A bounded (≤ 50 char) column is what makes all of those possible.

**Where an operator sees it.** One shared badge (`UnitBadge`) renders `UNIT 2410048` everywhere, so
the number on the kiosk and the number on the TV cannot drift into two different chips:

- **Single-operator kiosk** — the queue card, the **CLOCK IN?** confirm card, and the running-job
  hero (directly under the WO number, where the operator stares at it for hours).
- **Crew station** — the board card and the job detail screen, above the part line and the guidance
  block.
- **Held card** — beside the WO number. (Unlike the guidance block, the badge *does* render here:
  it is one bounded identifier, not a panel that could push RESUME off the card.)
- Off the kiosk it also rides the dispatch board card, the shop TV tile, the work-order list row and
  mobile card, the work-order detail hero, and the printed traveler.

A work order that tracks no unit renders **nothing at all** — no badge, no label, no gap — so those
jobs look exactly as they did before. Work orders raised before `083` keep whatever is in their
Notes; nothing parses it out, and the open jobs are re-keyed by hand. See
[docs/API.md](API.md) → Work Orders → "Unit #" and Shop Floor → "Unit # on operator and display
reads" for the payload contract.

**Batch child status.** When a unit job belongs to a batch release, the crew board card
(`KioskCrewJobCard`) and the crew job detail show Brake / Roll / Weld-sub under the unit
badge, each as complete, in progress, not started, or cancelled. The figures come from `batch` on
the kiosk job row (`work_order_batch_members` plus `work_order_operation_progress`). A
brake card does not list the unit jobs in this slice. The card does not block Weld Out:
an open brake job is visible, and start still follows `work_order_start_blocker`. See
[docs/API.md](API.md) → Work Orders → "Live batch status".

## My suggestions (Unit Change Log PR 8)

An operator who sends a **SUGGEST** sees what became of it on the kiosk, without a desk. Both
modes read one route, `GET /shop-floor/my-change-suggestions` (contract: `docs/API.md` → Parts →
"My suggestions on the kiosk"): the signed-in person's own floor suggestions (raised at a kiosk or
from the office), on live parts, in the active company. It is a pure read, writes nothing, and is
refused to every API token. Never the suggestion's description or its photo.

**Which rows.** Sent, under review and approved suggestions always; not-adopted and implemented ones
for 30 days after their last activity; at most 20, newest responses first. A suggestion loaded from
the workbook shows while it is open and is never flagged new for its sheet answer.

**Each row** shows the `CL-` label, the title (or *"Suggestion on {part number}"* when it has none
— never the first line of the description), a status chip, the part / revision / work order / unit
context, and the office's latest response: *"Response · {who} · {when}"* (Central time; the day
alone for a workbook answer) and the text, as plain text. A response written in the last **72
hours** carries a cyan **NEW** tag; the server decides that, so both modes and the desk agree, and
nothing records "seen". The chips (`components/kiosk/kioskSuggestionStatus.ts`):

| Status | Chip |
|---|---|
| open | Sent (blue) |
| under_review | Under review (amber) |
| approved | Approved (green) |
| rejected | Not adopted (grey) |
| implemented | Implemented (green) |

**Implemented** is the floor's only signal of that close: marking a suggestion implemented notifies
nobody.

**Single-operator `/kiosk`.**

- **Header chip.** *"My suggestions · n"* in cyan between the operator block and Log out, `n` being
  the open count (sent + under review + approved, so it can be higher than the office's "Open
  suggestions" count, which leaves approved out). An amber dot means a new response. Hidden when the
  operator has no rows. Tapping it opens the **My suggestions** modal (`KioskModal`, cyan edge),
  which refetches the list and shows the full response text.
- **Strip.** *"Engineering responded to CL-0042 — View"* (with *"and n more"*) when a response is
  new. It sits **below** every other strip (offline, one-tap, idle countdown, clock prompt, dispatch
  notice), never in place of one, and is hidden behind the doc viewer. It names the entry only: the
  response text is read in the modal, never on the strip. **×** dismisses it for this sign-in only
  (in memory, no browser storage): a different operator signing in brings it back, a workstation
  change does not.
- **Polling.** Read on sign-in and every **60 s**, paused while the doc viewer is open. A failed read
  keeps the last list and does not touch the Online/Offline chip (the queue poll owns it). An answer
  for the previous operator that arrives after a sign-out is dropped, so one person's list never
  lands on the next person's screen, and so is an older answer that lands after a newer one (a slow
  poll behind the refetch the modal fires on open).

**Crew station.** A **Your suggestions** section on the badge's "My jobs" sheet, read once per scan
with the badge's own token; the response text only for a badge minted with its PIN. See
[What the crew sees and does](#what-the-crew-sees-and-does).

## Dispatch notice (RUN NEXT strip)

Dispatch Board v2 made the board live: a planner's save reaches every machine's queue on the next
poll. Because a queue that reshuffles silently under an operator is worse than one that never
changes, every floor screen that shows a machine now says so when a **planner** changes that
machine's order. A notice is written per machine whose order actually changed — by the work-order
plan, a work order's operation order, a machine column rewrite, or an operation moved onto or off
the machine. Nothing else writes one: no notice for completions, holds, priority or due-date edits,
or a save that changed nothing (contract: `docs/API.md` → Shop Floor → "Floor dispatch notices").
Only those planner routes can write a notice — the general `POST /operational-events/` refuses the
notice's event type — and a stored row that is future-dated or malformed is ignored by the read
(the machine shows its newest valid notice, or none) rather than breaking the screen's poll.

**Where each screen gets it** — on the poll it already makes; the server reports only the newest
notice per machine from the last 12 hours:

| Screen | Source |
|---|---|
| Single-operator kiosk | its queue read's `dispatch_notice` (this machine) **plus** `my-active-job`'s `dispatch_notices` (every machine the operator holds an open labor entry on), de-duplicated by notice id |
| Crew station | its station-token queue read's `dispatch_notice` |
| `/shop-floor/operations` (ShopFloorSimple) | `my-active-job`'s `dispatch_notices`, plus — when filtered to one machine — that list's `dispatch_notices` (or the queue read it falls back to) |
| `/shop-floor` (ShopFloor) | `my-active-job`'s `dispatch_notices` |

**What it says.** One strip per machine (`components/kiosk/DispatchNoticeBanner.tsx`, shared by all
four screens; the decision logic is `hooks/useDispatchNotice.ts`):

- **The job to run next changed** → an amber strip, announced (`role="alert"`):
  *"RUN NEXT: WO-1234 · Unit 7 · Op 20 Bend — moved up by Jon W. 10:34 AM"*. A job that arrived by
  a machine move reads *"moved to this machine by …"*; a queue that is now empty reads
  *"RUN NEXT: nothing queued here now — changed by …"*.
- **Only the order behind it changed** → a calmer panel strip (`role="status"`):
  *"Queue order updated by Jon W. 10:34 AM — your next job is unchanged"*.
- Every card the change moved ahead carries an amber **↑ MOVED UP** chip beside its `RUN n` chip
  (kiosk queue card and crew board card; the card's accessible name gains ", moved up") until the
  strip is acknowledged.
- **"Changed N times since you last checked"** appears only when **this device** has itself seen
  more than one distinct notice for that machine since its last "Got it". The payload's
  `updates_in_window` is a 12-hour total, not "since you checked", so it is never shown. The
  device's count covers only what it saw while polling — a screen that was off starts again at 1.
- Times are Central (`formatCentralTime`); the planner is the "First L." form the roster uses, or
  "the planner" when absent. The crew station names the machine only when more than one strip is
  up. The single-operator kiosk also names it whenever any strip shown is for a machine other than
  the station's own — including a lone strip, because `my-active-job` carries notices for every
  machine the operator has open labor on. The desktop pages always do.

**"Got it" — the acknowledgement.** It hides that machine's strip (and its MOVED UP chips) until a
newer notice arrives; nothing else changes. Who it hides it for is the load-bearing part:

- **Crew station: per device, per machine.** One shared terminal, and the board is its identity.
- **Single-operator kiosk and the desktop pages: per (user, machine).** The single-operator kiosk is
  a shared tablet, so a per-device acknowledgement would let one operator's "Got it" hide the change
  from the next operator to badge in. They see it.
- **First sighting older than 15 minutes counts as already seen**, so a tablet switched on mid-shift
  does not flash hours-old changes. The age is the payload's own `server_time` − `occurred_at`,
  never the tablet's clock; an unknown age counts as fresh.
- Stored in `localStorage` (`werco.dispatchNoticeAck.v1:…`), every access wrapped: with blocked or
  cleared site data the acknowledgement lives in memory for as long as the page stays open (a reload
  shows the strip again). A "Got it" in one tab clears the strip in another.

**Disclosure: the crew station shows it.** The notice rides the station token's own queue read, so
a PIN-unlocked shared screen displays it. That is a deliberate decision, and its bounds are
structural: the payload carries only office-authored work-order / operation identity the same
station already renders on its queue cards (WO number, unit, operation number and name, part
number) plus the **planner's** "First L." — no operator-typed text, customer name, quantity or
dollar figure — and it is built through a fixed schema, so a field added to the event later cannot
reach a station without a schema change and the test that pins the station's keys.

**Idle, lockdown and the other strips.**

- It stacks **below** the OFFLINE, unsaved-pieces and (single-operator) idle-countdown strips,
  never in place of them. When a poll fails, the last-known strip stays under the OFFLINE banner.
- It never navigates, never resets an idle timer by itself and is never a timed toast. A tap on
  "Got it" is an ordinary tap, so it counts as activity like any other.
- **Single-operator kiosk:** hidden only behind the full-screen drawing / nest viewer. Idle logout,
  sign-out and a workstation change clear what is on screen; the next operator gets their own
  acknowledgement state.
- **Crew station:** shown on every view except the document viewer, and it **survives the 90 s idle
  flow reset** back to the board — it is a strip, not a view, so the ghost-guard has nothing to act
  on. Cleared on **Lock station** and on a workstation change. A keyboard Enter on a focused
  "Got it" activates that button. The board scanner still submits when its Enter follows the
  badge characters, even if a button kept focus.
- Against an older backend the notice fields are simply absent and no strip renders.

The same change also lands in the **Notifications** inbox as `dispatch.changed` for operators
clocked in at that machine (generic text, linking to `/shop-floor/operations`; see
[docs/NOTIFICATIONS.md](NOTIFICATIONS.md)). The strip, not the inbox row, carries what to run next.

## Held work and RESUME

A held operation **stays visible on both kiosks**, in its own **ON HOLD** section below the
startable jobs. Before this it was invisible: the queue renders `QUEUE_OPERATION_STATUSES`
(READY/IN_PROGRESS) only, so an operator who mis-tapped HOLD watched the job disappear from every
screen the kiosk offers, and `resumeOperation` had exactly one call site in the whole app — a
desktop page. Recovery meant leaving the machine.

**Held work arrives on its own list.** `GET /shop-floor/work-center-queue/{id}` returns `held`
beside `queue`, plus `held_truncated` when the server's cap (`MAX_HELD_OPERATIONS`, 25) dropped
older holds — both kiosks say so rather than showing a silent subset. `queue` stays byte-identical
to what it always carried. **The list boundary is the safety property, not a flag inside the
rows**, so nothing client-side re-merges them and no code path that renders a startable job card
can reach a held row. Held rows additionally carry `startable: false` (stated, with no `true` twin
on queue rows — whether a *queued* operation may actually start is decided by the server gates at
the moment of the action, which a poll cannot honestly predict) and `run_order: null`.

`held` is **operation** holds only. A job whose *work order* is on hold (or still a draft) is not
moved here: it stays in the queue with the **WO ON HOLD** / **NOT RELEASED** chip and a disabled
CLOCK IN, and RESUME on the kiosk cannot lift it — a supervisor runs **Resume Work Order** on the
work order (see `docs/API.md` → Work Orders → "Draft and on-hold work orders refuse every start").

**An operation hold can sit under a held work order, and RESUME lifts only the operation's.**
Held rows carry `work_order_status` and `start_blocked_reason` too (one row builder), and the
server puts an un-started operation of an `ON_HOLD` job back to `READY`, so the job returns to the
queue still refused. Every floor surface says so rather than reporting it resumed: the held card
wears the same **WO ON HOLD** / **NOT RELEASED** chip; the RESUME confirm shows the server's
reason verbatim and drops its "starts the job again" sentences; afterwards both kiosks raise an
*info* toast *"WO-… operation hold lifted — &lt;server reason&gt;"* instead of a green *resumed*,
and the hold-still-open screen is headed **Operation hold lifted** with the same reason above the
blocker list. The desk **Clear Hold** pages (`ShopFloorSimple`, the Time Clock) raise the same
sentence as a `warning`. The Work Order page keeps its *hold cleared* wording on purpose — its
header already reads On Hold beside **Resume Work Order** on the same screen.

The held card is deliberately **not** a `KioskQueueCard`: it is inert markup with exactly one
interactive element, **RESUME**. A held job must never be startable, and the operator has to lift
the hold first — which is also what the server enforces.

**It shows why it stopped**, from the row's nested `hold` block:

```
hold: { held_at, held_by_user_id, held_by_name, blocker: {…} | null }
```

`hold.blocker` carries the reason — category (labelled from the same `HOLD_REASONS` vocabulary the
hold tiles use), severity, and — **on the single-operator kiosk only** — the title and the
operator's note verbatim. `hold.held_by_name` / `hold.held_at` carry who stopped the job and when.
That is what lets somebody tell their own mis-tap from a real quality or material stop placed by
someone else; without it, RESUME is a control that silently clears another person's genuine hold.

> **The blocker's free text does NOT reach the crew station.** A crew station authenticates its
> 10–15s poll with a 24-hour shared-PIN **station** token: an unattended, PIN-unlocked tablet with
> no operator identity and **no idle station logout**, so whatever the board renders is readable by
> anyone walking past it. On a station response the server omits `title` and `note` **entirely** —
> the keys are absent, not blanked, because a render-side gate would still ship the text to the
> device — and sets `free_text_withheld: true` alongside `has_note`. The single-operator kiosk runs
> on the operator's **own user session**, so it is an identified caller and keeps the full block.
>
> **This is the wallboard's rule, applied to the same class of screen.** `wallboard_service`'s
> module docstring states it for the **wallboard's own payload** — *no customer names, no ship-to
> addresses, no dollar figures, **no NCR titles/descriptions*** — and the wallboard's blocked-work
> rail has `title` and `note` in hand and deliberately emits only `wo_number` / `category` /
> `age_hours`. A held card carrying the note would disclose to that audience exactly what the
> wallboard withholds. `title` travels with `note` because it is equally unconstrained: `POST
> /work-order-blockers` takes a caller-supplied title, and the server-composed
> `_blocker_default_title` is only the fallback for a kiosk-placed hold.
>
> **It is not a blanket rule that no free text reaches a station.** Since 2026-08-14 the queue read
> carries the job's five office-authored guidance fields to a station principal — a recorded
> exception with its own reasoning and its own cost, and explicitly **not** a licence to relax the
> withholding described here. See [Disclosure: this free text does reach a crew
> station](#disclosure-this-free-text-does-reach-a-crew-station) above.
>
> **It costs the feature nothing, and the card says so rather than going quiet.** The motivating
> accident is a **bare** hold that carries no note at all, and a deliberate categorized hold is
> still identifiable from category + severity + who placed it. Where free text *does* exist, the
> crew card and the confirm overlay render *"A written note was recorded — not shown on a shared
> station. Ask a supervisor before resuming."* Silence there would read as "no reason given" and
> invite a Resume over somebody's real stop.
>
> **`has_note` covers BOTH withheld fields, not just `note`.** It is a boolean, never the text, and
> it is true when a human wrote *either* a note **or** a title that differs from what
> `blocker_default_title` would compose. It used to key on `note` alone, reasoning that
> `work_order_blockers.title` is `nullable=False` and therefore always server-composed. That was
> wrong in the one direction that matters: the title is composed only when the **caller supplies
> none**, and an office-filed blocker routinely carries its whole explanation there with an empty
> note. Those reported `has_note: false`, the card drew a bare category, and the silence read as
> "nobody gave a reason" over a hold somebody had deliberately written up. A caller who types the
> exact composed string still reads as server-composed — the safe way to be wrong, since the
> withheld text would then say nothing the category does not.
>
> The note is not fetched back post-badge either: the crew confirm overlay renders **before** the
> badge scan, and adding a post-badge re-read for one line of text would buy an extra round trip on
> the floor for something the desktop and the single-operator kiosk already show.
>
> **The resume RESPONSE is gated the same way — the device, not just the poll.** `PUT
> /shop-floor/operations/{id}/resume` returns the blockers it did not resolve, and
> `KioskBlockerStillOpenScreen` renders them on a view built to persist (an explicit tap to leave,
> bounded only by the 90s idle reset). Those titles are **not** "server-composed": `title` is the
> same caller-supplied free text withheld above, so it is omitted from `open_blockers` whenever the
> caller presents a badge-minted crew-station token (`_token_scope == "kiosk"`), with `has_note` /
> `free_text_withheld` in its place and the category as the rendered fallback. The single-operator
> kiosk runs on a normal session (no `scope` claim) and keeps the title, as does the desktop.
>
> **One seam holds by client convention rather than server construction.** A crew station holds two
> credentials at once — the 24h station token and, briefly, a badge-minted operator token — and an
> operator token on the *queue read* resolves to `principal.kind == "user"`, which would return the
> free text. The server cannot tell that request from the single-operator kiosk's. So the queue read
> must always be sent with the **station** token; `kioskStationClient.getQueue` takes no token
> parameter and reads it from storage itself, and `kioskStationClient.queueToken.test.ts` pins that
> it still does so while an operator token is live. The resume *write* has no such exposure: it must
> carry the operator token for audit attribution, and that token is exactly what the gate keys on.

> **Reason and attribution are INDEPENDENT — never gate one on the other.** There is no
> `held_by` / `held_at` column on `work_order_operations`; the server reconstructs provenance from
> whichever record the hold path wrote, and the paths differ. A hold **with** a note or a non-OTHER
> category files a `WorkOrderBlocker`, so `blocker` is populated. A **bare** hold — no note,
> category OTHER, which is exactly the accidental fat-finger case this feature exists for — emits
> an `operation_hold` event and files **no blocker at all**, so `blocker` is null while
> `held_by_name` / `held_at` still name who pressed it. Reading the attribution off the blocker
> would leave precisely that case anonymous *and* reasonless — the one case that most needs to read
> as an accident. When both records are absent the card says "no hold reason recorded": a real
> state, since the server reports what was recorded and never infers a holder from
> `operation.updated_at`.
>
> The confirm overlay's copy forks on the same fact. With a blocker it warns the hold stays
> recorded and to ask a supervisor to clear it; for a **bare** hold it says there is nothing left
> open, because there genuinely is not — sending that operator after a record that does not exist
> would be its own small betrayal.

Both surfaces confirm first, in a `KioskModal` (**not** the shared `<ConfirmDialog>`, which portals
outside `.fd-scope-kiosk` and would paint office chrome on a shop tablet). The overlay restates the
job and states that the hold stays recorded. Then:

- **Single-operator kiosk** — confirm fires `PUT /shop-floor/operations/{id}/resume` on the
  operator's own session.
- **Crew station** — confirm hands off to a full-screen **badge signature** (`crew-resume`
  `BadgeScanPanel`), then `kioskStationClient.resumeOperation(operatorToken, id)`. The station
  token is honored only by the queue read and the badge mint, so the badge-identified operator is
  the audit actor. Two steps rather than a badge-in-modal like COMPLETE: a keypad inside the
  overlay pushes its own bottom row under the fold at 768x1024.

Server-gated ⇒ **non-optimistic**. A refusal renders **verbatim**: a toast on the single-operator
kiosk, inline on the crew sign screen, and nothing in the UI moves. Three refusals exist —
400 *"Operation is not on hold"* (a supervisor got there first), 404 on a cross-tenant id, and
**409 *"This nest was cancelled; its operation cannot be resumed."*** (below).

> **RESUME restores; it does not release, and it does not resurrect.** Both guards live on the
> **write**, so every other Clear Hold surface inherits them too — the desktop `ShopFloorSimple`
> page, the desk Time Clock page and the Work Order page. They are not kiosk-only UI rules.
>
> **A cancelled nest's operation is a tombstone, not a hold → 409.**
> `laser_nest_service.soft_delete_laser_nest` parks a soft-deleted nest's operation in `ON_HOLD`
> (`OperationStatus` has no operation-level CANCELLED) and never hard-deletes the nest, precisely so
> traceability and the package's run history survive. Resuming one would undo a soft delete from the
> front end and put a laser operation with no live nest, no CNC file and a quantity its parent no
> longer counts back on the board. `dispatch_service.cancelled_nest_exists` is the shared predicate:
> it keeps the tombstone off the kiosk's `held` list, off `GET /shop-floor/operations` (the desktop
> list where Resume is offered), and refuses the resume itself.
>
> **One surface is not covered by the read half, on purpose.** The work-order responses apply no
> such exclusion, so the Work Order page's **Clear hold** button can be offered on a tombstone row
> and the 409 is the only thing that stops it — see `docs/API.md` → Work Orders → `hold_context`.
> Nothing about the kiosk changes here; it is noted so the "shared predicate" above is not read as
> covering every Resume surface in the app.
>
> **A resume never performs a release.** `PUT …/hold` refuses only COMPLETE, so a `PENDING`
> operation can be held — and the old *"`IN_PROGRESS` if `actual_start` else `READY`"* rule then let
> one tap promote it onto the dispatch board and the kiosk queue, on a `DRAFT` work order included.
> Release is the authorization step and the record of who authorized production. Resume now floors
> at `PENDING` and delegates any lift to `promote_ready_operations` — the one promotion rule shared
> by WO release, operation completion and the read-path heal — so it can only reach a state the next
> board poll would have reached anyway. In practice: started before the hold → `IN_PROGRESS`;
> `READY` before the hold on a live released WO → straight back to `READY`, net zero; `PENDING`
> before the hold, or a `DRAFT`/terminal parent, or a predecessor the work order's sequencing rule
> still counts →
> `PENDING`, and the job does **not** rejoin the queue. Both kiosks then show an *info* toast
> (*"… hold lifted — still waiting on release or an earlier step."*) rather than a green *resumed*
> that would send the operator hunting a card that is never going to appear.
>
> An exact pre-hold status is not recoverable today: there is no `held_from_status` column, and the
> two records the hold paths write (the `operation_hold` event, the blocker) are **best-effort**
> emits — not a state source a transition may depend on. Recomputing from the promotion authority
> needs no schema change; a column that records the pre-hold status exactly would be a separate,
> scoped migration.

**Resume audits as a `STATUS_CHANGE`**, carrying old→new status plus
`extra_data.transition = "resume_operation"` (the verb the generic action no longer names) and the
ids of any blocker still open. It was a prose `audit.log` row with no before/after states, which was
tolerable while one desktop page was the only caller and stopped being tolerable when resume became
a shop-wide floor verb.

**Resuming does not resolve the blocker.** The endpoint returns `open_blockers` precisely so
operation status and blocker status cannot silently diverge, and the kiosk gives that list its own
screen with an explicit exit (like the OOT `KioskNcrFiledScreen`) rather than a toast the 15s poll
would yank away. The server's blocker `title` is rendered verbatim **where it is sent** — on a
crew-station response it is withheld (see the disclosure box above) and each row falls back to its
category label, with the category dropped from the line underneath so the panel does not stutter it
twice, plus one line saying a written reason exists.

> **Known gap — the kiosk cannot CLEAR a blocker, only resume past one.** For an accidental hold
> the better outcome is resolving the blocker: that closes the record **and** resumes the operation
> as a side effect (`_resume_operation_if_no_open_blockers`) — which is how the owner actually
> recovered from the incident that motivated this feature. Resuming alone leaves a phantom blocker
> in the WO Blockers panel for someone to chase, and keeps the job counted under the dashboard's
> Blocked / on hold tile.
> The kiosk ships resume-only because `POST /work-order-blockers/{id}/resolve` is unreachable from
> **both** surfaces behind two independent gates: it requires **ADMIN/MANAGER/SUPERVISOR** (an
> OPERATOR on the single-operator kiosk, which runs on their own session, gets 403), and
> `/api/v1/work-order-blockers` sits **outside `KIOSK_TOKEN_PATH_PREFIXES`**, so a badge-minted
> crew-station token is 403 there *whatever role the badge holds*. Widening either is an RBAC /
> security decision, not a frontend one. Until then the copy tells the operator the record stays
> open and to ask a supervisor to clear it. Revisit if a shop-floor-fenced resolve ever lands.
>
> **That side effect is conditional, and the resolve response now says so** — read this before
> telling an operator "a supervisor will clear it". The resume is withheld outright whenever another
> OPEN/ACKNOWLEDGED blocker still names the operation (and when the blocker names no operation, when
> the operation is not `ON_HOLD`, or when its row cannot be loaded), and when it does fire it
> **restores rather than releases**, so it can land at `PENDING` exactly as above and leave the job
> off the board. "Resolving closes the record and clears the hold" is therefore true of the ordinary
> single-blocker case only: on a job held by two blockers, closing one changes nothing on the floor.
> `POST /work-order-blockers/{id}/resolve` and `PUT /work-order-blockers/{id}` now carry
> `operation_outcome` for that reason, and the Work Order page raises a `warning` instead of a green
> toast when the operation is still held or came off hold into `PENDING` (see `docs/API.md` →
> "Closing a blocker now SAYS what it did to the operation"). **Nothing about when the resume fires,
> or where it lands, changed** — only what the caller is told.

**Fold (2026-08-12, measured on the real pages; worst case — long blocker note AND the truncation
banner showing):** every control clears both tablet orientations. The **crew** rows are now
conservative rather than worst-case: a station never receives the note, so its card renders the
one-line *"a written note was recorded"* replacement instead of a long free-text block. Re-measure
only if a crew card grows a line.

| Control | 1024x768 | 768x1024 |
|---|---|---|
| Crew keypad bottom row (the standing rule's subject) | 619px, **+149px** | 619px, **+405px** |
| Crew resume-confirm CTA | 662px, **+106px** | 790px, **+234px** |
| Crew held-card RESUME | 740px, **+28px** | 740px, **+284px** |
| Crew held card (bottom edge) | 761px, **+7px** | 761px, **+263px** |
| Operator held-card RESUME | 642px, **+126px** | 642px, **+382px** |
| Operator resume-confirm CTA | 662px, **+106px** | 790px, **+234px** |

The **+7px** is worth understanding rather than treating as pass/fail. It is the bottom of the
*first* held card at landscape, with the truncation banner above it — i.e. one startable job plus a
banner that only appears past 25 concurrent holds. The board is a scrolling list, so a second held
card is below the fold the same way a fifth queue card always has been; that is inherent to a list
and not what the rule guards. The rule's actual subject is the fixed-height **badge screens**, where
the keypad's bottom row must be reachable without scrolling — those sit at +149px / +405px. If the
held card grows another line, re-measure before shipping it.

## One-tap `+1 PIECE`

RECORD PIECES surfaces — the single-operator kiosk's overlay, the crew station's
quantity screen, and `/shop-floor/operations` (`ShopFloorSimple`) — lead with a **one-tap lane**: a `+1 PIECE` button tapped once per finished part,
which records itself. On `ShopFloorSimple` the binding carries the operator/operation identity, **Check original pieces** stays available after the job leaves My work, and **Check Out** / **Hold** wait until a pending or uncertain batch has settled. One implementation serves all three
(`components/kiosk/useOneTapPieces.ts` + `components/kiosk/KioskOneTapLane.tsx`), and the state
machine is owned at **page** level rather than inside the screen that renders the lane — a tapped
count sitting in a subtree that Cancel, the crew station's 90 s idle flow-reset, its ghost-guard or
the single-operator idle logout is about to unmount would be silently lost production. Owned a level
up, every one of those teardowns banks the count instead.

Nothing about the write changed: it is the same
`POST /shop-floor/operations/{id}/production`, the same body, the same `source: "kiosk"` telemetry,
the same audit row, made under the same credential the surface already held.

**The tap is the commit; the window is only a way out of it.** A tap adds to a pending count and
(re-)arms a **5-second** window — a depleting bar, a seconds digit, and an **UNDO −1** control. Each
further tap re-arms it, so a run of parts coming off a machine posts as **one** additive report
(`+3`) rather than three racing requests, which is also what keeps the undo honest: whatever is
still on screen is still undoable. When the window elapses, the accumulated taps post.

**The pending count is banked whenever it CAN be, and never silently dropped when it cannot.** It
posts on the window elapsing, on leaving the
report screen (Cancel, the crew station's idle flow-reset, its ghost-guard, **Lock station**), on
the single-operator kiosk's idle auto-logout, and on page unload. The unload flush differs by
surface, deliberately: the crew station posts through its isolated fetch helper and sets
`keepalive`, so the request outlives the document; the single-operator kiosk runs on a normal
session through the shared axios client (ETag caching + the refresh-token interceptor), which cannot
set `keepalive`, and reaching around the client with a raw `fetch` would post outside the
interceptor that keeps the station's session alive. So on **that** surface the unload flush is
**best-effort** — a tablet closed mid-window may lose it. The guarantees there are carried by the
flushes that run while the document is still alive (the overlay closing, and the idle logout).

Two cases cannot be banked at all, and neither is allowed to vanish quietly:

- **It may already have landed.** This endpoint is purely additive with **no idempotency key**, so
  anything that re-sends a request whose fate is unknown counts the pieces twice — on a quality
  record, and through to FPY/OTD and tied-material consumption at completion. Only a **4xx, excluding
  408 and 425**, is treated as definitive: the server decided and wrote nothing. Everything else is
  ambiguous — no status at all (a dropped connection, an aborted `keepalive`), and **every 5xx**. A
  502/503 can come from a proxy that never reached the app, and a **504 is the canonical case where
  the write may well have committed and only the answer was lost**. Ambiguous failures are barred
  from every automatic path; only a human tapping **RETRY** may send one again.
- **Nobody can post it truthfully.** A delta whose `(operator, operation)` pair is gone — the badge
  expired and the operator never came back, or the tab closed while offline — is written to a
  sessionStorage **notice**: the count, the operator, the job, and a plain statement that the pieces
  are *not* on the job and must be recorded in the office. It is written from `pagehide` and from
  `visibilitychange`, **not only from an unmount** — React does not run effect cleanups on page
  unload, and a locked shop tablet never navigates in-SPA, so an unmount-only write would miss the
  reload that is the floor's usual recovery. A notice written defensively is reconciled away if the
  pieces are later banked under their own pair.

  A count still **held in memory** — parked by a dead token or a dropped connection — is surfaced the
  same way, on the **board**, naming whose it is. Both are visible off the report screen precisely
  because the 90-second idle reset used to hide the one thing somebody needed to act on.

  Nothing about either notice posts. **Writing pieces off is confirmed**, restating the count and who
  made them, on both routes (the lane's WRITE OFF and the board notice's DISMISS) — a single
  unconfirmed tap destroying the only remaining record of real production is the silent drop with a
  button on it. This is deliberately **not** a retry queue, for the same two reasons above.

**Three states an operator must be able to tell apart without reading a word**, because they commit
differently:

- **PENDING** — amber, dashed border, depleting bar, UNDO available. Tapped, not sent.
- **RECORDED** — green, solid, a check, and **no undo control anywhere**. The kiosk has no undo for
  a posted report; CORRECT OVER-COUNT (its own screen, its own reason, its own signature) is the
  only path after a post, so nothing in this state may imply otherwise.
- **NOT SAVED** — red, `role="alert"`, the server's `detail` verbatim, and a **RETRY**. A refused
  post puts the pieces back on the undoable pile exactly where the operator left them and **stops**;
  it is never auto-retried, because a retry loop against a server saying no is how one part becomes
  four reports.

Both controls in the lane are always present at the same size, `+1 PIECE` beside a dimmed `UNDO −1`
when there is nothing to take back. That is a safety property, not tidiness: measured on the tablet,
rendering UNDO only while something was pending let `+1 PIECE` grow back to full width the instant
the window closed, so a thumb already travelling toward UNDO landed on `+1` and recorded a piece
instead of removing one — the precise accident the window exists to prevent.

**`+1` leaves the quick-add row wherever the lane renders.** The two controls commit differently —
the lane's `+1` posts itself after the window, while a row `+1 / +5 / +25 / FULL NEST n` only fills
the GOOD field for a later confirm — and two controls reading `+1` side by side with those two
meanings is exactly how an operator stops knowing whether their part was counted. So
`components/kiosk/quantityQuickAdds.ts` takes an `omitSingle` option and the row drops its `+1`
there. The rule the module protects is **same appearance ⇒ same behaviour**: a screen may move a tap
to a different-looking control with different semantics; it may never keep the old chrome over new
semantics. Screens with no lane (the COMPLETE modals, the crew station's LEAVE
quantity screen) keep the row exactly as documented under
[Quantity entry on the crew station](#crew-station-mode-kioskkiosk1stationid).

**The lane is opt-in per screen, and the opt-in is the ceiling** — the same convention as the
quick-add row. It renders only where the surface can work out what the server will accept: the
operation target, less what is recorded, less what the lane has tapped but not yet banked (leaving
the pending taps in would let it count past the target and key a guaranteed refusal). At the ceiling
the tap goes **disabled** (the lane says *"operation is already at its target"*) rather than posting
a guaranteed `400 "Quantity (N) cannot exceed quantity ordered (T)"` — the repo's non-optimistic
rule. On the single-operator kiosk that means an operator clocked onto a
job at **another** work center resolves no queue row, so no ceiling, so **no lane**, and the overlay
renders exactly as it did before (`+1` back in the row).

**Exactly one mechanism owns the count at a time.** While the lane holds un-banked pieces the
screen's confirm is disabled and reads *"Recording N pcs…"* — on **both** tabs of the single-operator
overlay, since a scrap confirm writes the same operation row. The lane always commits first, so a
confirm can never race a pending auto-post into two reports for one run of parts.

**Offline, the tap goes dark** like every other kiosk mutation control, and an armed window does not
fire while the post cannot land — it re-arms when the connection returns, so a delta stranded by a
dropped connection banks itself rather than burning on a request that was never going to arrive.
A window that reaches zero while blocked says so (*"Not saved yet — waiting for the connection"*)
rather than stalling at a countdown that did nothing.

## Material deduction notice

When the operation carries tied material, both completion screens — the single-operator COMPLETE
modal and the crew station's badge-signed confirm — show an informational notice above the confirm
action. It is **never a gate**: a shortage warns, it does not block the job, and the notice never
blocks a badge signature.

**What it says, and why it is worded around the OPERATION.** The heading is
*"Material — deducts when you complete this operation on WO-####"*, and the footer is *"Estimate —
this leaves stock when the operation completes, not as each run is reported."* That phrasing is
load-bearing, not cautious hedging, and it **changed with the trigger**: through PR 2 the same notice
said *"deducts when WO-#### finishes"*, which was correct then — every consumption call site was
gated on **work-order** completion, and since a laser WO carries one operation per nest, finishing
nest 1 of 3 moved no stock at all. Consumption now fires when the **operation** completes, so the
operator's next tap genuinely is what takes nest 1's sheet out of stock. The work-order number
survives only as **context**, never as the trigger — a crew station confirms a badge scan against a
job label, so "on WO-####" is what makes the sentence checkable against the paperwork in front of the
operator. What the copy must still never say is *per run*: reporting 3 of 6 runs on a nest whose
operation is still open deducts **nothing**. (See `docs/API.md` → Shop Floor → "Completion also
consumes tied material" and `docs/MATERIAL_CONSUMPTION_PLAN.md` → "Capability vs. wiring".)

Two more facts the copy carries because both otherwise read as bugs:

- **The GOOD keypad moves the number.** Since owner ruling 1 the close books the good the floor
  actually recorded — `/complete` no longer asserts `quantity_complete = quantity_ordered` — so the
  prediction is computed from the **final good**: what is already recorded plus what is keyed here
  (on the crew station, the crew total so far plus the pending entry). The single-operator overlay
  does not show the notice in **leave-open** mode — except when the entry is a full good count,
  which the clock-out completes (and consumes) whichever verb was chosen.
- **SCRAP raises it.** A scrapped run physically used its sheet (posted as `ISSUE`, not `SCRAP`, so
  lot genealogy keeps it), so keying 2 scrap predicts 2 **extra** sheets. An explicit line says so —
  *"Includes +2 for the 2 scrap you entered — a scrapped run still used its material"* — because
  "why did my scrap raise the material?" is otherwise a support ticket.

A shortage adds an amber line naming the short quantity and ending *"This never blocks the job; tell
your supervisor."* Everything is labelled an **estimate**: consumption is reconcile-to-target, the
operation's quantities can still move before it closes, and `qty_consumed` is a cache (the inventory
ledger is authoritative).

**The data rides the queue payload; the fence is not widened.** Ties come from the `material_ties`
array the station's own `GET /shop-floor/work-center-queue/{id}` already returns (and from
`GET /shop-floor/my-active-job` in single-operator mode) — **not** from
`/work-orders/{id}/material-allocations`, which sits outside the `/shop-floor` path fence and which a
badge-minted kiosk token gets a 403 from. This is the identical rationale already recorded for the
**scrap reason codes** under [Crew station mode](#crew-station-mode-kioskkiosk1stationid): carry the
data on a read the fence permits rather than widen the fence, so the station token's short list of
routes does not grow (see [Two-tier auth](#two-tier-auth)). The kiosk gets no
tie *mutation* verb at all — tying material is an office act (Admin / Manager / Supervisor).

The prediction arithmetic and every string above live in one place, `frontend/src/utils/materialTie.ts`,
shared by both kiosk modes and the Dispatch Board chip, so the operator's line and the manager's chip
cannot drift apart or drift from the engine. Note that it reads **`operation_quantity_scrapped`** (the
operation's scrap total), not `quantity_scrapped` (this time entry's session count) — the two differ on
any job worked across shifts, and the session figure would under-state the deduction.

## Drawing / nest viewer

The Foundry redesign adds a **full-screen document viewer** (`KioskDocViewer`) shared by both
kiosk modes: segmented **DRAWING | NEST** tabs (a tab hides when that document doesn't exist),
pdf.js canvas rendering (lazy-loaded so the kiosk bundle stays lean). Every page is drawn
in-app — the panel PCs have no PDF plugin — with zoom 50–300% in 25% steps, **Fit width**, a
page pager, and scroll. The percentage is the page on screen. A manual step moves one
25% mark from that page and stays inside 50–300%, so Fit width already outside that
range does not jump the other way. The loader is `pdfjs-dist/legacy/build/pdf.mjs` (and its
legacy worker). The modern build calls `Map.getOrInsertComputed`, which Chrome added in 145,
so an older Android panel throws and the viewer offers download.
pdf.js 6 ships no classic worker; the legacy file is still an ES module, bundled by Vite and
served same-origin (never a CDN), with the same polyfills installed before it evaluates. If
rendering fails, the same authorized blob offers **Open PDF** and **Download PDF** — there is no
`<object>` / `<embed>` / `<iframe>` fallback. A right rail and a permanent
**CONTROLLED COPY · UNCONTROLLED IF PRINTED · ITAR** watermark strip. The right rail shows the
DOCUMENT key-values (part, revision, released date, nest material where applicable) and a
**CRITICAL DIMS** list — the part's critical SPC characteristics with their tolerance limits
(omitted when the part has none).

Data comes from two shop-floor-fenced reads (both open to any authenticated user, tenant-scoped,
read-only; badge-minted kiosk tokens reach them with zero fence changes — see `docs/API.md` →
Shop Floor → "Kiosk doc viewer"):

- `GET /shop-floor/operations/{id}/documents` — discovery: the newest approved/released part
  **drawing** the operator may open, the operation's live **nest** reference PDF, the nest
  **material**, and the **critical dims**.
- `GET /shop-floor/documents/{id}/inline` — the guarded byte-serving route: only a DRAWING-type
  document or a live nest's reference PDF in the caller's tenant, that the operator may open, is
  served; anything else is a uniform **404**.

**Only documents the operator may open** (migration `131`, AS9100D 7.5.3.1). Every document
carries an access level, and both reads apply it as the person at the station: the single-operator
kiosk's signed-in user, or the crew station's scanned badge (the badge-minted token carries that
operator's role and export authorization).

- A `standard` drawing (every document's default) opens for every operator, as before.
- A `restricted` drawing opens only for Admin, Manager, Quality and Supervisor, so an operator
  never sees it.
- An `export_controlled` drawing opens only for an operator an Admin has marked
  **export-authorized** on the Users page. An operator who runs ITAR / EAR jobs needs that grant
  before the viewer will show the drawing.

A drawing the operator may not open is skipped, never named: discovery offers the newest released
drawing the operator may open. It never falls back to a **superseded** revision. When the current
revision is one the operator may not open, the revision it replaced is not shown instead, so the
DRAWING tab is simply absent. A nest PDF the operator may not open reads as no nest PDF: the NEST
tab hides and the single-operator kiosk's queue card shows no **PDF** chip. When neither document
is available the viewer says "No released drawing or nest PDF is available for this operation." A
PDF that answers 404 once the viewer is open (its level was raised in the meantime, say) shows
"This document is not available." with no Retry.

**Crew station limit.** The crew station's queue is read with the tablet's own station token,
which has no person behind it and sees `standard` documents only. Its **View nest / drawing**
button appears only when the nest PDF is `standard`, so a `restricted` or `export_controlled` nest
PDF cannot be opened from the crew station, even by an export-authorized operator. Open it from the
single-operator kiosk or the office. See
[API.md → Restricted and export-controlled documents](API.md#restricted-and-export-controlled-documents-as9100d-7531).

**Entry points.** Single-operator kiosk: the running panel's **VIEW NEST** button and the queue
card's **PDF** chip (both land on the NEST tab; the DRAWING tab is available when a released
drawing exists). Crew station: a **View nest / drawing** button on the job screen that is
**badge-gated** exactly like steps — the document reads need an operator (badge) token, so the
button opens a "enter Employee ID to view documents" gate first, mints the 5-minute operator token, and
opens the viewer bound to it; a mid-view 401 (expired badge token) renders "Badge session
expired — rescan to view" **inline**. The crew job card's inline nest preview is deliberately
info-only now (no embedded PDF fetch pre-badge), so a nest preview can never 401 its way toward
`/login`. Every viewer failure renders inline with a retry — the component never navigates.

## Changed — verify (Unit Change Log PR 5b)

When engineering records a change to a part, component or laser nest (the part's **Change Log**
tab) and nobody has yet confirmed it on a real unit, every job that builds what it changed carries
a cyan **CHANGED — VERIFY** chip, so the operator knows the drawing or program moved before building
the next unit. The rules for which jobs are flagged are the server's (see
[docs/API.md](API.md) → Parts → "Changed — verify"); the kiosk only displays them, and the chip
gates nothing — the job stays startable.

**Where it shows.**

- **Single-operator kiosk** — the queue card and the held card (the chip, with `×N` when more than
  one change is open), the **CLOCK IN?** confirm card (read it before clocking in), and the
  running-job panel, which lists each change as
  `CL-0001 · <title>` with its item (find) number and component when known.
- **Crew station** — the board card, the held card and the job screen, the same way.
- **Drawing / nest viewer** — a **Changed** marker on the DRAWING or NEST tab the change belongs to
  (a nest change on NEST, every other change on DRAWING), and the list in the right rail. A change
  whose tab has no document shows on the tab that is open.

**Label and title only — never the description** (owner decision Q4, 2026-12-10). The crew
station's queue is read with its PIN-unlocked station token, which has no person behind it, so
the change's description (which carries dimensions and reasons) never reaches a floor screen. The
title — the one short line written to say what changed — does, and that is a recorded decision in
the same spirit as [the guidance disclosure](#disclosure-this-free-text-does-reach-a-crew-station):
write titles knowing a station can show them.

**Who verifies, and where** (owner decisions Q1, Q2). On the single-operator kiosk, a Supervisor,
Quality, Admin or Manager signed in at the station sees **Verify on this unit** beside each change
on the running-job panel; it opens the same Verify dialog the office uses, with the running work
order and its unit filled in, and calls the same verify verb. A **badge-only** sign-in is refused
(*"Sign in with your PIN or password to do this."*) — the verifier needs a floor PIN on their
badge. The author of the change, or anyone who edited it, is refused as in the office. Everyone
else sees who verifies instead of a button. **The crew station never offers Verify**: its screens
say "Ask a Supervisor or Quality to verify it on this unit, in the office or at the operator
kiosk." In the office, the work-order page shows the same list with **Verify on this WO**.

**Clearing.** Verifying the change, withdrawing it or superseding it clears the chip on the next
poll — and the **first** verification clears it for every later unit too (owner decision Q8). A
change recorded as `this_unit_only` flags only its own unit. A drawing uploaded with no change entry
does not flag the floor (owner decision Q7).

**Old-revision jobs (Unit Change Log PR 13).** When the part moves to a new revision, its open
changes go back to engineering for re-confirmation (status `needs_reconfirmation`). A job released
before that revision change is still being built to the old drawing, so it keeps the chip, worded
**CHANGED — VERIFY (REV A JOB)** (the revision the change was recorded at; "old-revision job" when
there is none, or when the job's flags are from different revisions). A job with a mix of ordinary
and old-revision changes keeps the plain chip, and the list marks which is which. The running-job
panel adds under each such change: *"Recorded at rev A. Engineering is re-confirming it for the new
revision; verify this job was built per the change."* Jobs released after the revision change show
nothing for it. Verify works as above on the single-operator kiosk (same people, same PIN rule);
the crew station is still read-only. Verifying it on one old-revision job clears the chip on every
old-revision job, but it does **not** close the change: engineering still answers it, and answering
"still needed" brings the plain chip back on every running job of the part. The flag's `status`
and `revision` fields drive this; an older API that sends no `status` gets today's wording. See
[docs/API.md](API.md) → Parts → "Old-revision jobs".

## Process steps (Process Sheets capture)

Operations whose routing carried a released process sheet get an immutable step snapshot at
WO creation (`docs/PROCESS_SHEETS_SCOPE.md`); both kiosk modes capture the per-step objective
evidence against that snapshot through the same shared panel (`KioskStepsPanel`). Every step
endpoint lives under `/shop-floor` on purpose — badge-minted kiosk-scoped tokens are
path-fenced to that prefix, so the crew station reaches them with zero fence changes.

**The steps chip.** Queue and job cards render **"Steps 2/6"** — required (non-INSTRUCTION)
steps vs. those with live conforming records, carried on every
`GET /shop-floor/work-center-queue/{id}` row (`steps_recorded`/`steps_total`) so no extra
round-trip. On a serialized WO a step counts only once records cover **every** serial. The
chip is hidden when the operation has no gating steps (0/0) and turns green when everything
required is recorded.

**Entry points.** Single-operator kiosk: the confirm card's **REVIEW STEPS** button and the
active-job banner's **PROCESS STEPS** button. Crew station: a steps verb on the job screen
that is **badge-gated** — "enter Employee ID to open steps" mints the 5-minute operator token, the
panel banners *Recording as {name}*, and every record is attributed to that badge identity.
A 401 mid-flow (the ≤5-minute badge token expired) returns to the badge scan with a
"Badge session expired" notice — scan again to keep recording.

**Recording (typed, server-authoritative, non-optimistic).** The panel lists the snapshot
steps in sequence with type chips, instruction text, and each step's append-only record
trail. It is readable in **any** operation/WO state (held and completed jobs keep their
trail visible); inputs appear only while the operation is IN_PROGRESS and the station is
online. Writes go to `POST /shop-floor/operations/{id}/steps/{step_id}/records`; the view
refetches after every success and refusals surface verbatim. Per type:

- **MEASUREMENT** — the value pad shows the LSL/NOM/USL limits and a live tolerance preview
  that rounds exactly like the server (`config.decimals`), labeled *"Preview only — the
  server verdict is final."* An out-of-tolerance value is refused server-side with
  **409 `OUT_OF_TOLERANCE`** (`{measured, lsl, usl}`) and **no record row is written**; the
  kiosk renders an inline danger strip ("Out of tolerance — not recorded") telling the
  operator to re-measure — or, if the part really is out, to hold the job and file an NCR
  right from the strip (one-tap flow below).
- **CHECKBOX** — the kiosk records only the affirmative ("Mark done"); an unchecked box is
  simply not recorded.
- **LIST / VALUE** — touch option grid / free-text value.
- **PHOTO / FILE** — evidence capture, below.
- **INSTRUCTION** — display-only ("Read and follow"); never takes a record, never gates.

**Gauge capture (`requires_gauge` measurement steps).** The value pad grows a mandatory gauge
field: the operator **scans or types the gauge's marked identifier** (`equipment_code` —
`Equipment.equipment_id`, the human-readable/barcode code on the gauge). That's the kiosk path
by design: badge-minted operator tokens are fenced away from `/equipment`, so the kiosk cannot
browse gauges — the server resolves the scanned code tenant-scoped (`equipment_id` by PK stays
available to desktop callers; one or the other, never both → 400). The calibration check runs
**before** the tolerance evaluation on purpose — a measurement taken with an out-of-cal gauge
is untrustworthy in both directions, so it must be refused before it can either pass the gate
or trigger the OOT/NCR path — and it is **fail-closed**: the gauge must be ACTIVE **with** a
`next_calibration_date` on or after today; a gauge with **no due date is refused too** (not
demonstrably current). Refusals write no record row: an unknown code 404s ("No gauge with
identifier …"), and a stale/inactive gauge 409s **`GAUGE_OUT_OF_CAL`** — the kiosk renders a
"Gauge refused — not recorded" strip showing the gauge's **status and calibration due date**;
changing the code (i.e. re-scanning) clears the strip. On success the record echoes the
resolved gauge (`gauge: {equipment_id, equipment_code, name}`): the panel confirms
"✓ {name} ({code})" beside the field, prints the gauge on each record's trail line, and
pre-fills the code for the next slot on the same step so serial-after-serial measuring doesn't
force a re-scan (the server revalidates every time regardless).

**Out-of-tolerance → one-tap Hold + file NCR.** The OOT danger strip carries a **HOLD + FILE
NCR** button that opens a confirm sub-state inside the strip (an optional "notes for quality"
field, plus a warning that open labor entries will be clocked out). Confirming posts
`POST /shop-floor/operations/{id}/steps/{step_id}/quality-hold` (in-fence for kiosk operator
tokens), which atomically: creates an **IN_PROCESS NCR** pre-filled from the snapshot step
config (`specification`/`required_value` from LSL/NOM/USL, `actual_value` = the refused
measurement, part/lot/serial from the WO), files a **QUALITY_HOLD `WorkOrderBlocker`**
carrying the new `ncr_id`, flips the operation **ON_HOLD** through the existing blocker hold
pathway, and closes any open time entries (same as `PUT .../hold`) — all audited. The hold
body takes **no gauge field**; the kiosk prepends the refused attempt's gauge context to the
notes ("Measured with gauge {code} — {name}.") so the NCR keeps gauge traceability. On success
both kiosks show a dedicated full-screen **NCR-filed view** (`KioskNcrFiledScreen`) — the NCR
number rendered large enough to tag the part with, plus how many labor entries were closed —
whose single exit lands exactly where the standard HOLD verb lands (single-operator: back to
queue; crew station: back to the board). Non-optimistic throughout: the UI reflects only what
the server returned, and the whole flow is hard-disabled offline like every other kiosk
mutation.

**Per-serial capture.** On a serialized WO the panel carries a serial chip strip ("steps are
recorded per unit"); each record posts with its `serial_number`, and completeness is tracked
per step **per serial** — a serial's chip gets a check once every required step is covered
for that unit.

**Photo / file evidence (two-step, in-fence).** PHOTO opens the tablet's rear camera
(`capture="environment"`, images only); FILE also accepts a PDF. The file uploads **first**
to `POST /shop-floor/operations/{id}/steps/{step_id}/attachment` — which stores it as a
QUALITY_RECORD Document on the WO and exists precisely because the kiosk-token path fence
blocks `/documents/upload` — then the record create references the returned `document_id`
as `attachment_document_id` (the server rejects any document that isn't a QUALITY_RECORD
belonging to that WO). 10 MB cap, checked client-side before the upload and again
server-side.

**Corrections supersede — never edit.** The **Correct** button on an existing record opens a
modal requiring a **reason** plus the replacement value; the replacement runs the full
capture ladder (including the gauge and out-of-tolerance refusals) via
`POST .../records/{record_id}/supersede` and inherits the original's serial. The original
stays on file marked superseded — append-only evidence, per the AS9100D posture.

**Completion gating on the kiosk.**

- **COMPLETE refused.** The complete endpoint 409s with `STEPS_INCOMPLETE` when required
  steps lack conforming records; the kiosk opens the steps view with a "Cannot complete"
  strip listing each missing step (and its outstanding serials) with a jump-to-step button.
  On the crew station, a full good count whose required process-sheet steps are still
  missing withholds the COMPLETE flip; the production is saved and the steps view opens.
- **A short close on a serialized work order** (good + scrap cover the units, good does not)
  whose per-serial step records are missing is refused **409** with its own text instead of
  `STEPS_INCOMPLETE`: a scrapped serial can never satisfy the per-serial gate, and step records
  must never be made up for a part that was scrapped. The operation stays open and a supervisor
  decides (force-complete, with its audited step bypass, stays the supervisor path).
- **Clock-out at a full count.** The TimeEntry **always closes normally** with its full
  quantities — labor truth is never trapped behind the steps gate. The operation
  deliberately stays IN_PROGRESS and the clock-out response carries a `steps_incomplete`
  warning block; the kiosk shows an **info** (never error) toast ("Clocked out — N step
  records still needed…") and opens the steps view with the outstanding steps inline.
  Completion then happens via COMPLETE once the records exist.

## Scanning (QR travelers & badges — A0.4)

**What's printed.** Work-order travelers (`/print/traveler/{id}`) carry **URL QR codes** — phone
cameras open the app, while wedge guns type the same URL into the resolver below: **one** header QR
encoding the job-page URL (`https://{host}/work-orders/{id}`; the WO number prints beneath it as
text) and one QR per routing step encoding a shop-floor deep link
(`https://{host}/shop-floor/operations?scan=OP%3A{operation_id}` — a phone scan opens the shop
floor focused on that operation). The earlier separate `WO:{work_order_number}` header QR is gone,
but bare `WO:{number}` / `OP:{id}` text remains valid resolver input. Employee badges
(`/print/badges`, opened from the Users page via multi-select) are CR80 cards (3.375in × 2.125in,
dashed cut lines) whose QR encodes the user's `employee_id` verbatim — the same payload
`POST /auth/employee-login` and the resolver below accept. QR was chosen over Code128 deliberately:
the floor's wedge scanners are 2D imagers that read both, and QR reuses the traveler's existing
`qrcode` dependency (zero new dependencies).

**What scanning does TODAY (resolve/lookup only).** A scanned code is plumbed through
`POST /api/v1/scanner/resolve-action`, which accepts the bare `OP:` / `WO:` / badge codes **and the
traveler URL forms above** (host deliberately not validated — tenancy comes from the authenticated
caller, never the code) and returns what the code *is* (operation / work order / employee /
unknown) and — for an operation — which shop-floor actions the calling user could legally take
right now, with display-ready blocker reasons (see `docs/API.md` → Scanner). It is read-only: no
audit rows, no events, no auth side effects (a badge scan is a lookup; badge login stays on
`POST /auth/employee-login`). The shop-floor operations screen's **Scan box** resolves through
`resolve-action` first — an operation hit filters to the WO, spotlights the row, and opens its
details with the legal actions in the toast; a work-order hit filters to the WO — and falls back to
the legacy `POST /scanner/lookup` for codes the resolver doesn't claim (badge, supplier-part,
part-number). A `?scan=` URL param on `/shop-floor/operations` (a phone-scanned traveler op QR)
runs the same flow **once on load, kiosk mode included**, then strips itself from the URL so
reloads don't re-scan. **Scan-to-act — scan a traveler step and land directly in clock-in / report
/ complete — arrives in Phase 1**; today the `/kiosk` station screen's only scan-driven behavior
remains badge login.

**Wedge-scanner notes.** Stations need **2D imagers** (the codes are QR — a 1D laser scanner will
not read them), configured in **keyboard-wedge mode** with an Enter/CR suffix, the same setup the
badge-login screen already expects. Traveler scan codes print at ≥ 0.6 in so handheld imagers read
them at arm's length; the URL payloads are denser than the old bare `OP:{id}` codes at the same
printed size, so the QR error-correction level stays at the default (M) — don't lower it.

**Traveler print control.** Every traveler prints with a control footer: **UNCONTROLLED WHEN
PRINTED**, the part revision, the printed-at timestamp, and printed-by (from the printing user's
session). The routing revision is *not* on the footer because work orders do not record which
routing revision generated their operations — the footer says so and points at the released
routing. Uncontrolled-when-printed is the standard AS9100D default stance for printed copies; the
footer copy is intended to become configurable **pending the quality manager's controlled-copy
decision**. Staleness signal: `resolve-action` on a traveler's operation QR (the `OP:` code it
embeds) returns
`warning: "routing_revision_changed"` (a documented timestamp proxy, not an exact revision check)
when the part's released routing changed after the WO was released/created.

## Telemetry

Every kiosk mutation — clock-in, clock-out, production report, complete, hold — sends
`source: "kiosk"` (the A0.1 adoption-telemetry channel; see `docs/API.md` → Shop Floor).
Kiosk activity is therefore fully distinguishable from desktop, scanner, import, and
backfill writes on the adoption dashboard. On the server these labor endpoints resolve the
`source` under a trust model: a **kiosk-scoped operator token** (the crew station's
badge-minted `scope="kiosk"` token) is authoritative and now **forces `kiosk`** regardless
of the client hint — previously these endpoints trusted the reported hint — while `import`
is **rejected (422)** as reserved for the bulk-migration loaders; the remaining channels
(kiosk/desktop/scanner/backfill) are stored as declared, or NULL when omitted.

**Process-step records follow the same model.** Step writes (record, correct/supersede,
quality-hold) share the labor endpoints' trust model (the labor endpoints' `import`-rejection
guard aside — a step write stores any declared channel verbatim): the client-reported `source`
hint is stored verbatim — or NULL when omitted; the server never guesses a channel — EXCEPT where
the credential is authoritative: a badge-minted `scope="kiosk"` operator token (crew
station) **always records `kiosk`** regardless of any hint. The single-operator kiosk runs
on a normal employee-login session, so it sends `source: "kiosk"` on every step write,
exactly like clock-in; the crew station sends no hint at all (its badge credential decides).
Either way, kiosk step records count as `kiosk` on the adoption dashboard.

## Offline behavior

- The kiosk polls queue + active job every **15 s**. When a poll or mutation fails, an
  **OFFLINE** banner appears (*"OFFLINE — actions are disabled until the connection is
  restored. Reconnecting…"*); last-known data and any typed values (quantities, selected
  reasons) are kept on screen — nothing the operator has entered is discarded.
- **Mutations are blocked while offline**, not just flagged. Every mutation control —
  clock-in/out confirm, report production, complete, hold, and scrap-reason selection — is
  hard-disabled until the connection is restored, so a tap against a dead connection cannot
  silently drop the record. The offline banner is the accessible explanation for the disabled
  buttons (referenced via `aria-describedby`); disabled action buttons read **Offline**.
- **Process steps follow the same rule**: the steps panel stays readable from its last load,
  and Record / Save evidence / Correct are hard-disabled (buttons read **Offline**) — no
  queued or optimistic step writes.
- There is **no offline write queue**: because mutations are disabled rather than queued, the
  operator retries them once the banner clears. Error toasts linger 12 s so they are readable
  from arm's length.
- The [one-tap **+1 PIECE**](#one-tap-1-piece) lane obeys that rule rather than excepting itself
  from it: the tap is hard-disabled offline, so nothing can be entered against a dead connection.
  What it does hold is a delta tapped while **online** whose window elapsed after the connection
  dropped — it stays on screen saying it is not saved, and posts when the connection returns. That
  is one in-memory delta on one screen, not a queue: it survives no reload and accumulates no
  backlog.
- The [drawing / nest viewer](#drawing--nest-viewer) is a pure read surface and follows the
  same posture: a failed document load renders an **inline** error with a retry (never a
  navigation, never a toastless blank), and nothing is queued.

## Screen wake lock

The kiosk (single-operator and crew-station mode), the wallboard, and the visitor sign-in
tablet request a browser **Screen Wake Lock** on mount (`frontend/src/hooks/useWakeLock.ts`),
so an unattended station's display does not sleep between touches. The browser auto-releases the lock when
the tab is hidden; the hook re-acquires it when the tab becomes visible again, and the
browser may decline the request outright (e.g. low battery) — both are tolerated silently.
The Wake Lock API only exists in **secure contexts** (HTTPS or localhost), so on a
plain-HTTP LAN deployment the hook is a deliberate no-op and the screen staying awake
depends on the device's own display/power settings — that is by design, not a bug.

## Crew station mode (`/kiosk?kiosk=1&station=<id>`)

The crew station is the multi-operator variant of the kiosk, for work centers where several
people work the **same** operation at once (three welders on one weldment). The backend labor
model already supports this — one `TimeEntry` per operator per clock-in window, hour rollups sum
across operators, and `uq_open_time_entry` allows different users on the same operation — so the
crew station changes only the terminal UX and its auth model. It coexists with the
single-operator mode: `?station=<id>` selects crew mode, `?work_center_id=N` keeps the
single-operator kiosk unchanged.

Frontend: `frontend/src/pages/CrewStationKiosk.tsx` +
`frontend/src/services/kioskStationClient.ts` (the isolated fetch helper — it never touches the
global axios client, whose 401→`/login` interceptor would be fatal on an unattended terminal).

### Station PIN model and admin setup

Each crew terminal is a server-side **`kiosk_stations`** record: a label, a **bound work
center** (non-null — the station may only read its own work center's queue), and a shared
numeric **PIN** (4–8 digits, bcrypt-hashed, never echoed back). This is the work-center-bound
twin of the visitor sign-in tablet's `signin_stations` model.

Admin setup (**Admin / Manager**): Work Centers page → **Kiosk Stations** button → the
management modal (list / create / reset-PIN / revoke), which also shows each station's pinned
terminal URL to copy:

```
/kiosk?kiosk=1&station=<id>
```

Pin the terminal's kiosk browser to that URL (same lockdown recommendation as the
single-operator mode). Station lifecycle endpoints live under
`/shop-floor/kiosk-stations` (see `docs/API.md` → Shop Floor); create, PIN reset, revoke, and
every station-login failure write tamper-evident audit rows.

### Two-tier auth

- **Station tier.** Entering the PIN calls the public, rate-limited
  `POST /shop-floor/kiosk-stations/station-login`, which mints a **24 h scoped `type="kiosk"`
  JWT** (sessionStorage only). That token is honored by exactly **four** routes: the
  roster-enriched queue read (`GET /shop-floor/work-center-queue/{id}`, its own work center
  only — any other work center is **403**), the badge-token mint below, and the station's own
  workstation pair — `GET /shop-floor/kiosk-stations/work-centers` (its company's active work
  centers) and `PUT /shop-floor/kiosk-stations/work-center` (re-bind this station to one of them,
  audited as a `kiosk_station` update). Every other endpoint
  rejects it with **401** (`verify_token` accepts only `type="access"` JWTs), so the station can
  never act as a user. The `kiosk_stations` DB row is authoritative on every request — company
  scope comes from the row (never the JWT's `cid`), and the `revoked` flag is re-checked each
  call.
- **Operator tier.** Each badge scan calls `POST /auth/kiosk-badge-token` (station-token-gated),
  exchanging the badge for a **5-minute `scope="kiosk"` access token** with **no refresh
  token** — a shared terminal never holds a long-lived personal credential. The token lives in
  memory only (never persisted) and is **path-fenced in `get_current_user`** to
  `/api/v1/shop-floor/*` plus `/api/v1/auth/employee-logout` and the self-scoped
  `/api/v1/users/me/tour-completions` routes (so a shared tablet can remember that this
  operator already finished the first-shift tour); any other path returns **403**.
  Four carve-outs inside the shop-floor prefix are **denied** to kiosk-scoped tokens even for
  MANAGER/ADMIN badges: the station lifecycle endpoints (`/shop-floor/kiosk-stations/*` — a
  scanned manager badge must not be able to reset a station PIN from the shared terminal), the
  labor-approval pair (`/shop-floor/time-entries/{id}/approve|unapprove` — G5-A approval is
  a desktop supervisor workflow; since Labor Review, 2026-11-23, the whole
  `/shop-floor/time-entries` subtree is denied, which also covers the Labor Review list and the
  supervisor set-clock-out, and each of those routes re-checks the token scope), the in-process
  inspection sign-off (`POST /shop-floor/operations/{id}/inspection` — likewise a desk verb, so a
  badge left live on the terminal cannot sign an inspection in a Quality or Supervisor's name), and
  the manager dispatch tools
  (`GET /shop-floor/dispatch-board` and every route under it — a prefix rule, so the work-order
  plan routes are covered too — and `PUT /shop-floor/work-centers/{id}/run-order` — reading
  the whole shop's board, or dictating what every machine runs next, is a desk workflow). The
  crew station keeps its own work-center queue read, so operators still see the `RUN n` chips and
  the [dispatch notice](#dispatch-notice-run-next-strip).
  Badge lookup is fenced to the station's company; unknown / inactive / locked / foreign-tenant
  badges are a uniform **401 "Invalid Employee ID"**. Mints and failures are audited
  (`KIOSK_BADGE_TOKEN_ISSUED` / `KIOSK_BADGE_TOKEN_FAILED`). The one outcome outside that uniform
  401 is a **409** from the badge lookup itself — an ambiguous badge, or a candidate set past the
  500-row scan cap (see [Badge login](#badge-login)); it is raised before the 401 checks and
  discloses nothing about whether an account exists. **Both 409 causes now write a
  `KIOSK_BADGE_TOKEN_FAILED` row too**, under the same existing action (the cause is carried in
  `error_message`, so no third action string was invented). The row is **station-keyed** like every
  other row this route writes — `resource_identifier` is the station label, and the **scanned badge
  is deliberately not logged**, since a failed scan may be a mistyped credential fragment. The
  station, its company and the cause are what an admin needs to find the duplicate rows. Unlike the
  unauthenticated login refusals, these rows carry the station's `company_id`, so they **are**
  visible in the Audit Log screen.
- **Every badge mint can be challenged for a floor PIN** (migration `130`). The mint runs the same
  PIN step as `POST /auth/employee-login` ([Badge login](#badge-login)): a badge whose user has a
  PIN answers **401** `floor_pin_required`, and the station draws the PIN pad over itself for that
  one scan, above any open dialog (a COMPLETE signature is a badge scan inside a dialog), then
  resends badge + PIN. That holds for **every** scan path — JOIN / LEAVE, the board's badge-first
  sheet, production, count correction, COMPLETE, steps, documents, hold, resume and the report
  recovery — so each crew member enters their own PIN at each scan. A wrong or locked PIN is
  **401** "Invalid Employee ID or PIN" on the pad (the same escalating, always-expiring lock tiers the
  desk and solo kiosk count toward: 5 → 15 minutes, 10 → 2 hours, 15 → 24 hours, up to 7 days);
  with the company policy on, a badge
  with no PIN is **403** `floor_pin_not_set`, and a badge whose PIN a promotion cleared is **403**
  `floor_pin_reset_required` whatever the policy, each shown verbatim on the scan screen. The mint
  charges no per-IP PIN budget (it is station-token-gated). **Cancel** returns the
  operator to the scan screen with nothing written. A badge scanned while the pad is up is
  discarded, not submitted as a PIN (see [Badge login](#badge-login)). The minted operator token carries `amr`
  `["badge", "pin"]` (plus `pst`, so it stops working if that PIN is reset within its 5 minutes) or `["badge"]`, so every row it writes records how the operator was identified
  (`extra_data.auth_methods`). PIN failures write `KIOSK_BADGE_TOKEN_FAILED`, station-keyed like
  the rest, plus `extra_data.badge_user_id` (the account whose PIN counter moved; the badge
  resolved, so it is not a mistyped fragment). The PIN value is never logged.

All labor mutations then hit the **existing** shop-floor endpoints with the operator token, so
the badge-identified **operator — never the station — is the audit actor**, and tenant scoping,
optimistic locking, qualification warnings (G5-B), and `source: "kiosk"` telemetry all apply
unchanged. So does the badge holder's **role**: the mint itself checks none, but since P0.4
(2026-11-13) `POST /shop-floor/operations/{id}/complete` takes Admin / Manager / Supervisor /
Operator / Quality. A **Viewer** or **Shipping** badge therefore mints, and is refused **403**
`Insufficient permissions` at COMPLETE. If its production report went first, that report is saved
and only the close is refused. Clock-in, production and clock-out still accept that badge
([RBAC → Work Orders](RBAC_PERMISSIONS.md#work-orders)).

### What the crew sees and does

The unlocked station shows the work center's **crew board**: one card per queued operation with
the operation-level tally and a roster chip strip of everyone clocked in, each with a live
per-person timer (computed against the server clock via the queue's `server_time`, so a
fast/slow tablet can't lie). The queue polls every **10 s** and refetches immediately after
every successful action. Tapping a card opens the **job screen**, which renders the job's written
guidance above the roster — see [Job instructions on screen](#job-instructions-on-screen), including
the disclosure decision that lets that text reach a shared station.

Scrap entry on every crew flow (LEAVE clock-out, RECORD PIECES) uses the same
codes-or-legacy picker as the single-operator mode (see "Scrap reason picker" under
[What operators can do](#what-operators-can-do)) — but the station gets the company's active
codes off the **queue payload itself** (the top-level `scrap_reason_codes` array on
`GET /shop-floor/work-center-queue/{id}`), not a separate read. Deliberately so: badge-minted
kiosk tokens are path-fenced to `/shop-floor` and cannot call
`GET /quality/scrap-reason-codes`, and the station token's route list (see
[Two-tier auth](#two-tier-auth)) was not widened for it — no token scope was. The planner's
[dispatch notice](#dispatch-notice-run-next-strip) rides the same payload for the same reason. An
empty array means no active codes → the legacy grid.

**Quantity entry on the crew station** is one shared screen (`components/kiosk/KioskQuantityScreen.tsx`)
with a GOOD field, a SCRAP field and one big keypad between them, used by both quantity flows
below. Alongside the keypad it carries the same **`+1 +5 +25`** (plus **FULL NEST n**) quick-add row
as the single-operator overlays — `components/kiosk/quantityQuickAdds.ts` is the single definition
behind every copy, so the amounts, order, labels and clamp cannot drift between the two terminals.
Five things about it are load-bearing rather than cosmetic:

- It applies to **GOOD only**, on all three flows. There is no scrap quick-add — scrap takes a
  reason and a deliberate entry — and because both fields are on screen at once the row is
  captioned, each button names its target, and a tap **re-points an open scrap keypad at good** so
  the operator's next digit can't land in the field they just steered away from.
- It is bounded by what the **server** will take: the operation's good ceiling less what is
  already recorded (`quantity_good_ceiling - quantity_complete` on the queue row; the ceiling is
  the operation target — `component_quantity` when the operation carries one — less anything an
  upstream close declared short, and reads as the target on an older payload). Both writers behind
  this screen refuse over-ceiling good quantity before any mutation —
  `POST /shop-floor/operations/{id}/production` with 400 *"Quantity (N) cannot exceed quantity
  ordered (T)"* and `POST /shop-floor/clock-out/{id}` with 400 *"Quantity produced exceeds quantity
  ordered"* (each with the *"…exceeds the n units that can reach Op N…"* text when an upstream close
  set the ceiling) — so the row clamps at that ceiling and goes **disabled** once the field reaches it
  (captioned `QUICK ADD TO GOOD · MAX n`, or `· OPERATION IS ALREADY AT ITS TARGET` when nothing
  remains). The **keypad is not bounded**: an operator can still key any figure and take the
  server's answer. Only the convenience is clamped.
- It is **opt-in per screen, and the opt-in is the ceiling itself**. LEAVE reached from the
  operator sheet for a job **outside this station's queue** has no queue row, so no ceiling, so
  **no row** (the crew tally banner is absent there for the same reason) — never an unbounded one.
  RECORD PIECES records only the pieces this operator finished. A short count stays open: the
  operator records remaining good later, reports lost pieces as scrap with a reason, or signs
  out and leaves the remaining quantity for the next operator. There is no Finish job screen
  and no short-close prefill. As on the single-operator kiosk, a pooled job whose earlier
  operation already declared the loss (`upstream_short_uncredited` on the queue row) shows
  *"n were already closed short at an earlier operation … ask a supervisor to turn on Sequential
  operations."* — scrap the crew really made can still be keyed, with its reason. Recording more
  than the good ceiling is an office over-count, not a tap here. The over-count **CORRECTION**
  screen has no quick adds at all — it removes pieces.
- It sits **below the keypad** here, where the narrow single-operator overlays stack it above
  theirs. Measured, not styled: this screen's stack is taller, and at **1024x768** (landscape iPad)
  a row above the keypad pushed the keypad's CLEAR / 0 / backspace row 49px under the fold. Below
  it, the keypad stays whole at both tablet orientations. Anything added above the keypad on this
  screen owes the same measurement.
- On **RECORD PIECES** the row is `+5 +25` (plus **FULL NEST n**): `+1` moves to the
  [one-tap **+1 PIECE** lane](#one-tap-1-piece) that renders beside the fields on that flow, so `+1`
  on a screen means exactly one thing. LEAVE carries no lane and keeps the full
  `+1 +5 +25` row. The lane's tapped-but-unbanked count also comes **out of** this row's ceiling, so
  a pending delta plus a keyed entry can't together key a refusal.

#### The fold measurement the one-tap lane owed

The lane is the control an operator taps once per finished part, so it has to be reachable without
a scroll — but stacked above the fields and the pad it pushed the keypad's CLEAR / 0 / backspace
row to **y=941 on a 768px-tall viewport, 173px under the fold**, against the 49px that got the
quick-add row moved below the pad in the first place. Margins cannot recover a ~190px block, so the
lane **moves sideways rather than shrinking**: on RECORD PIECES the screen widens to `max-w-4xl`
and splits into two columns from the `md` breakpoint — lane + fields on the left, keypad + quick adds
on the right — spending the horizontal room a tablet was leaving unused at `max-w-2xl`. The crew
station locks this screen to the viewport (`h-dvh`, no page scroll) and keeps **+1 PIECE**,
**UNDO**, **SCRAP**, and **RECORD** on screen at 1024×768, 1280×800, and
portrait tablet sizes. Entering scrap, or a short-count warning, can grow the form
past that height; the form region then scrolls while the Cancel / Record band stays
visible, so every scrap reason remains reachable. The default recording view still fits without
scrolling.

No horizontal overflow at either size. Anything added to **either column** owes the same
measurement.

- **JOIN / LEAVE (badge decides).** Tap a job → "enter Employee ID to join or leave". If the badge's
  user is already on the roster, it's a **LEAVE**: the quantity screen closes their own entry
  (`POST /shop-floor/clock-out/{their time_entry_id}`; 0/0 allowed, scrap requires a structured
  reason). Clock-out from the crew station never completes the operation, even on a full good
  count; remaining quantity stays on the job so another operator can check in. The toast is
  *"{name} clocked out"*. Otherwise it's a **JOIN** (`POST /shop-floor/clock-in`, entry type **Run** by default
  with a **Setup** toggle). Joining while clocked in elsewhere is allowed — the kiosk shows an
  informational "also clocked in at …" toast, never a block. A stale-roster double join gets the
  server's 400 ("already clocked in") as an info toast plus a refresh. A job whose work order is a
  draft or on hold shows the same **NOT RELEASED** / **WO ON HOLD** chip on its board card; the card
  stays tappable so a crew member already on it can still **LEAVE**, and a JOIN is refused **409**
  with the server's reason shown inline under the badge prompt (a 409 never reaches the "already
  clocked in" 400 branch). **Badge-first** also works: scanning a badge at the board opens that
  operator's sheet — their open entries (tap to clock out) and the joinable jobs at this station;
  a job carrying a start-blocked reason is listed disabled with the reason as secondary text.
- **RECORD PIECES (badge-first).** The verb opens an **Employee ID** scan, and the scan opens a
  quantity screen bound to that operator; everything recorded there posts under that badge's token
  (`POST /shop-floor/operations/{id}/production`) with no second signature screen. When recorded
  good reaches the required quantity, `/production` auto-finishes the step. Sign-out clocks that
  operator out and leaves remaining quantity on the job for someone else to check in. Short-count
  rules, scrap reasons, labor evidence, and draft/on-hold start gates are unchanged. The job
  detail no longer offers a separate Complete or Finish job verb. This is the shape
  **STEPS** and **DOCS** already had on this station — badge-gate *entry*, then write N records under
  the token — and process-step records are quality records, so the precedent is not a lesser one.
  **Attribution is unchanged**: nothing is written without a badge-minted operator token, and the
  audit actor is still the scanned operator, never the station. What changed is *when* the operator
  learns whose name they are recording under — before entering numbers rather than after — which is
  also what makes one tap per finished part possible at all: a signature after the fact is, by
  construction, a second action per piece. Two ways to record on that screen, deliberately unalike:
  the [one-tap **+1 PIECE** lane](#one-tap-1-piece) posts itself after its window, while the keypad
  and the `+5 / +25 / FULL NEST n` row fill the GOOD field and post on **RECORD**.
  - **The 5-minute badge token can expire mid-run, and nothing is re-keyed when it does.** A keyed
    entry refused **401** carries its good/scrap/reason back to the scan screen (*"Saving: 7
    good…"*), and the re-scan saves it and returns the operator to the quantity screen. A one-tap
    delta refused the same way **parks**: the lane stops posting against the dead credential, the
    scan screen states what is held (*"N tapped pcs still waiting to be saved"*), and a re-scan **by
    the same operator, on the same operation** un-parks it.

    A scan proves a credential is **valid**. It says nothing about **whose** the held pieces are, and
    the two must not be confused: every delta is stamped with its `(operator, operation)` pair at tap
    time and may only ever post while that same pair is bound. A scan by anyone else, or on any other
    job, does **not** adopt the held count — it goes to **ORPHANED**, which names the operator and
    the job on the lane, refuses further taps, and offers no "save anyway". Only the original pair
    returning can bank it; otherwise the pieces belong in an office entry. This is not tidiness: the
    endpoint credits the posting token's **TimeEntry** and moves stock against the operation in the
    URL, so a count posted under the wrong pair mis-attributes labour *and* consumes material on
    another work order's part and lot (invariant 6), permanently and indistinguishably from a real
    report.
  - **Unconfirmed reports and pieces.** A keyed report or a one-tap batch whose answer never
    arrived stays in this browser tab. The board does **not** show a confirmation banner or
    trap the operator. The next Employee ID scan by the original operator — at the board, or
    when they open Record pieces on that job — replays the original `request_id`. The server
    looks up that request id first: if the original report already committed, the check
    returns the saved receipt (`replayed`) even after the operation has left `IN_PROGRESS`.
    A later deliberate report then posts under a new request id. Another operator can still
    record; the original request stays pending for its own operator. A 404 or a lost response
    keeps the pending request. A terminal `Operation must be in progress to add completed
    quantity` after the receipt lookup proves that request id never committed, so the pending
    record is dropped. Retries never add quantities twice.
- **CORRECT OVER-COUNT.** The same `KioskCorrectionScreen` as the single-operator mode (quantity to
  remove + a **required** correction-reason tile, distinct from the scrap grid), then a
  **badge-signature scan** saves the walk-back as that operator
  (`POST /shop-floor/operations/{id}/reduce-production`). The signing badge **must have an open
  clock-in on this op**, and the server bounds the walk-back to **their own unapproved** recorded
  evidence — their open clock-in first, then their own earlier unapproved sessions on this op
  (crew-safe: one welder can't erase another's pieces; **approved** labor is excluded — a
  signed-off count needs a supervisor). It **removes good pieces
  over-reported by mistake — not scrap**, and is refused once the op/WO is complete (**409** "ask a
  supervisor"). The success toast quotes the corrected crew total; a verbatim refusal (e.g. "you can
  only remove up to the N piece(s) you recorded on this operation") renders **inline on the
  correction screen** and keeps the quantity + reason so the **right** badge can re-scan.
- **AUTO-FINISH.** When recorded **good** pieces reach the quantity the operation needs, `POST
  /shop-floor/operations/{id}/production` completes the step in the same transaction, closes every
  open time entry on it, and the crew board drops the job. Scrap never auto-finishes. A short count
  stays open. Required process-sheet steps withhold the COMPLETE flip. Replay of the original
  `request_id` returns the saved receipt and does not complete or add quantities twice.
- **LEAVE / SIGN OUT.** Clock-out from the crew station never completes the operation. Remaining
  quantity stays on the job so another operator can check in.
- **HOLD.** The same required blocker-category grid as the single-operator kiosk, then a
  badge-signature scan (`PUT /shop-floor/operations/{id}/hold`).
- **SUGGEST** (Unit Change Log PR 5a). Beside HOLD on the job screen, and **not** a hold: nothing
  about production changes. The same overlay as the single-operator kiosk — an optional title,
  the suggestion and an optional photo (PR 5c) — then, in HOLD's order, a badge scan inside the
  overlay; the badge is minted at submit (with its floor PIN when it has one) and that token uploads
  the photo (`POST /shop-floor/operations/{id}/change-suggestions/photo`, if one was taken) and posts
  `POST /shop-floor/operations/{id}/change-suggestions`, so the **badge holder** is the author of both
  and the audit actor, never the station or the previous operator. A retry by the same badge reuses
  the uploaded photo; another badge uploads its own (the server links only the uploader's photo). The route sits under `/shop-floor`, so
  the badge token's path fence reaches it, while every other change-log write (respond, verify,
  withdraw, supersede) still refuses a badge token. A refusal (bad badge, a part-less job's **409**)
  stays in the overlay verbatim with the text intact; success toasts the `CL-` label and returns to
  the job screen. The idempotency key is kept for a retry by the **same** badge with the same words;
  a different badge takes a fresh key, because the server binds a key to its author and would
  answer anyone else's re-send 409 without saving their suggestion.
- **Your suggestions** (Unit Change Log PR 8). The board's **My jobs — scan or type ID** sheet
  carries a section under "Your open jobs" listing the badge holder's own suggestions and the
  office's answers. It is read with the **same** badge-minted token as the open jobs
  (`GET /shop-floor/my-change-suggestions` beside `GET /shop-floor/my-active-job`, in parallel, each
  failing on its own: a failed suggestions read leaves the section off and the sheet still opens),
  never the station token. It is one read per scan, not polled, and carried on the sheet, so the
  90 s idle reset discards it. The office's response text shows **only when the badge was minted
  with its floor PIN** (owner decision Q1, 2026-12-11): a badge alone, or a typed employee ID, gets
  the rows and *"Engineering responded — open it at /kiosk or a desk"* instead, and the server
  enforces it by leaving the whole response out of the payload (the text, who answered and when).
  A scan with no suggestions to show renders no section at all. There is **no station-wide strip**: the
  station token has no person. Rows and chips as on the single-operator kiosk
  ([My suggestions](#my-suggestions-unit-change-log-pr-8)).
- **RESUME.** Held jobs sit in an **ON HOLD** section under the joinable board, each card
  carrying why it stopped — category, severity and who held it, but **not** the blocker's
  free-text note, which the server does not send to a shared station — and a single RESUME
  verb (never a join target). Confirm overlay → badge signature →
  `PUT /shop-floor/operations/{id}/resume`. Until this existed the station
  could place a hold but not lift one — `kioskStationClient` carried `holdOperation` and no
  twin — so a mis-tap on the floor needed a desktop to undo. See
  [Held work and RESUME](#held-work-and-resume), including why the kiosk resumes past a
  blocker but cannot clear it, why the note stops at the station boundary, and why a resume
  restores rather than releases.
- **STEPS (badge-gated).** The job screen's steps verb ("Steps 2/6", present when the
  operation carries process-sheet steps) opens a badge scan — step records are made in the
  scanned operator's name — then the shared steps panel bound to that badge-minted token
  (see [Process steps](#process-steps-process-sheets-capture) for the capture flow). A
  clock-out that reaches target with required steps outstanding, or a COMPLETE refused with
  `STEPS_INCOMPLETE`, lands the signing operator in the same steps view with the missing
  steps inline. Like every other flow, the 90 s idle reset abandons a half-entered steps
  screen back to the board; a mid-flow 401 (expired badge token) returns to the badge scan.
- **DOCS (badge-gated).** The job screen's **View nest / drawing** button (present when the
  operation's nest carries a reference PDF at the `standard` access level, the only level the
  station's own token sees — see [Drawing / nest viewer](#drawing--nest-viewer)) opens a badge scan — "drawings and nests are
  controlled documents" — then the shared full-screen viewer bound to that badge-minted token
  (see [Drawing / nest viewer](#drawing--nest-viewer)). The job card's inline nest panel is
  info-only (no pre-badge PDF fetch); an expired badge token mid-view renders "Badge session
  expired — rescan to view" inline, never a navigation.

Every verb is server-gated and therefore **non-optimistic** — the kiosk shows a loading state,
reflects only what the server returns, and surfaces rejections verbatim.

### Shared tally — the double-count guard

Quantities are **additive server-side** with no crew de-duplication, so the guard against two
welders both reporting the same 10 pieces is the prominently displayed operation-level tally:
every quantity screen carries the banner **"CREW TOTAL SO FAR: 37 of 50 · 2 scrap — enter only
NEW pieces"**, and the production success toast quotes the new crew total. Train crews to enter
only pieces not yet counted; the tally (`quantity_complete` / `quantity_scrapped` on the queue
row) is server-derived, so all terminals and desktop views agree.

### Idle = flow reset, not logout

After **90 s** of inactivity on any screen other than the crew board, a half-entered flow
(quantities, badge prompt, hold reason) is abandoned back to the board so a walked-away operator
can't block the crew — but the **station stays unlocked**. There is one deliberate exception to
"abandoned": a [one-tap **+1 PIECE**](#one-tap-1-piece) count that is still inside its undo window
is **posted**, not dropped. Those pieces are not a half-entered flow — the tap was the commit, and
the window only ever offered a way out of it that walking away is not. The same holds for Cancel,
the ghost-guard, and **Lock station**. There is no idle station logout: the
station locks only via the explicit **Lock station** button or when a station-authed read gets a
**401** (revoked/expired), which drops the token and returns to the PIN screen. The reset never
fires mid-request. An open **floor-PIN pad** goes with the flow: the reset (and **Lock station**)
clears it, its scan ends as cancelled and writes nothing. While a pad waits on the operator the 90 s
timer is armed even from the crew board, but never while a PIN is with the server.
This differs deliberately from the single-operator mode's idle **logout**:
that mode binds a personal login to the terminal; the crew station holds no personal credential
between actions (operator tokens die in ≤5 minutes on their own).

### Revocation runbook

1. Work Centers → Kiosk Stations → **Revoke** on the station (or
   `POST /shop-floor/kiosk-stations/{id}/revoke`, Admin/Manager). Revocation is an idempotent,
   audited status flip — the row is kept as the issuance record, never deleted.
2. The station's DB row is re-checked on **every** queue read and badge mint, so the tablet
   locks to the PIN screen on its next poll (≤10 s) even though its JWT is still
   signature-valid.
3. Outstanding badge-minted operator tokens are not individually revocable but expire on their
   own in **≤5 minutes**.
4. There is no un-revoke: to bring the terminal back, create a new station (new id → new pinned
   URL) or, for a suspected-PIN-leak only, use **Reset PIN** on a still-active station
   (PIN reset does not invalidate the already-minted 24 h station token — revoke for that).
5. A person's **floor PIN** is not the station's: revoking a station touches no one's PIN. For a
   suspected floor-PIN leak, **set a new PIN** for that person in Users → **Floor PIN** (an Admin,
   or a Manager for Operator / Supervisor / Shipping / Viewer accounts). That stops new sign-ons
   with the old PIN **and ends every badge + PIN session that verified it** — desk, solo kiosk and
   crew-station tokens alike — at its next request (**401** `floor_pin_reauth_required`), because
   each session's `pst` no longer matches. Clearing the PIN does the same. Don't rely on
   deactivating the user instead: deactivation only pauses a session, and once the account is
   reactivated its old refresh tokens, still inside their 7-day window, work again.

### WebSocket credential boundary

All three `/ws/*` channels require an **unscoped access JWT**. Kiosk-scoped operator tokens and
station tokens are refused with close code **1008**, as are API, display and refresh credentials.
Socket admission and subsequent delivery also recheck the live user, active company and any
work-center/work-order parent; idle connections recheck after 30 seconds. See
[API: Real-time Updates](API.md#real-time-updates-websocket). The crew station remains poll-only
(10 seconds); its HTTP scope fence and station revocation behavior are unchanged.

### Rate limits

| Path | Limit | Note |
|------|-------|------|
| `POST /shop-floor/kiosk-stations/station-login` | 5/minute per IP | Same posture as the visitor tablet's PIN unlock |
| `POST /auth/kiosk-badge-token` | 30/minute per IP | Generous — a whole crew taps one terminal — but safe: the endpoint is station-token-gated, not public |

The public `POST /auth/employee-login` (10/minute — see Badge login above) is not used by the
crew station at all.

**Floor-PIN guessing.** Two limits apply:

- **Per person, on both routes:** one cumulative wrong-PIN count across the desk, the solo kiosk
  and the crew station. Every 5th wrong PIN locks that person's PIN for longer — 15 minutes,
  2 hours, 24 hours, 48 hours, 96 hours, then 7 days for each further 5 — and every lock expires.
  A lock of 24 hours or more alerts the company's Admins (`floor_pin.lockout`). Only a correct PIN
  or an Admin's (or in-scope Manager's) unlock, new PIN or clear resets the count. Each attempt is
  counted before the PIN is checked by one conditional `UPDATE` that also sets the tier's lock when
  the count reaches one, committed before bcrypt runs. So racing attempts on one badge each spend
  their own guess, no burst can run past a tier, a lost audit row or a crash never hands a guess
  back, and a locked PIN is refused without running the hash check. **The cost:** anyone who
  knows a badge number can lock that person's PIN by entering wrong PINs, for up to 7 days at a
  time. With the company policy on, that person cannot badge in until the lock ends or an Admin
  (or in-scope Manager) unlocks it, which the alert and the Users page's locked list make quick.
- **Per IP, on the public `POST /auth/employee-login` only:** its own PIN-attempt budget, **60 per
  15 minutes** (key prefix `auth:employee-login:wrong-pin`). Each PIN attempt spends one unit
  atomically when it is checked, so a burst cannot overshoot it, and a correct PIN refunds its unit,
  so correct sign-ins cost nothing. Wrong PINs and attempts against a locked PIN stay spent. When 60
  are spent, PIN attempts from that address answer **429** for 15 minutes; badge-only sign-in, the
  challenge and unknown badges are unaffected, and the unknown-badge throttle's budget is
  untouched. It fails open if its counter store (Redis) is unavailable, like the other login
  throttles.

**A shop behind one internet address.** Every desk and solo kiosk in a building usually reaches the
API through one NAT address, so they share this budget. Correct sign-ins never spend it, so a
normal shift change costs nothing. But if 60 wrong PINs (and attempts against locked PINs) pile
up from that address within 15 minutes, by fumbled PINs or by someone guessing, **every badge
whose user has a PIN is refused at the desk and solo kiosk** with the 429 for up to 15 minutes.
People without a PIN still badge in (where the policy allows it), password sign-in is
unaffected, and the crew station's badge mint charges no IP at all (it is station-token-gated), so
crew stations keep working. The PIN challenge never counts anywhere.

## The component's number on a job card

On a BOM-exploded **assembly** work order, an operation builds a *component*, not
the work order's produced part. The card's `part_number` is therefore the
**assembly's** — not what the operator is holding.

Until 2026-08-21 the component's number reached the floor only through the prefix
baked into `operation_name` when the work order was raised (`"ABC-1 - Deburr"`).
That prefix is a **snapshot**, and it became a problem the moment parts became
renumberable: `POST /parts/{id}/renumber` deliberately does **not** rewrite
operation names, because an operation name on a released work order is part of the
released quality plan (invariant 5). Left alone, the floor would keep building to
an identifier the system no longer recognizes.

So the kiosk queue payload and the dispatch board row now carry
`component_part_number` / `component_part_name`, **derived live from the part** on
every read. `null` on the ordinary case — most operations carry no component — and
the cards render nothing for those. The stale prefix inside `operation_name` is
still displayed exactly as it was released; the live line sits beside it.

This fixes the floor's view for that renumber **and every future one**, with
nothing mutated anywhere.

**`component_part` must stay in the queue load options.** It is a lazy
relationship, and the kiosk queue is polled every 10–15 seconds per station,
shop-wide, so reading it without the eager load costs one extra SELECT per card
per poll. Measured: 2 part SELECTs for a three-card queue with the eager load, 5
without. A test pins the bound between those two numbers.
