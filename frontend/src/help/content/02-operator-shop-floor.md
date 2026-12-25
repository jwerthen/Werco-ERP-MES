# Operator Guide: Running Work on the Shop Floor

**Who this is for:** Operators and team leads who run day-to-day work at a station — sheet metal, CNC, fabrication, welding, paint, assembly, and inspection cells.

**What you'll be able to do:** Sign in at the kiosk, find your most important job fast, start and pause work, record the parts you make (good and scrap), read setup and run instructions, and hand off cleanly at the end of your shift.

---

## Clocking in at the kiosk

When you sign in, the system takes you straight to the **Shop Floor Operations** screen — the kiosk. This is where you spend almost all of your time. The first time you land here, a **First Shift** tour walks the station picker, **+1 piece**, **Process steps**, and **Hold**. Finish or close it once; the next tablet you sign in on will remember.

> Heads up: Your administrator or IT will create your account and give you your sign-in details. At many stations you sign in with your Employee ID instead of a password. Never share your sign-in.

![Shop floor kiosk showing the work queue cards in running order](images/shopfloor-kiosk-queue.png)
*The kiosk opens to your station's work, listed in running order — the first job is what to run next.*

> Heads up: The **SHIFT** marker in the top bar shows the code of the shift running right now (for example **S1** or **S2**), from the shifts your administrator set up on the production calendar. It follows the shop's default shift pattern, so a cell with shifts of its own (a weld shop, for example) may be on a different shift than the marker shows. When two shifts overlap at a hand-off, it shows the outgoing shift until that shift ends. It shows a dash (**—**) between shifts, when no production calendar has been set up, or when the calendar can't be loaded; hover over it to see which. The marker is informational only — it doesn't change what work you see or what you can do.

### Start-of-shift checklist

Run through this every time you start, before you touch a part:

1. **Confirm your station.** Look at the **Work Center Status** cards near the top. The card with the bright outline is your selected station. If it's wrong, tap the correct one (or use the **Change Station** link on a phone/tablet). What you'll see: the screen filters down to just that station's work.
2. **Review the queue.** The job cards are listed in running order — that's your recommended order of work (see [Your work queue](#your-work-queue-what-to-run-first)).
3. **Open the details before a new part.** For any part you haven't run before, tap **Details** first and read the setup and run instructions. Don't start cutting metal on a part you haven't read up on.

---

## The fixed station kiosk (big-button touchscreens)

Some cells have a dedicated wall or machine-side touchscreen that runs a simpler, big-button version of the kiosk, set up by IT for that one station. If your cell has one, it works like this:

1. **Enter your Employee ID** on the on-screen pad and press the arrow. Shop-floor sign-in is Employee ID only.
2. The screen shows **your station's queue**. Tap a job, then tap **CLOCK IN**. That's it — two taps. Jobs your manager put in a running order are at the top, each marked **RUN 1**, **RUN 2**, and so on — work them in that order unless your lead says otherwise. Jobs with no RUN mark come after them. The order is a recommendation: you can still start any job on the list — except one marked **NOT RELEASED** or **WO ON HOLD**: its work order isn't released yet or is on hold, so **CLOCK IN** is greyed out and the job card itself says why and who can clear it. Only a supervisor can clear that. A held job shows **Complete** greyed out with the hold reason. If Complete is greyed out because nobody has clocked in, clock in first.
3. While you're on a job, a banner stays pinned at the top with two big buttons: **RECORD PIECES** (enter good and scrap on the keypad — any scrap makes you pick a reason from the grid, no skipping it) and **HOLD / NEED HELP** (pick why the job is stopping — material missing, machine down, need a supervisor, and so on — then choose whether to page the lead and Jon now or hold only). When the recorded **good** pieces reach the quantity the step needs, the step finishes itself. Scrap does not finish it. Signing out of the job clocks **you** out and leaves any remaining quantity on the step so someone else can check in. A smaller **CORRECT OVER-COUNT** button sits beside the banner buttons for fixing a miscount — see [Fixing an over-count](#fixing-an-over-count-you-entered-too-many).
   - If your count comes up short, the step stays open. Record the pieces you finished, report lost pieces as scrap with a reason, or sign out and leave the remaining quantity for the next operator. See [When your count comes up short](#when-your-count-comes-up-short).
4. **It logs you out by itself** after about 4 minutes of no touching, with a countdown warning first — tap anywhere to stay on. Always sign in as yourself; never work under someone else's Employee ID.

If the screen shows a red **OFFLINE** banner, the kiosk lost its connection — what you've typed stays on screen, but nothing saves until it reconnects. If a button refuses with a message (an earlier step at another station isn't done, something on your machine is on hold), that's the same sequence protection described below — read the message, then run the next job and tell your lead.

