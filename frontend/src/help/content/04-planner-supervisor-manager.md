# Planner, Supervisor & Manager Guide

**Who this is for**

Planners, buyers, supervisors, shop managers, and quality leads — anyone who sets up the work, decides what runs next, keeps materials flowing, and watches the numbers. If you create work orders, schedule jobs, buy material, or sign off on quality, this guide is for you.

**What you'll be able to do**

- Run a daily opening check across the Dashboard, schedule, shop floor, and your queues.
- Set up the data a job needs to run: parts, BOMs, and routings.
- Create, release, and complete work orders, and print travelers.
- Schedule and dispatch jobs, set priority (with a reason on the record), set the run order operators see at each machine, and rebalance overloaded machines.
- Create purchase orders, send them to vendors, and run MRP to catch shortages.
- Turn customer RFQs into quotes and quotes into work orders.
- Oversee quality: NCRs, CARs, FAIs, scrap reason codes, calibration, traceability, and complaints.
- Read the analytics and reports that tell you how the shop is doing.

> Tip: Read **01 — Getting Started** first if you haven't. It covers signing in, the side menu, the Dashboard, and search — this guide assumes you know those.

---

## Daily opening checklist

Start your shift with a five-minute sweep. It tells you what's late, what's blocked, and where the pinch points are before the floor gets busy.

1. Open the **Dashboard** (the home `/` screen).
   - **What you'll see:** exception tiles for **Overdue work orders**, **Blocked / on hold**, **Machines down**, and **Open NCRs** (red or amber when there's something to act on, green when clear); health tiles for on-time delivery, work due in the next 7 days, active work orders and operations done today; the **Late and at-risk jobs** table beside **Machine status**; and **Today's output** beside a 7-day **Machine load** grid (amber is 90%+, red is over capacity).
   - Note anything red or amber — that's your first work of the day. Click a tile or row to go straight to it.

   <!-- TODO(screenshot): images/dashboard.png shows the old customizable dashboard; recapture it from the fixed dashboard (2026-12-16). -->
   ![Dashboard with exception tiles, late jobs, machine status and machine load](images/dashboard.png)
   *The Dashboard gives you the shop at a glance the moment you sign in.*

2. Open **Scheduling** (in the side menu).
   - **What you'll see:** a stats strip across the top — **Unscheduled**, **Scheduled**, **Overdue**, **Overloaded WCs**, and **Hours Remaining**.
   - Check the **Unscheduled** count (jobs waiting for a slot) and **Overloaded WCs** (work centers booked past capacity). The **Dispatch Queue** lower down shows the most urgent jobs at the top.

3. Open **Shop Floor** (under the Shop Floor menu) or check the Dashboard's **Machine status** panel.
   - Confirm what's running and look for anything on hold or blocked.

4. Clear your inbound and quality queues.
   - In the **Warehouse** screen, open the **Receiving** tab and check the **inspection queue** for material waiting to be accepted.
   - In **Quality**, scan the **NCR**, **CAR**, and **FAI** tabs for open items that need attention.

> Heads up: Overdue and blocked work won't fix itself. If a job is blocked, open it and check its **Blockers** panel (see "Creating & releasing work orders" below) so the reason is on the record.

---

## Engineering data: Parts → BOM → Routing

