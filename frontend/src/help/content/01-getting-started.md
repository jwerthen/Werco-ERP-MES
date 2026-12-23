# Getting Started with Werco ERP-MES

**Who this is for:** Everyone at Werco who uses the system — operators, supervisors, quality, shipping, purchasing, office staff, and managers. This is the first guide you should read. Later guides cover your specific job.

**What you'll be able to do:** Sign in (at your desk or at a shop-floor station), find your way around the screen, read your home Dashboard, search for anything in seconds, use a few handy keyboard shortcuts, and understand when and why the system signs you out.

---

## Signing in

Your account is created for you by your administrator. You don't sign yourself up. When you start, your administrator or IT will give you your sign-in details and tell you which way to sign in.

![Werco ERP-MES sign-in screen with Employee ID and Password options](images/login.png)
*The sign-in screen. Pick how you want to sign in at the top, then enter your details.*

There are two ways to sign in. At the top of the sign-in box you'll see two buttons: **Employee ID** and **Password**. Click the one that matches how you sign in.

### Sign in with the Password tab

Use this if you work at a desk or you've been given a password. The **Password** tab accepts your work email **or** your Employee ID.

1. Click the **Password** button at the top of the sign-in box.
2. Type your work **Email** address or your **Employee ID**.
3. Type your **Password**. (Click the eye icon on the right of the password box if you want to see what you typed.)
4. Click **Sign In**.

> Tip: Forgot your password? Ask your administrator to reset it for you — that's the way to get a new password today.

### Sign in with your Employee ID at a shop-floor station

Shop-floor stations (kiosks) let you sign in fast with just your Employee ID — no password needed. This is the usual way for operators. Shop-floor sign-in is Employee ID only.

1. Click the **Employee ID** button at the top of the sign-in box.
2. In the **Employee ID** box, type your Employee ID (for example `0339` or `EMP-1001`).
3. Click **Sign In**. If your company requires a floor PIN, enter it when asked.

> Tip: A short numeric Employee ID works even if you type it short or long. Typing `339`, `0339`, or your full Employee ID will all sign you in to the same account.

> Heads up: Shop-floor stations are shared. When you're done, sign yourself out so the next person doesn't run work under your name. At a station you sign out by entering your Employee ID again — the system asks for it to confirm it's really you.

---

## If you get locked out or forget your password

For security, the system locks an account after **5 wrong password tries** on the **Password** tab. The account stays locked for **30 minutes**.

- This lockout is for the **Password** tab (email or employee ID plus password). The passwordless **Employee ID** tab and the kiosk Employee ID screen cannot *cause* a lockout — but a lockout does *block* them, so someone locked out at a desk also can't sign in with Employee ID until it clears.
- If you're locked out, you can wait 30 minutes and try again — or, faster, **ask your administrator to unlock you**. An Administrator can clear the lock immediately from the **Users** screen with the **Unlock** action on the locked row.
- If you forgot your password, **ask your administrator to reset it** for you. That's the only way to get a new password today.

> Heads up: Don't keep guessing your password once you've gotten it wrong a few times — you'll lock yourself out. Slow down and check your details, or ask for help.

---

## Your home screen: the Dashboard

After you sign in, most people land on the **Dashboard** — your live picture of the shop. Operators are taken straight to their shop-floor station. Quality lands on Quality, and Shipping lands on Shipping. Managers and admins land on Floor Exceptions. If your administrator gave you a temporary password, you must choose a new one before any other screen. The Dashboard refreshes itself automatically, so what you see is current.

On that home screen, Operator, Manager, Admin, Quality, and Shipping also see a **Your First Day** or **Your First Shift** card. Each line is a short task with a link to the screen where you do it. Tick the box when you have done it; the ticks stay with your account if you sign in somewhere else. Dismiss the card when you are finished.

<!-- TODO(screenshot): images/dashboard.png shows the old customizable dashboard; recapture it from the fixed dashboard (2026-12-16). -->
![Dashboard showing exception tiles, health tiles, late jobs, machine status and machine load](images/dashboard.png)
*The Dashboard is the first thing most people see after signing in.*

It is the same for everyone. Here's what's on it, top to bottom:

- **Exceptions** — four tiles for what needs action: **Overdue work orders**, **Blocked / on hold**, **Machines down**, and **Open NCRs** (quality issues). Each turns red or amber when its count is above zero and green when it's clear.
- **Shop health** — **On-time delivery** over the last 30 days, work **Due in the next 7 days**, **Active work orders**, and **Operations done today**.
- **Late and at-risk jobs** — the work orders past or close to missing their promise date, oldest first, with what each one is waiting on. Beside it, **Machine status** shows every machine as running, down, blocked, or idle, and what a running machine is working on.
- **Today's output** — operations, pieces and work orders finished today, who's on the clock, hours logged, receipts and scrap. Beside it, **Machine load** is a colored grid of how full each machine is over the next 7 days (amber is 90% or more, red is over 100%).