---

## Your work queue: what to run first

The job cards are already listed in running order — first card first. The order comes from the system, not your screen, so it's the same order the station kiosks show and the same order your manager set on the Dispatch Board:

1. **Jobs your manager put in a running order come first**, each marked **RUN 1**, **RUN 2**, and so on — the same chips as the station kiosk. Work them in that order unless your lead says otherwise.
2. **Everything without a RUN mark comes after them**, sorted by work order priority — shown as a tag from **P1** (highest) down to **P10** (lowest); P1 and P2 show in red, P3–P5 in amber — then due date, then step order. Overdue jobs are flagged **OVERDUE** in red.

**Run the first job you can start unless your supervisor tells you otherwise.** The order is a recommendation, not a lock — you can still start any job on the list. If you do work something out of order, that's fine — just add a note when you record your work so the next person understands why.

On a phone or tablet, the **Next Recommended Job** strip at the top shows the first job in the queue so you don't have to scroll for it.

![Work queue with RUN-numbered and priority-tagged jobs](images/shopfloor-kiosk-queue.png)
*Work top-down. The first card is what the shop wants run next.*

---

## Finding work fast

If the list is long, narrow it down. The filters are right at the top of the screen:

1. **Work center cards** — tap your station to lock the view to just your cell. Tap **View All** (or **All Work Centers**) to see everything again.
2. **Status pills** — **All**, **Open**, **In Progress**, **On Hold**, **Ready**, and **Due Today**. Tap one to show only that kind of work.
3. **Actionable Only** — turns the list down to just the jobs you can act on right now (open, ready, in progress, or on hold). This is usually on by default when a station is selected.
4. **Search** — type a work order number or part number in the **Search** box to jump straight to it.
5. **Scan** (on phone/tablet) — tap **Scan**, then scan or type a traveler code. A step's code jumps straight to that operation and opens its details window; the job's header code pulls up the whole work order.

> Tip: If your queue looks empty but you know there's work, you probably have a filter on. Tap **All**, turn off **Due Today**, and clear the search box.

---

## Starting an operation

1. Find the job card for the operation you want to run. Its status should read **pending** or **ready**.
2. Tap **Check In**. What you'll see: the status changes to **in progress**, and a green "You are checked into…" banner appears at the top with a running timer.
3. If you need the instructions, tap **Details** to open them in a window.

### What if Check In won't work

If the **Check In** button is greyed out or shows **Waiting**, the job card itself shows the
reason and who can clear it — you do not have to open Details or read a poster. Common reasons:

- **Earlier operations are not finished.** On a sequenced work order the card says
  **Previous operations must be completed first**. Finish those earlier steps, or ask a
  supervisor. A parallel work order (sequential operations off) lets you run its steps in any
  order.
- **The job is on hold.** Someone paused this operation itself. See "Resuming held work" below.
  A held operation stops only itself; to stop the whole job, a supervisor holds the work order.
- **The button says "Not released".** The work order is still a draft — a supervisor hasn't released
  it to the floor yet. You can't start it, and nothing you do here will. Ask your supervisor to
  release it.
- **The button says "WO on hold".** A supervisor has put the whole **work order** on hold. You can't
  check in to or start any of its steps until a supervisor resumes it (**Resume Work Order** on the
  work order). Resuming an operation's hold won't lift it: the screen says **operation hold lifted**
  and names the work-order hold, and the job comes back to your list still marked **WO on hold**. If
  you were already clocked in when the hold landed, you can still clock out and record what you made.