A job can only run if the part is set up properly. The order is always the same: **the part exists → it has a released BOM (if it's an assembly) → it has a released routing**. Get these right and work orders auto-fill themselves.

### Create a part

1. Open **Parts** (under Engineering) and click **Add Part** (or press **Ctrl+N**).
2. Fill in the part number, name, type (for example manufactured or assembly), and any customer part number.
3. Save. You can open any part from the list to see its detail, BOM, and routing.

![Parts list with search and the Add Part button](images/parts-list.png)
*The Parts list is the master catalog — everything you build or buy starts here.*

### Build and release a BOM

A BOM (bill of materials) is the recipe — the components and quantities that go into an assembly.

1. Open **BOM** (under Engineering).
2. Create a BOM for the assembly part, then add line items (component part + quantity).
3. **Importing instead?** Use the import option, choose your file, and **preview** the result before you commit. The preview shows you exactly what will be added so you can catch mistakes; you can optionally auto-create any missing component parts during import.
4. When the recipe is correct, **Release** the BOM revision so work orders can use it.

![BOM editor showing component line items and the release control](images/bom.png)
*Release a BOM only when it's right — released BOMs feed straight into work orders.*

> Heads up: Editing a released BOM means making a new revision, not quietly changing the old one. This preserves the history that audits depend on.

### Build and release a routing

A routing is the sequence of operations — the steps, the work center each runs on, and how long setup and run take.

1. Open **Routing** (under Engineering) and create a routing for the part.
2. Add operations in order. For each, set the **operation name**, the **work center**, and the **setup** and **run** times.
3. Review the sequence, then **Release** the routing so it's available for production.

![Routing editor with operation sequence, work centers, and times](images/routing.png)
*A released routing is what makes a work order's operations appear automatically.*

---

## Creating & releasing work orders

A work order is one job: build this part, this quantity, by this date. If the part has a released routing (or, for assemblies, released component routings), the operations fill in for you.

### Create a new work order

1. Open **Work Orders** and click **New Work Order** (top right of the list).
2. **Part \*** — start typing in the **Search parts, assemblies, or BOM components** box and pick from the list. Only manufactured parts and assemblies appear here.
   - **What you'll see:** once you pick a part, a readiness panel tells you either "Selected part is ready for a work order" (green) or lists what's missing.
3. **Quantity \*** — enter how many to build.
4. **Priority** — choose from **1 - Critical**, **2 - Urgent**, **3 - High**, **5 - Normal**, **7 - Low**, or **10 - Lowest**. (Priority runs 1–10, where 1 is the most urgent.)
5. **Customer Name** — type to search existing customers and pick one, or type a new name and click **Create "…"** to add it on the spot.
6. **Customer PO #** and **Due Date** — fill in if you have them.
7. **Operations** — review the auto-filled steps. You'll see a green banner like "Auto-populated from routing Rev …" or "Auto-populated from BOM component routings." You can edit setup/run minutes or work centers; rows you change turn yellow. If there's no released routing, you'll get a prompt to **Add operations manually**.
8. Click **Create Work Order**. You'll land on the work order's detail page.

![New Work Order form with part search, quantity, priority, customer, and the operations table](images/workorder-new.png)
*Pick a part with a released routing and the operations fill themselves in.*

> Tip: If the readiness panel blocks you, the part isn't ready (usually no released routing or BOM). Fix the engineering data first — see the section above.

### Laser nest jobs (no part needed)

A laser-cutting job run straight from an Ermaksan nest package is the one kind of work order that doesn't need a part. On **Work Orders**, click **Import Nest Package** (next to **New Work Order**), upload the zipped nest package or a nest-report PDF — single or multi-page; a multi-page report is split into one row per nest, with the page range shown on each row — or point at a server folder, review the rows the system read from each sheet — the values are editable, and low-confidence fields are highlighted for you to double-check — pick the laser and an optional **due date** in the dispatch strip (the Ermaksan fiber laser is pre-selected; a row's **Work Center** column can send that nest to a different laser), and import. That creates a **draft laser cutting work order** on its own unless you check **Release immediately**: its quantity is the total planned **sheet runs** (not pieces), and the list shows **Nest package** where the part number would be. Every laser nest row also carries a **Laser Nest** badge, including after an assembly is attached and the part cells show that assembly's number and name, and including Deleted-tab rows and cards. Release the draft when you want the package on the laser's floor queue — every nest is then startable, and operators can run them in **any order**. A routed job now pools the same way *within* a work center (all the steps sitting on one machine go ready together and run in any order), so the two differences that remain are laser-specific: a nest package pools **across** lasers when its nests are spread over more than one machine, and **holding one nest does not stop the others**. On a routed job, holding any one step at a machine stops every step of that job at that machine until the hold is cleared. To re-import the package, add a nest by hand, change the due date, or move a nest to another laser later, open that work order and use its **Laser Nest Package** card. (You'll see the button if you're an admin, manager, or supervisor.)

**Seeing what's left to cut.** On a laser work order, the strip pinned at the top of the page shows the runs left, how many nests are still open, how many are cutting now or on hold, and the runs left on each sheet size. Below it, the **Laser Nest Package** card lists one row per nest, with the nests still to cut first and finished ones folded away; the chips switch between **Left to cut**, **On hold**, **All**, and **By sheet**. **Find a nest or operation** jumps to a nest by name, CNC number, program name, or part number: type to narrow the matches, tap a row or press Enter for the first match, and Esc clears. Each row's CNC number and **PDF** button open that nest's PDF in one tap, and its **More** button holds the rest: the work center, Hold nest / Clear hold, attaching or detaching the PDF, Replace, Edit, Set assembly, and Cancel.

**Changing the assembly a laser nest job is cutting for.** On the work order detail page, the **Assembly** tile works like Customer and Customer PO: click the pencil, pick the assembly (or **No assembly** to clear), then save. The picker lists **main assemblies** only — an assembly that is not a component of another active BOM — because the nest is attached to the top-level assembly, not to a part that makes it up. **Nests with no assembly** uses the same picker. If a job was already tagged with a sub-assembly, that current number still shows so you can change it to a main assembly. That one choice is stored on every live nest of the job, so the work-order list, the detail page, the floor screens, and **Nests with no assembly** all show the same assembly. Admin, manager, and supervisor can do this.

**Linking a standalone nest job to a parent assembly.** On a part-less laser work order, **Link parent assembly** (or **Change parent assembly**) opens a searchable picker of eligible assembly work orders. Search by work order number, part number, part name, customer, or PO, then save. Choose **No parent assembly** to unlink. The list includes draft, released, in-progress, and on-hold assembly jobs the shop can still link; finished, cancelled, and already-linked parents stay out. If this job is already linked, that parent stays selected even when it would otherwise be filtered out. Admin, manager, and supervisor can do this.

**The review step suggests the sheet for you.** For each nest row, the system looks up the sheet stock that matches what it read off the sheet — thickness, grade, and size — and fills the **Sheet** picker in for you when exactly one part in your material list fits. When it isn't sure it fills in nothing and offers a short list instead, with a one-line reason for each ("`0.250-60X120-A36` and `0.250-60X120-CS` both fit this nest's spec. Pick the one this job runs."), and when it can't tell at all — an unreadable thickness, or a nest report that never named a grade — the row stays blank for you to pick. Rows also show what's on hand and warn you when the package as a whole needs more sheets than you have, so a shortage shows up here rather than a month later when the count disagrees.

Treat every one of these as a **suggestion you're confirming, not an answer**. Nothing is tied until you import, and the tie is what pulls sheets out of inventory when the nest is finished — into the job's as-built record, which doesn't unwind on its own. Read the row, fix it if it's wrong, then import. A blank sheet on a row is fine too: that nest simply runs untied and its material won't be deducted. Adding one nest by hand (**Add Nest** on the Laser Nest Package card) doesn't suggest anything — with one nest in front of you, you're already looking at the sheet you're describing.

### Release, start, complete, and print

On the **work order detail** page, the action buttons in the top-right change with the job's status:

1. **Release** — turns a draft into a released job so it's available on the floor and in scheduling. Release is the authorization step: until a job is released, the floor can't check in to it or start any of its operations — operators see **Not released** and are told to ask a supervisor.
2. **Start** — moves a released job into progress (admin, manager, or supervisor only). It works on a **released** job only; it won't start a draft and it won't take a job off hold.
3. **Hold Work Order** — stops the floor on a released or in-progress job (admin, manager, or supervisor; you confirm first). While it's on hold nobody can check in to it or start an operation, and operators see **WO on hold**. Anyone already clocked in can still clock out and record what they made — and if theirs was the job's last open step, finishing it completes the work order, hold or not. A draft can't be put on hold — it isn't on the floor yet.
4. **Resume Work Order** — lifts that hold (admin, manager, or supervisor). The system puts the job back where its record says: **In progress** if it was released and work had started, **Released** if it was released but nothing had been worked, or **Draft** if no release is on record (even if work had started) — then it tells you to release it, and its unstarted steps come off the floor until you do. Resume Work Order doesn't clear an *operation's* own hold; that is still **Clear Hold** on the operation row.
5. **Complete** — finishes the job; you'll be asked for the quantity completed and quantity scrapped. The window starts from what's already recorded. Booking more than the floor recorded needs a short written reason (it goes on the audit trail with your name), and if you finish **below** the ordered quantity the shortfall has to be covered by scrap with a reason — otherwise leave the job open.
6. **Print Traveler** — opens the printable traveler that goes out to the floor with the job.

On a job that's on hold, an operation row's **Complete** is greyed out for any step that hasn't started yet — completing it would start it — so resume the job first. A step that was already running when the hold landed can still be completed.

**Completing an operation from the office — a short count is scrap with a reason, or it stays open.** An operation row's **Complete** opens a window pre-filled with the good and scrap totals already recorded on the floor (not the target):

- A step closes only when **good + scrap** cover every piece that reached it. If you enter less, the window shows **SHORT** with a **Report n as scrap** shortcut, and the button becomes **Save progress · leave open** — it saves your numbers and the step stays open. Scrap you add needs a reason; scrap already recorded is never lowered here.
- **Pieces that were never started are not scrap.** Leave the step open and lower the work order's quantity instead — the system won't let you lower it below what a step has already accounted for.
- Recording **more good than the floor counted** asks *"Why record more than the floor counted?"* — a required reason saved with your name. A step nobody ever clocked into needs no reason. The **Use floor count (n)** shortcut fills what the floor recorded; **Book n good (needs a reason)** is the full count, and asks why.
- **Scrap found after a step completed** can be added from the operation's edit form, with a reason, but only for pieces that are still unaccounted (it never lowers what is recorded). If pieces that were counted good turn out bad while the job is still open, lower the good count first (Correct count, which reopens the step — this works on a step nobody clocked in to as well), then complete the step again with the scrap. Once the job is **complete, closed or cancelled**, its counts can no longer be corrected: record the bad pieces as a nonconformance (NCR) against the finished work instead.
- On a job whose steps **aren't sequenced**, a loss declared at an earlier step isn't credited to the later ones. If a later step is refused for pieces it never received, turn on **Sequential operations** for the job before that step closes — don't have the floor scrap them a second time. Once the job has steps closed short, the sequencing switch is locked where flipping it would change what those closes meant.
- Raising the order quantity after a step has completed is refused — open a new work order for the extra units.
- If someone is **still clocked in** when you close a step short, the window says who and offers **Clock them out and close** — they're clocked out without counting pieces they haven't reported, so check with them first.
- Rows with work in progress show an **n unaccounted** chip next to the quantity, so you can see which steps still need a count, scrap, or a decision.
- If the job changed while the window was open — put on hold, released, or a step closed from the floor — the refusal stays in the window and the page reloads underneath it, so the row's buttons and the window's figures show the job as it is now. Check them before you submit again.
- On a routed job a step left open short holds up the steps after it — that's deliberate: account for the pieces or re-plan the quantity.

**Keying paper labor for a held job.** A back-entry clock-in on the Shop Floor **Time Clock** is refused on a job that's on hold, the same as a live one. Resume the work order, key the labor, then put it back on hold. If Resume sends the job back to **Draft** (no release on record), the back-entry is refused until it's released and a draft can't be held, so **Release** it first, key the labor, then hold it again right away — releasing puts its unstarted steps back on the floor until the hold lands.

The detail page also shows the work order's quantities, due date, priority, customer, material requirements, operation progress, attached drawing PDFs, and a **Blockers** panel where you (or an operator) can **Report Blocker** — pick the operation, a category (material missing, machine down, tooling missing, quality hold, and so on), and a severity. Open blockers can be marked **Resolve** with a note when cleared.

![Work order detail page with status actions, info, materials, and blockers](images/workorder-detail.png)
*Everything about one job lives here — release it, run it, print the traveler, and clear blockers.*

### Correct an operator's over-count

Operators can walk back their **own** miscounts from the floor, but two cases need you: a count that's already been **approved**, and a count recorded by **someone else**. For those, each operation row on the work order detail page has a **Correct count** action (shown when the operation has a recorded count; admin/manager/supervisor only):

1. Click **Correct count** on the operation row.
2. Enter the **quantity to remove** and a **reason** — the reason is required and goes on the audit trail with your name.
3. Confirm. The operation's completed count (and the work order's rollup) drop by that amount.
4. If the operation is already **finished** and the lower count would leave it short, the window tells you so and offers **Reopen Op N and correct**. Confirming reopens the step (it goes back to in progress) and applies the correction; the steps after it that haven't started go back to waiting. If a later step already finished with those parts, correct that one first.