Click any tile, row, or panel heading to jump to the screen where you deal with it. If your role can't open that screen, it shows as plain text instead of a link, and a section you can't see says "Not available for your role."

---

## Finding your way around

Everything is reached from the menu on the left side of the screen — the sidebar. It's split into labeled sections by area of work, so related screens sit together. Each section header is just a label; the screens themselves sit under it.

![Sidebar navigation menu with grouped sections](images/sidebar-nav.png)
*The sidebar splits every screen into labeled sections by the kind of work it's for.*

The sections are:

- **Overview** — Dashboard and Floor Exceptions: your home view and your standup items. Admins, managers, and supervisors land on Floor Exceptions right after signing in (it leads with the "Top 3 today" — the items most worth your attention); operators go straight to the station screen; Quality lands on Quality; Shipping lands on Shipping.
- **Production** — Shop Floor (Time Clock, Operations, and Downtime), Planning (Scheduling, Flow Cockpit, Due Dates, Dispatch Board), Work Orders, Maintenance, Tool Management, and OEE.
- **Engineering** — Parts, Bill of Materials, Routing, and Engineering Changes.
- **Inventory & Purchasing** — Warehouse (Inventory, Materials & Supplies, Receiving, and Shipping, all in one place) and Purchasing (Purchase Orders, Upload PO, and MRP).
- **Sales & Quoting** — AI RFQ Quote, Quote Calculator, Quotes, and Customers.
- **Quality** — NCR / CAR / FAI, SPC, Calibration, Traceability, Customer Complaints, and QMS Standards.
- **Insights** — Documents, Job Costing, Analytics, and Reports.
- **Admin** — setup, users, work centers, certifications, audit log, and settings.

> Heads up: You'll only see the parts of the menu your role is allowed to use. If a screen a coworker mentions isn't in your sidebar, your role probably doesn't include it — that's normal, not a bug.

To open a screen: click it in the sidebar. Some entries (like Shop Floor or Engineering) group several screens — click the entry to expand it, then click the screen you want. On a phone or tablet, tap the menu button (the three lines) at the top to open the sidebar.

---

## Shop Floor on your phone

Open **Operations** to see **My work**, with your current job, completed quantity, and large action buttons. If you are checked into several jobs, use **Switch active job**. **Ready here** and **All operations** show a compact queue in dispatch order; choose a work center or search by work order or part.

- **Report quantity** opens batch entry and count correction. **+1 piece** counts one finished part and records it after a short undo window. **Check Out** ends your clock-in; it does not complete the operation.
- **Drawing**, **Nest PDF** (when available), and **Instructions** open the selected job's documents and guidance.
- **Scan** reads a traveler QR code with your phone camera. Manual entry is available if camera access is unavailable.
- **Hold** offers reason buttons and an optional note for the supervisor.

Wait for **Saved** before treating a quantity as recorded. If the connection drops, **Not confirmed** keeps the original entry in this browser tab. Reconnect and choose **Check original report**; it checks the same report without adding it twice. An uncertain over-count removal requires a supervisor to review the operation history before continuing, because resending a removal could subtract twice. Your report drafts belong to your account and company; return using the same account and browser tab to recover them.

---

## Search anything fast

You don't have to hunt through menus. There's a search box that finds work orders, parts, customers, and more across the whole system.

![Global search box open over the application](images/global-search.png)
*Search finds work orders, parts, customers, and more — from anywhere in the app.*

To search:

1. Press **Ctrl + K** (or just the **/** key), or click the **search** (magnifying-glass) button near the top-right of the screen.
2. Start typing what you're looking for — a work order number, a part number, a customer name.
3. Click a result to go straight to it.

> Tip: This is usually the fastest way to get anywhere. When in doubt, search.

---

## Keyboard shortcuts

A few keyboard shortcuts save time once you know them. To see the full list at any time, press **Ctrl + /** — a window titled **Keyboard Shortcuts** opens.

![Keyboard Shortcuts window listing available shortcuts](images/keyboard-shortcuts.png)
*Press Ctrl + / anytime to see this list of shortcuts.*

The handy ones:

| Shortcut | What it does |
| --- | --- |
| **Ctrl + K** | Open search |
| **Ctrl + .** | Open or close the Werco Copilot assistant (ask questions about your jobs, schedules, and inventory) |
| **Ctrl + N** | Create a new item (on screens that support it) |
| **Ctrl + S** | Save your changes |
| **Ctrl + Shift + R** | Refresh the data on screen |
| **Esc** | Close a window or cancel |

> Tip: You don't need to memorize these. Search (Ctrl + K) and Esc are the two most worth learning first.

---

## Guided tours & in-app help

You're not on your own. The system has built-in help:

- The **Getting Started tour starts automatically the first time you sign in** — a short, role-aware walk-through of the navigation, Dashboard, and search. You can skip it at any point; once skipped or finished it won't pop up again on its own. It stays off on shop-floor kiosk screens.
- Operators also get a **First Shift** tour the first time they open **Shop Floor Operations**, including kiosk tablets. It walks through picking a station, counting parts with **+1 piece**, recording process steps, and putting a job on hold. Finishing it is saved to your account, so a shared tablet does not offer it again.
- **Guided tours** walk you through a screen step by step, pointing out the important buttons. The tours adjust to your role, so you only see what's relevant to your job.
- A **Help** button near the top-right of the screen opens the **Help Center** drawer: the role guides, the glossary, and the kiosk refusal poster. The same Help button stays visible on shop-floor tablets and kiosk screens.
- A **Help & Tours menu** next to Help lets you re-start a tour, open the Help Center, or find keyboard shortcuts whenever you want.

> Tip: If you skipped the first-time tour or a screen looks unfamiliar, tap **Help** and open the guide for your job, or start the tour for that page from Help & Tours.

---

## Staying signed in (and getting signed out)

The system keeps you signed in while you're working and refreshes your session quietly in the background — you won't normally notice. You don't need to keep signing in throughout your shift.

For security, though, your session won't last forever:

- If you leave the app sitting untouched for about **15 minutes**, the system signs you out automatically and asks you to sign in again. On the phone-size Shop Floor screen, you can explicitly choose **This is my personal phone** to allow **30 minutes** between touches. Keep that option off on shared devices; dedicated kiosk stations retain their shorter timeout.
- If you don't use the app at all for **7 days**, your sign-in goes stale and you'll have to sign in fresh next time.
- As long as you keep using the app, it keeps your session going for you — there is no fixed daily re-login.
- A warning appears during the last minute. Tap or press a key to continue. Signing out does not check you out of your job. After you sign in with the same account in the same browser tab, Shop Floor restores your last active job if it is still checked in.

> Heads up: Never share your account or let someone else work under your sign-in. The system records who did what for audit and traceability — work done under your account is recorded as done by you. At a shared station, always sign out when you step away.

---

## Common problems

| Symptom | What to do |
| --- | --- |
| "Login failed" message | Double-check your email/Employee ID and password. On a station, make sure **Employee ID** is selected; at a desk, make sure **Password** is selected. |
| Account locked after several tries | You hit the 5-try limit on the **Password** tab. Wait 30 minutes, or ask your administrator to **Unlock** you now from the Users screen. (Employee ID / kiosk Employee ID sign-in cannot cause a lockout, but a lockout still blocks Employee ID sign-in until it clears.) |
| Forgot your password | Ask your administrator to reset it for you — that's the only way to get a new password today. |
| Don't have an account yet | Your administrator creates accounts. Ask your supervisor or administrator to set you up. |
| A screen you expected isn't in the menu | Your role may not include it. Check with your supervisor — this is usually normal. |
| Suddenly asked to sign in again | Your session timed out after inactivity: normally 15 minutes, or 30 minutes with the personal-phone option on Shop Floor. Sign in with your own Employee ID or account to return to your work. |
| Dashboard numbers look stale | Click the refresh button at the top of the Dashboard, or press **Ctrl + Shift + R**. |
| Someone else's name is on your work | The previous person didn't sign out of the shared station. Sign them out (or sign in fresh) and tell your supervisor. |

---

## Where to get help

Ask your **supervisor** first for day-to-day questions. For account problems — getting unlocked, password resets, or a new account — **contact your administrator or IT**. New to a term you see on screen? Check the **[Glossary](./glossary.md)**.

---

## Try it

A two-minute warm-up the first time you sign in:

1. Sign in the way your administrator told you (**Password** at a desk, or **Employee ID** at a station).
2. On the **Dashboard**, read the alert bars and KPI cards at the top. Click one card to see the detail behind it, then come back.
3. Press **Ctrl + K** (or **/**) to open **search**, type a work order or part you know, and open a result.
4. Press **Ctrl + /** to open the **Keyboard Shortcuts** window and skim the list. Press **Esc** to close it.
5. If you're at a shared station, **sign out** when you're done so the next person doesn't run work under your name.