- **The job is blocked.** There may be a reported problem (missing material, machine down, quality hold) stopping it.
- **Complete is greyed out.** The card shows why: nobody has clocked in yet, the operation is on
  hold, or required process steps are missing. An out-of-cal gauge is refused when you record
  the measurement — the steps screen says so — not later at Complete.

What to do: pick the next job in the list and let your supervisor know the top job is stuck.

*Laser nests are the exception to the hold rule:* a laser package's nests never block each other, so
holding one nest leaves the others startable.

---

## Putting work on hold

Pause a job whenever you have to step away or hit a problem you can't fix at the machine.

1. On an **in progress** job, tap **Hold / Need Help**.
2. Pick why the job is stopping. Then choose **Page lead & Jon now** (they are pinged immediately) or **Hold only** (the timer pauses and downtime starts, with no urgent page). Machine down, missing tooling, quality hold, missing material, and Need Supervisor / Lead default to paging. You can flip that choice before you confirm.
3. What you'll see: the status changes to **on hold** and the card turns red-tinted. The footer on the modal says whether lead and Jon will be paged.

> Heads up: Use Hold / Need Help for things like a break, a missing tool, or a question. If you find a **nonconforming or suspect part**, do not just quietly hold it and move on — flag it to quality. Never work around a hold to keep a bad part moving.

---

## Resuming held work

1. Find the job with status **on hold** (the **On Hold** status pill filters to these fast).
2. Tap **Check In**. What you'll see: the job goes back to **in progress** and your timer starts again.
3. If the hold was for a problem, make sure it was actually resolved before you restart.

---

## Recording your work (complete or partial)

Record what you make as you go. There are three ways, depending on how you like to work:

**The fast way — one part at a time:**
- Each time you finish a good part, tap **+1 piece** on the job card. The count records itself after a short pause, and **Undo** takes back a tap that has not been saved yet. This is the simplest method for most stations.
- If a save's outcome is unknown, the original report stays in this browser tab. The next Employee ID scan by the same operator retries that original report. There is no confirmation banner.
- If the card shows **Process steps**, tap it to record measurements and checks. A measurement that is truly out of tolerance offers **Hold + file NCR**, which puts the job on hold and files the report for quality.

**The batch way — several at once:**
1. Tap **More** to open the **Add Completed Quantity** window.
2. Enter the number of **Good parts to add** (or tap **+1**, **+5**, **+10**, or **Remaining**).
3. Enter any **Scrap to add**.
4. Add **Notes** if anything was off.
5. Tap **Add to Completed**.

**At the end of a session — checking out:**
1. Tap **Check Out** to open the **Check Out** window.
2. Enter any **Additional good parts at checkout** — only parts you haven't already counted with **+1 piece**.
3. Enter **Scrap**.
4. Add **Notes** about issues or observations from this session.
5. Tap **End time and save**. This stops your timer and saves your counts.

![Check Out window with good-parts, scrap, and notes fields](images/operation-complete-modal.png)
*Record good parts, scrap, and notes when you check out of a job.*

### How partial vs. full completion works

- If your total completed quantity is **less than the ordered quantity**, the operation stays **in progress**. The progress bar shows how far along it is. You (or the next shift) can pick it right back up.
- When your **good** parts reach the ordered quantity, checking out finishes the step for you. Scrap doesn't finish it on its own — if you scrapped some and are making replacements, the step stays open until you're done.
- When every piece is accounted for — good parts plus scrap you reported — you'll see a green **Target quantity reached** (or **All pieces accounted for**) banner with a **Complete Operation** button — tap it to close the step out. The confirmation tells you exactly how many good and scrapped pieces it will close at.
- On the **Check Out** window you can tick **Complete Op N after checking out** to check out and close the step in one go. The box only unlocks once your check-out accounts for every piece; until then it tells you how many are still unaccounted for.

### When your count comes up short

If the job comes up short — say 8 good out of 10 — **the step does not close at 8.** Every piece has to be accounted for:

- **Pieces you finished but haven't entered yet:** record them (sign out with your count, or use **More** / **RECORD PIECES**). Signing out leaves the remaining quantity on the step for someone else to check in.
- **Pieces that were lost or ruined:** report them as **scrap with a reason**. Then the step can close at 8 good, 2 scrapped.
- **Pieces that were never started** (material ran out, sheets weren't cut): these are **not** scrap. Check out and leave the step open, and tell your supervisor — they lower the quantity on the work order.
- **Someone else is still clocked in:** they need to clock out with their count first, or leave the step open. The kiosk doesn't fill in the count or offer **Report as scrap** while they are on the step — some of those pieces may be theirs.
- **The step before yours already reported the loss** (on a job whose steps aren't sequenced): don't scrap pieces you never received. The screen says so — ask your supervisor to turn on **Sequential operations** for the job.

If the system refuses with "not yet accounted for", nothing was saved — read the message, account for the pieces, or leave it open. On a routed job, the next station can't start the work until this step closes, so tell your lead when you leave one open short.

If you find scrap after a step was already completed, clock out with 0 and tell your supervisor — they decide how it gets recorded (correcting the step's counts while the job is open, or a nonconformance once it is finished).

> Tip: Always enter scrap when it happens, not at the end of the day from memory. Accurate scrap counts are part of our quality records.

### Fixing an over-count (you entered too many)

If you accidentally recorded **more good parts than you actually made** — a double-scan, a typo, or a count entered twice — you can walk it back yourself while you're still checked in to the job:

- **On the fixed station kiosk:** tap **CORRECT OVER-COUNT** on the pinned banner, enter how many good parts to **remove** on the keypad, pick a **reason** from the grid (Double-counted, Scanned twice, Wrong qty entered, and so on — a reason is required), and confirm. On a crew station you'll enter your Employee ID to sign it.
- **On the desktop shop floor:** open the **Add Completed Quantity** window (**More**), flip the toggle at the top from **Add completed** to **Correct over-count**, enter the number to remove and a short reason, and tap **Remove from Completed**.

A few things to know:

- **This is a miscount fix, not scrap.** Nothing moves to scrap — you're correcting the good count. If a part is actually bad, report it as **scrap** with a scrap reason instead.
- **You can only remove what *you* recorded on this operation.** That includes your earlier check-ins on the same step — so if you notice the mistake after checking out and back in, you can still fix it yourself. It never touches a teammate's count on a shared job, and it always asks for a reason — the correction goes on the record.
- **Not counts a supervisor has already approved.** Once your time entry is signed off, it's locked — the message will tell you approved labor needs a supervisor. The same goes for a teammate's count: ask a supervisor to use **Correct count** on the work-order page.
- **Only before the step is finished.** Once the operation is complete (or the whole work order is closed), the button stops working and you'll be told to **ask a supervisor** — fixing a finished operation has to be done in the office because it can affect inventory and cost.
- **If it says no, the reason shows right in the window** (or on the kiosk screen) — read it; it tells you exactly how many pieces you can remove or who to ask.

---

## Reading the operation details and instructions

Tap **Details** on any job card to open the **Operation Details** window. It shows everything you need to run the step right:

![Operation Details window with work instructions and the operation sequence](images/operation-details.png)
*Operation Details: the work order, your current step, instructions, the full sequence, and recent history.*

- **Work Order** — the WO number, part number, and part name. **Open Full WO** jumps to the complete work order page.
- **Current Operation** — the operation name, work center, quantity so far, and status.
- **Work Instructions** — **Setup Instructions** (amber) and **Run Instructions** (blue). Read both before your first article on a new part.
- **All Operations** — the full list of steps for this work order and the status of each. Your current step is marked **Current**. This tells you what came before you and what comes after.
- **Recent History** — the latest events on this operation (who started it, completions, holds), with timestamps.

> Tip: Read the setup and run instructions out loud on a first article. It catches mistakes before you make a batch of them.

---

## Travelers

A **traveler** is the hard-copy routing packet that rides along with a job through the shop. If your cell uses them, the printed traveler lists the part, the operations in order, and sign-off spots.

- To print one, open the full work order (use **Open Full WO** from the details window) and tap **Print Traveler**.
- Where your area requires a traveler, keep it with the parts and fill it in as you go. The kiosk and the paper traveler should always tell the same story.

---

## Good data habits and quality

What you record on the kiosk becomes part of our quality and traceability record. Keep it honest and complete:

- **Log notes for anything abnormal** — a tool change, an unusual reading, a setup tweak, a hold reason. Future you (and the auditor) will thank you.
- **Never bypass a hold for a nonconforming or suspect part.** If a part looks wrong, stop and flag it to quality. Don't work around it to hit a number.
- **Report scrap and rework when it happens**, at the real quantity. Don't round, don't guess later.
- **Don't run a step you can't check into.** If the system says an earlier step isn't done, trust it — the sequence protects the part.

---

## End-of-shift checklist

Before you leave, leave the floor clean for the next shift:

1. **Close out your active job.** Don't leave a job running with you "checked in" if you've stopped working it — tap **Check Out** and save your counts.
2. **Add notes to anything partially done**, so the next person knows where you left off.
3. **Put blocked work on hold** with a clear handoff note about what's wrong.
4. **Tell your lead about any urgent or overdue jobs** that are still open.

---

## Common problems

| Symptom | What to do |
| --- | --- |
| **Check In won't work / shows "Waiting"** | Read the reason on the job card. **Previous operations must be completed first** means an earlier step is not finished — finish it or ask a supervisor. A hold on this operation stops only this step. Run the next job and tell your supervisor which work order is stuck. |
| **Check In shows "Not released" or "WO on hold"** | The work order hasn't been released yet, or a supervisor has put the whole work order on hold. Only a supervisor can fix it (**Release**, or **Resume Work Order**). Run the next job and tell your supervisor which work order it is. |
| **My completion says "Clock in to this operation before completing it"** | Nobody has ever clocked in to that operation, so it can't be booked as finished. Check in first (even briefly), then complete. Your own session doesn't have to still be open — any recorded time on the operation satisfies it. |
| **My completion was rejected** | Make sure the quantity is a whole, non-negative number and isn't more than what's ordered. Try again and add a note. If it keeps failing, get your supervisor. |
| **Complete says "not yet accounted for"** | Your good count is short of what reached the step. Record the pieces you finished, report lost pieces as **scrap with a reason**, or check out and leave the step open — pieces that were never started aren't scrap; tell your supervisor so they can lower the quantity. See [When your count comes up short](#when-your-count-comes-up-short). |
| **Check out says the step "is already complete"** | Someone (a supervisor or your lead) closed the step while you were still clocked in. Check out with **0** pieces and tell your supervisor about any extra parts you made. |
| **Correct over-count won't remove the parts** | You can only remove what *you* recorded on this operation (your current check-in plus your own earlier ones), and only before the step is finished. If it says to *ask a supervisor*, the operation is already complete — a supervisor fixes it in the office. If it says you can only remove a smaller number, that's all you personally counted that isn't already approved — approved labor and a teammate's count need a supervisor's **Correct count** on the work-order page. |
| **The queue looks wrong or empty** | You probably have a filter on. Tap **All**, turn off **Due Today**, clear the **Search** box, and confirm the right station is selected. Tap **Refresh** if needed. |
| **Priority looks incorrect** | Don't re-order jobs on your own outside of policy. Raise it to your supervisor with the work order number and the reason. |
| **The card shows the wrong station** | Tap the correct **Work Center Status** card (or **Change Station**) to re-select your cell. |

## Where to get help

Ask your supervisor or team lead first. For sign-in or account problems, contact your administrator or IT. Not sure what a word like **traveler**, **operation**, or **NCR** means? Check the **[Glossary](./glossary.md)**.

---

## Try it

Run these two short drills on a training or sandbox work order, with your trainer watching.

**Drill A — Normal flow**
1. Use **Search** to find a work order.
2. Tap **Details** and read the setup and run instructions.
3. Tap **Check In** to start the operation.
4. Tap **+1 piece** a couple of times to record a few good parts (this is a partial — the job stays in progress).
5. Tap **Check Out**, add any remaining parts and a note, then **End time and save**.

**Drill B — Exception flow**
1. **Check In** to a job.
2. Tap **Hold** to pause it for a pretend issue.
3. Tell your trainer the hold reason (practice the handoff).
4. Find the job under the **On Hold** pill and tap **Check In** to resume.
5. Finish the quantity, then use **Complete Operation** (or **Check Out** with the final count) and add a closing note.