What it can and can't do:

- **Any operator's counts** on the operation — you don't need to be clocked in, and it works from the office. It removes from **unapproved** time entries only (newest first).
- **Approved labor is locked.** If some of the count is on approved entries, the refusal tells you how much is correctable and how much is approved — **unapprove** the entry first (Time Entries approval), then correct.
- **A finished operation *can* be corrected here — that's the difference between your button and the operator's.** The operator is told to "ask a supervisor" once the step is complete; this is where they're asking. If the operation consumed tied material, correct the count **first**, then use **Return material** on the work order's Materials panel to put the material the lower count no longer accounts for back on its lot.
- **Not on a finished job.** A completed, closed or cancelled **work order** is refused for everyone — its production record is closed.
- **This is a miscount fix, not scrap.** Nothing moves to scrap, and the job's status doesn't change unless you choose **Reopen**. Bad parts are reported as scrap with a scrap reason instead.
- **Everything is recorded** — the amount removed, which time entries it came off, your reason, and your name land on the tamper-evident audit trail.

If the correction is refused, the reason shows right in the window — it tells you exactly what's correctable.

You can also browse and filter every job from the **Work Orders** list.

![Work Orders list filtered by status and customer](images/workorders-list.png)
*Filter the Work Orders list to find drafts to release or jobs to check on.*

---

## Scheduling & dispatch

The **Scheduling** screen (titled **Production Schedule**) is where you decide what runs where and when. It has three parts: the **Machine Capacity** overview, the weekly board, and the **Dispatch Queue**.

### Read the board

- The **Machine Capacity** cards show each work center's weekly load with a Mon–Sat strip of daily chips. Colors run green (open) → yellow (70%+) → amber (90%+) → red (over capacity).
- The weekly board lays out scheduled jobs by work center across the days. The stats strip up top counts **Unscheduled**, **Scheduled**, **Overdue**, **Overloaded WCs**, and **Hours Remaining**.
- Use the **Today** button and the arrows to move between weeks.

![Scheduling board with the machine capacity heatmap, weekly grid, and dispatch queue](images/scheduling.png)
*Drag jobs across the grid; the capacity chips warn you before you overload a machine.*

### Schedule and move work

1. **Drag a job card** to a different day or work center to reschedule or reassign it. Drop it on a date cell to schedule it there, or on a work-center row header to move it to that machine.
2. **Click a job** to open the schedule dialog, then pick a start date and work center and confirm.
3. **Earliest** — use this to drop a job into the soonest available slot in one click.
4. **Auto-Schedule All** — places every unscheduled job into its earliest available capacity at once.

### Prioritize and bulk-edit from the Dispatch Queue

The **Dispatch Queue** lists open jobs with the most important work at the top — priority first, then due date (WO number breaks ties). The order comes from the system, not your screen. Jobs whose current step has a running order on the Dispatch Board also show the same **`RUN 1`, `RUN 2`, …** chip the operators see, in the **Run** column — that's context so you can see the floor order from here; it doesn't change how this list is sorted, because a RUN number belongs to one machine and this list spans all of them. From here you can:

1. **Set priority** per job (1–10). When you change priority you can enter an optional **Priority reason** — that reason is saved with the change, which keeps the record clear for traceability.
2. Use the **Bulk** panel to select several jobs and **Apply** a priority, **Move** them to another work center, **Shift Dates** by a number of days, or **Schedule Selected Earliest**.
3. Search by WO# or part, and filter by work center, to focus the list.

> Tip: When a capacity chip is red (over 100%), the machine is overbooked that day. Drag a job off it, shift its dates, or move it to another work center to rebalance before the day arrives.

### Triage stale drafts and late jobs (Flow Cockpit)

**Flow Cockpit** (sidebar → **Production → Planning → Flow Cockpit**, or `/flow-cockpit`) is the daily triage screen for drafts that never left the office and jobs that are late, due soon, or blocked.

- The strip at the top counts **stale drafts** (older than 14 days), **overdue**, **at risk** (due within 72 hours), and **blocked**.
- **Stale Draft Triage** lists DRAFT work orders. It opens on drafts older than 14 days; switch to 7 days, 30 days, or all drafts, and narrow by search, customer, or assembly. Admin / Manager / Supervisor can **Release** (the same checks as Work Orders), **Cancel**, or — Admin / Manager — **Archive**. Bulk actions ask you to confirm, and a refused job is named with the reason.
- **Late-Risk** lists active jobs that are past due, due within 72 hours, or blocked / on hold, most urgent first. Each row shows the current operation, work center, and blocker. Click the work order number to open the job.

### See every due date at a glance (Due Dates)

**Due Dates** (sidebar → **Production → Due Dates**, or `/due-dates`) shows when work orders are due, with three tabs: **Calendar** (a month grid), **Timeline** (each job's planned span against its due date) and **Due board** (one column per week, plus an **Overdue** column). It is look-only: nothing on this page changes a work order — open the job or Scheduling to move it.

- Pick which date places a job: the **promise** date (must-ship-by when it is set, otherwise the due date), the **due** date, or the **must-ship-by** date. You can also narrow the page to one customer. The tab, month, date choice and customer stay in the page address, so a reload or a shared link opens the same view.
- Every job carries one colored status: **Late** (red — released, running or on hold, and its promise date has passed; the same jobs the daily late-jobs email and the Work Orders *Late* filter count), **At risk** (amber — on hold, or scheduled to finish after its promise date), **On track** (blue), **Not released** (slate — still a draft) and **Complete** (green). Late and at-risk are always judged on the promise date, whichever date you chose to place jobs by.

### Tell the floor what to run first (Dispatch Board)

Scheduling decides *what week* a job runs. The **Dispatch Board** (sidebar → **Production → Dispatch Board**, or `/dispatch`) decides **what order** the operators at a machine run their jobs in today. Don't confuse it with the Dispatch Queue panel above — that one sets priority and dates; this one sets the running order operators actually see.

The board has two views, switched at the top: **Work orders** (where it opens) and **Machines**. The search box and the **Late / Running / Held / Machine** filters stay in the page address, so a filtered board survives a reload and can be shared.

**Work orders — the shop-wide plan.** The **Plan** section lists work orders in the order the shop should run them; **Not in plan** lists every other open work order, drafts included. Every machine follows the plan: a planned job's work comes before everything else at each machine it touches, and one job's steps stay together there. Add a work order with **Add to plan** (to the end) or **Add at position…**, or add every one shown with **Add all N by promise date**, which asks before saving. Reorder with drag, or with **Move up / Move down / Move to top / Set position…**; **Remove from plan** takes a job back out. Expand a work order to see its steps. A routed job runs in routing order, so its steps are display-only. A pooled or laser job lets you order its steps at each machine, move a step with **Move to machine…**, or move several at once with **Move selected to…**. Steps of a job on hold can't be reordered until the hold is cleared. Every change saves straight away. If another planner changed the board first, your change is put back, the board refreshes, and you try again. Nothing is silently overwritten.

**Machines — one column per machine**, with every job currently queued at it. Machines with nothing queued still get a column, so you can hand work to an idle machine. Each column shows its queued hours, and labelled bands mark where one planned work order's jobs end and the next begin.

**Getting across a wide board.** With a machine per column the board runs off the right of the screen, so there are four ways to move sideways, and none of them need you to scroll the page first — the board is sized to end at the bottom of the window, which keeps its own scrollbar and the header's **‹ ›** buttons on screen wherever you are:

- **Swipe** sideways on a trackpad, anywhere over the board.
- **Scroll wheel** — a plain wheel pans the board sideways whenever there is nothing left to scroll down to in the columns; hold **Shift** and the wheel always pans sideways.
- **The ‹ and › buttons** next to **Refresh** step two machines at a time. They grey out at each end.
- **Drag the scrollbar** under the columns.

A soft fade down the right edge means the board continues past it; the fade disappears at the last machine.

If a machine was deactivated while it still had jobs queued, the board doesn't hide that work: the machine shows up first, marked **DEACTIVATED**, with a red callout in the header. Its column is read-only — you can't re-order its cards or drop new work on it — but each card's **Move to machine…** dropdown still works (listing active machines only), so you can move the stranded jobs off it. The column disappears once its queue is empty. (Deactivating a machine that still has live jobs is now refused outright, so this mostly covers machines deactivated before that rule existed.)

1. **Drag a card up or down** inside a column to set the order. The number on the left of each card is the run order — 1 runs first. A card can't cross a work-order band ("Work orders run in plan order — reorder work orders to change this"); to change which job goes first, reorder the work orders.
2. **Drag a card to another column** (or use the card's **Move to machine…** dropdown) to move that job to a different machine.
3. **No mouse?** Every card has **Move up** and **Move down** buttons that do exactly what dragging does, and the machine dropdown covers the across-columns move. Each change is announced so it's usable start to finish from the keyboard.
4. **Refresh** re-reads the board. A job an operator is clocked into is held in place: you can't pick that card up or send it to another machine until they clock out. Its position still shifts as the jobs around it are reordered — moving the job above it down moves it up.

**What operators see.** Everywhere work is listed as a queue — the kiosk, the crew station, and the desktop Shop Floor pages (**Time Clock** and **Operations**) — the jobs you ranked show a **`RUN 1`, `RUN 2`, …** chip and sit at the top of the queue, in your order: planned work orders first, in plan order, then jobs ranked on a machine column. A work order on hold drops out of that group until the hold clears. Jobs you haven't ranked come after them, sorted by priority, then due date, then operation number. On the Operations page viewed across all machines, jobs group by machine in the board's column order, with each machine's jobs in the order you set. When your change alters what a machine should run next, the operators there get an amber **RUN NEXT** strip naming the job and who moved it, plus an in-app notification if they are clocked in. The strip stays until they tap **Got it**.

> **The run order is a recommendation, not a lock.** Operators still see every queued job and can start any of them. Use it to say "run these three first" — not to stop someone from picking up the right job when plans change on the floor.

> **Moving a job to another machine drops its machine rank.** The order you set belongs to the machine you set it on. If its work order is in the plan, the moved job lands at the bottom of that work order's group on the new machine. Otherwise it lands at the bottom of the new machine's column with no number. Re-rank it there if it needs to go first.

---

## Purchasing & MRP

### Create a vendor and a purchase order

1. Open **Purchase Orders** (the **Purchasing & Receiving** screen). It has two tabs: **Purchase Orders** and **Vendors**.
2. To add a supplier, click **New Vendor**, fill in the code, name, and terms, then **Create Vendor**.
3. To raise a PO, click **New PO**, choose the vendor, add part lines with quantities and unit prices, then **Create PO**.
4. On a draft PO in the list, click **Send** to send it to the vendor (you'll be asked to confirm).

![Purchasing screen with the Purchase Orders and Vendors tabs](images/purchasing.png)
*Create vendors and POs here, then send the PO when it's ready.*

> Heads up: Button visibility follows your role. **New PO** shows for Admins, Managers, and Supervisors; **New Vendor** and **Send** are Admin/Manager only. If a button described here isn't on your screen, that step needs a manager. A PO's **Required Date** is optional — leave it blank if you don't have one.

> Heads up: To actually receive material and run receiving inspection, use the **Receiving** tab in the **Warehouse** screen — that's covered in the Warehouse guide. Purchasing is where the order is created and sent.

### Bring back a deleted PO

A deleted purchase order isn't destroyed — it's kept for audit and can be put back. This is the screen that does it, and it's where the Receiving guide sends your warehouse staff when they delete a PO by mistake.

1. On the **Purchase Orders** tab, switch the **Active / Deleted** toggle (next to the search box) to **Deleted**.
2. The list becomes the deleted POs only, with two extra columns — **Deleted** (when) and **Deleted By** (who). Search works the same way.
3. Click **Restore** on the row. The PO comes back in **exactly** the status it had when it was deleted — restoring changes nothing else about it.

> That last point has a consequence worth reading before you promise anyone their PO is back. A **sent** or **partially received** PO returns to the active list *and* to the warehouse's receiving list, which is the usual case. A **closed** or **cancelled** one comes back too, but the active list hides those statuses by default, so it will not appear there — the app tells you so in the toast after you click Restore, naming the status. A **draft** or **approved** PO returns to the active list but not to the receiving list, because nothing can be received against a PO that has not been sent. Nothing is lost in any of these cases; the record is live again, and changing its status is what puts it back on the list you are looking at.

- **Who can:** *Managers and admins* get the **Restore** button. Anyone who can view POs can open the **Deleted** view and read it — so a supervisor can find the PO and tell you it's there, but can't restore it themselves.
- **Why the Deleted view is separate rather than mixed in:** a deleted PO and a live one must never sit in one list. The two views are mutually exclusive, and the deleted rows carry no **Print** or **Send** buttons — a PO that no longer exists is not a document to hand a vendor.
- **If the vendor was deleted too, Restore is refused** with a message naming it: the vendor has to come back first, or you would have a live order pointing at a supplier that no longer exists. Bring the vendor back on the **Vendors** tab (next section), then come back and restore the PO.
- **Check "Deleted By" before you restore.** If someone deleted it deliberately — cancelled with the vendor, or a duplicate they cleaned up — restoring it puts it back on their receiving list. It's a two-second question and it's the reason that column is there.

### Bring back a deleted vendor

Same idea, same place, one screen over — and it works exactly like the PO version, so if you've done one you've done both. Deleting a vendor doesn't destroy it; the record is kept for audit and can be put back.

1. On the **Vendors** tab, switch the **Active / Inactive / Deleted** toggle to **Deleted**.
2. The list becomes the deleted vendors only, with three extra columns — **Restores As** (what state Restore will hand it back in), **Deleted** (when) and **Deleted By** (who).
3. Click **Restore** on the row.

> Heads up: **A restored vendor comes back in the state it was in when it was deleted — including switched off.** If somebody had deactivated that supplier before deleting it (lapsed certification, a quality problem, a dispute), Restore does **not** hand it back as an active, orderable supplier. That is deliberate: undoing a delete puts a *record* back, it does not re-approve a supplier, and quietly re-approving one is exactly the mistake an AS9100D approved-supplier list can't afford. When that happens the app tells you so in the toast — the vendor is back, but it stays off the Vendors list and off purchase orders until someone reactivates it, and it tells you where to find it.
>
> **Vendors deleted before this feature shipped always come back switched off**, whatever they were before. The system was not recording the on/off state at the time those were deleted, so it genuinely does not know — and rather than guess "active" and hand you a supplier the shop may have switched off on purpose, it hands you the record switched off and asks you to make the call. Expect this for anything deleted early on; it is the app being careful, not a bug.
>
> To actually put it back in service: on the **Vendors** tab switch the toggle to **Inactive**, click **Edit** on the row, tick **Active**, and save. That is where every restored-but-switched-off vendor waits, and it is a normal vendor edit — audited like any other, and a deliberate decision by a named person rather than a side effect of undoing a delete. If you were expecting a restored vendor to appear on the Vendors tab and it didn't, this is why — check the toast you were given.

- **Who can:** *Managers and admins* get the **Restore** button. Anyone who can view Purchasing can open the **Deleted** view and read it — so a supervisor can find the vendor and tell you it's there, but can't restore it.
- **Why the Deleted view is separate rather than mixed in:** same reason as the POs — a deleted vendor is a record, a live one is a supplier you can put on an order, and a merged list is one misread row away from ordering material from a company you no longer buy from. Deleted rows carry no **Edit** button either.
- **Check "Deleted By" before you restore**, for the same reason as on the PO side. Somebody deleted this supplier on purpose; a two-second question beats putting them back in front of the buyers.
- **Never work around a deleted vendor by creating a duplicate under the same code.** The app refuses it — a deleted vendor still owns its code — and it's telling you to restore, not to re-key.

### Run MRP to find shortages

MRP (material requirements planning) compares what you need to build against what's on hand and flags shortages.

1. Open **MRP** (the **Material Requirements Planning** screen).
2. In the **Run MRP** panel, click **Run MRP**.
3. **What you'll see:** a **Material Shortages** summary with totals (including how many need expediting), recommended actions, and a list of recent runs.
4. Review the recommended actions and click **Process** on the ones you want to act on — this is how shortages turn into suggested purchase orders.

![MRP screen showing the Run MRP panel, shortages summary, and recommended actions](images/mrp.png)
*Run MRP to catch shortages early and generate the POs that cover them.*

### Upload a PO or quote PDF

If a customer or vendor sends a PDF, use **Upload PO** (in the menu) to upload it — you can add one document or several at once (PDF or Word, up to 10MB each). The system reads each document, then walks you through them one at a time: review the extracted fields, match parts and vendors, and create a purchase order from each document. **Skip Document** moves past one without creating a PO. A document that fails to process doesn't block the others — the closing summary shows its error with a **Retry** button, alongside the list of POs that were created and anything that was skipped.

On the review screen, unmatched lines offer a **Search parts** typeahead: start typing a part number or a name (for example "raw material") and similar existing parts appear as you type. Clicking into the extracted **Part Number** or **Description** searches from that text too. Pick a match, or **Create as new part**.

On the review screen, each extracted line has a **Remove** (trash) button for lines you don't want on the PO — a purchase order needs at least one line, so the last remaining line can't be removed. If several lines share the same part number and you mark one of them **create as new part**, the others show a "same part — created once" note and are covered by it: the part is created once and every matching line uses it.

---

## Quoting & customers (overview)

Quoting is how new work gets priced before it becomes a job. There are two paths, plus customer records.

- **AI RFQ Quote** (**New RFQ Package**) — the AI-assisted path. Pick or create a customer, set the RFQ reference, target margin, and how many days the quote is valid, then upload the drawings (PDF, DXF, or STEP). The system reads the drawings, identifies the parts, and estimates cost and lead time with a confidence level and the assumptions it made. You review the line items and confirm to create the quote.

  ![AI RFQ quoting screen uploading drawings and reviewing estimated line items](images/rfq-quoting.png)
  *Upload the customer's drawings and the AI drafts the estimate for you to review.*

- **Quote Calculator** — the manual path for CNC or sheet-metal quotes. Enter the inputs (you can upload a DXF for geometry analysis), and it uses your materials and finishes defaults to price the job. You can create a quote from the result.

- **Quotes** — the list of quotes. Create a quote, send it to the customer, and when it's approved, **convert** it into a work order.

- **Customers** — create and update customer records and review their stats and associated activity.

---

## Quality oversight

Quality records are correctness requirements here, not paperwork. Everything is tracked and time-stamped.

1. **Quality** (the **Quality Management** screen) has four tabs:
   - **NCR** (Non-Conformance Reports) — raised when a part or material doesn't meet the requirement. Click **New NCR** to open one.
   - **CAR** (Corrective Action Requests) — opened to fix the root cause of a recurring or serious problem. Click **New CAR**.
   - **FAI** (First Article Inspections) — a full documented inspection of the first piece off a new or changed job. Click **New FAI**.
   - **Scrap Codes** — your company's scrap-reason vocabulary (for example "OT — Out of tolerance"). These codes are what operators pick from when they record scrap at the kiosk or on the desktop, and they're what the scrap Pareto in Analytics counts by. Click **New Scrap Code** to add one (code, name, category, description, and display order), **Edit** to change one, and **Deactivate** to retire one. Retired codes stay in the list marked inactive and can be **Reactivate**d — codes are never deleted, because historical scrap records point at them. Adding and editing codes takes an admin, manager, or quality role; if your company has no active codes, scrap entry falls back to a built-in reason list.
   - Summary cards across the top show open NCRs, open CARs, and pending FAIs.

   ![Quality Management screen on the NCR tab with summary cards](images/quality-ncr.png)
   *Track NCRs, CARs, and FAIs from one screen — open counts are right at the top.*

   <!-- TODO(screenshot): quality-ncr.png predates the Scrap Codes tab (its tab strip shows only NCR/CAR/FAI). Recapture it, and ideally add a Scrap Codes tab shot (images/quality-scrap-codes.png). -->

2. **Calibration** — register measuring equipment, track due dates and status, and record calibration events.
3. **Traceability** — search by lot or serial number and trace a lot's genealogy and where-used history.
4. **Customer Complaints** — log and manage complaints from customers.
5. **QMS Standards** — your quality-management standards reference.

---

## Analytics & reports

When you want the numbers behind the floor:

1. **Analytics** opens to the **Analytics Dashboard** with real-time KPI cards — OEE, on-time delivery, first-pass yield, scrap rate, open NCRs, quote win rate, backlog hours, and inventory turnover — plus production trends. Use the period selector (**Today**, **7 Days**, **30 Days**, **90 Days**, **Year to Date**) to change the window.
   - Two shipping-based delivery cards sit alongside the completion-based on-time delivery: **OTD (shipped)** — of the jobs that finished shipping in the period, the share whose full quantity shipped on or before the promise date — and **OTIF** ("on time, in full") — of the jobs promised in the period, the share delivered in full by the promise, so a job still open past its promise counts against it. The **promise date** is the work order's must-ship-by date, or its due date if no ship-by is set. Click either card to jump to the **Ship OTD** report (below).
2. Tabs across the top switch to focused views for **Production**, **Quality**, **Inventory**, **Forecasting** (capacity outlook and inventory risk), and **Costs**, plus **Flow** and **Custom Reports**.
   - **Custom Reports** (admins and managers only) builds your own report: pick a data source (work orders, parts, inventory, NCRs, purchase orders, or quotes), choose columns and totals, add filters, group and sort, then **Run**. A grouped report also draws a chart. Save it as a template to run again later, share it with the other admins and managers, or export it as CSV (up to 10,000 rows; add a filter if it's bigger). Only a template's author or an admin can edit or delete it.

   ![Analytics dashboard with KPI cards and production trend charts](images/analytics.png)
   *The Analytics dashboard is the shop's scoreboard — switch tabs for the detail behind each number.*

   <!-- TODO(screenshot): analytics.png predates the tab strip and the OTD (shipped)/OTIF cards. Recapture the Analytics Dashboard from a current build. -->

3. The **Flow** tab is the lean view — how work moves through the shop, not just how much came out. (Admins, managers, and supervisors see everything; quality roles see its yield and scrap sections. Other roles don't get the tab.) It shows:
   - a KPI strip — average and median **lead time** (release to completion), **Little's Law** (the days a job should take at today's WIP and throughput), **Avg PCE** (the share of lead time that was value-add work), **Avg Queue** hours, and **Avg WIP**;
   - **WIP Aging** — open work orders, oldest first, so long-stuck jobs surface;
   - **Queue Time by Work Center** — hours jobs sit waiting before an operation starts;
   - **First Pass Yield by Part** and **FPY by Work Center**, with the period's overall FPY and RTY;
   - **Scrap Pareto** — scrap share by reason code with a cumulative % line, counted by the codes you manage in **Quality → Scrap Codes** (see Quality oversight above);
   - **Adoption** — digital completion, clock-in coverage, and backfill rate with a weekly trend, plus hidden-factory measures: rework hours, the planned-vs-reactive maintenance mix, and per-work-center **MTBF/MTTR** (mean time between failures / mean time to repair).

   <!-- TODO(screenshot): add images/analytics-flow.png — the Analytics Flow tab (KPI strip, WIP Aging, Scrap Pareto) captured from a seeded app. -->

4. **Reports** holds the standard report set across four tabs: **Dashboard** (daily output, work-center utilization, vendor performance, and the quality and inventory summaries), **Ship OTD**, **Work Order Costing**, and **Employee Time**.
   - The **Ship OTD** tab is the delivery detail behind the OTD (shipped) and OTIF cards: summary stats up top (including **WOs Measured**, **Fully Shipped**, and **Missing Promise**), an **OTD by Customer** table, a per-work-order table of promise vs. ship dates, and a **Promise Hygiene** panel listing shipped or open jobs with **neither** a ship-by nor a due date — those jobs can't be measured at all, so give them real dates. The tab has its own address (`/reports?tab=ship-otd`), so you can bookmark it or share the link; the Analytics delivery cards land here.

   <!-- TODO(screenshot): add images/reports-ship-otd.png — the Reports Ship OTD tab (summary strip, OTD by Customer, Promise Hygiene). -->

5. **Job Costing** breaks down cost by job.

> Tip: The floor sees the headline numbers too — the shop-TV **Wallboard** carries a KPI strip of trailing-30-day **OTD** (ship-based), **FPY**, and **Scrap %**, plus live **Open WOs** and **Avg WIP Age**. If a number on the board looks off, the Flow tab and the Ship OTD report are where you drill in.

---

## Common problems

| Symptom | What to do |
|---|---|
| A work order won't release | Make sure it has operations and that the routing (and BOM, for assemblies) is **released**. A part with no released routing can't release a clean work order. |
| A job won't schedule | Confirm the job's current operation has a **work center** assigned and the work order is active (released or in progress). Unassigned operations can't land on the board. |
| Setting priority fails | Check that you have permission to edit work orders, and that the priority is a number from **1 to 10**. |
| A part won't appear in the New Work Order search | Only manufactured parts and assemblies show there. Check the part type, and make sure the part is active. |
| The readiness panel blocks the work order | It's telling you what's missing (usually a released routing or BOM). Fix the engineering data, or add the operations manually if appropriate. |
| A machine shows red on the capacity heatmap | It's booked past capacity for that day. Drag a job off it, shift dates, or move work to another work center to rebalance. |
| Receiving inspection won't complete | Confirm the accepted and rejected quantities are valid and that any required reject notes are filled in (see the Warehouse guide). |
| The Flow tab doesn't show on Analytics | It's role-gated. Admins, managers, and supervisors get the full view; quality roles get its yield and scrap sections; other roles don't see the tab. |
| The Custom Reports tab doesn't show on Analytics | It's for admins and managers only. Ask one of them to run or export the report you need. |
| OTD (shipped) or OTIF shows n/a | Nothing was measurable in the period — usually jobs with no promise date. Open **Reports → Ship OTD** and clear the **Promise Hygiene** list by giving those jobs a due date. |

## Where to get help

Ask your supervisor first. For account, permission, or setup issues, contact your administrator or IT. For plain-language definitions of terms like **BOM**, **routing**, **MRP**, **NCR**, **CAR**, **FAI**, and **OEE**, see the **[Glossary](./glossary.md)**.

---

## Try it (end-to-end)

Run a full job through the system so you've touched every step at least once. Use a test customer and part so you don't disturb live work.

1. **Customer** — in **Customers**, create a test customer (for example "Training Co").
2. **Part** — in **Parts**, create a manufactured test part.
3. **BOM** — in **BOM**, build a simple BOM for it (if it's an assembly) and **Release** it.
4. **Routing** — in **Routing**, add a couple of operations with work centers and times, then **Release** it.
5. **Work order** — open **Work Orders**, click **New Work Order**, pick your part, set a quantity, a due date, and your test customer, confirm the operations auto-filled, and click **Create Work Order**. Then **Release** it on the detail page.
6. **Schedule** — in **Scheduling**, find the job in the **Dispatch Queue** and click **Earliest** to slot it in.
7. **Priority with a reason** — raise its priority (for example to **2 - Urgent**) and type a short **Priority reason**.
8. **Run it** — have it started and completed on the **Shop Floor** kiosk, recording quantity produced and any scrap (see the Operator guide).
9. **Ship it** — in the **Warehouse** screen's **Shipping** tab, create the shipment, mark it shipped, and print the packing slip (see the Warehouse guide).
10. **Verify** — open the **Audit Log** and confirm you can see the entries for the work order release, the priority change (with your reason), the completion, and the shipment.

You've now followed a job from a blank customer record all the way to a shipped order — and confirmed the system recorded every step.
