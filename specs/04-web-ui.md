# System 4: Web UI

## Overview

A visually polished, browser-based single-page application. In production, everything (API + UI) is served from `localhost:8080` by FastAPI. In development, the Svelte dev server runs at `localhost:3000` and proxies API requests to `:8080`. Built with Svelte + Vite on the frontend and FastAPI on the backend. The UI provides an intuitive way to browse, search, and manage meetings without touching the CLI.

---

## 1. Design Principles

### 1.1 Visual Identity

- **Quiet, dense and fast**, in the spirit of Linear: near-black by default, one lavender accent, one line per meeting, and single keys for what you do most.
- **Generous whitespace** — content breathes. No cramped tables or walls of text.
- **Soft color palette** — muted backgrounds, accent colors for interactive elements, never garish.
- **Typography-first** — Geist, served by the app itself (`web/src/lib/fonts`): 14px for the interface, 15px for text to read (`text-read` and `.markdown-content`), never smaller than 12px. The name of a meeting, person or series is `text-title` (27px, semibold). Geist Mono for times, keys and IDs.
- **Rows, not boxes** — lists are rows with a thin line between them, and groups have a band (`bg-raised`) with their name. A card with a border means that something waits for you, such as actions to review, or groups a form or a chart.
- **Headings in sentence case**, 14px semibold. No capitals.
- **Subtle motion** — transitions on route changes (150-200ms fade), hover states, skeleton loaders instead of spinners.

### 1.2 Color System

| Token | Light Mode | Dark Mode | Usage |
|-------|-----------|-----------|-------|
| `bg-app` | `#F3F4F6` | `#08090B` | Around the page: the sidebar |
| `bg-primary` | `#FFFFFF` | `#101114` | The page panel and lists |
| `bg-surface` | `#FFFFFF` | `#17191D` | Fields, menus, modals |
| `bg-raised` | `#F6F7F9` | `#17191D` | Bands with the name of a group, the review card |
| `bg-surface-hover` | `#ECEEF2` | `#1E2025` | Hover, and the selected row or menu item |
| `border-subtle` | `#CDD1D9` | `#383B44` | Borders of cards and controls |
| `border-soft` | `#E4E6EB` | `#24262C` | Lines between rows and panels |
| `text-primary` | `#15171C` | `#F3F4F6` | Headings, body text |
| `text-secondary` | `#424855` | `#C2C7D0` | Longer text, metadata |
| `text-muted` | `#5F6674` | `#9097A3` | Hints, dates and times in lists, placeholders |
| `accent` | `#4450B5` | `#A3ACFF` | Links, counts such as "2 to review" |
| `accent-hover` | `#343E99` | `#BFC5FF` | Hover on accent elements |
| `accent-tint` | `#E6E8F8` | `#262A48` | Behind accent text |
| `on-accent` | `#FFFFFF` | `#14162E` | Text and icons on an accent background |
| `ring` | `#5E6AD2` | `#6E7AE6` | Around the selected row; the focus |
| `fill` | `#4C58C0` | `#5E6AD2` | The main action of a view |
| `fill-hover` | `#3F4AA8` | `#525DC2` | Hover on the main action |
| `on-fill` | `#FFFFFF` | `#FFFFFF` | Text on the main action |
| `success` | `#22C55E` | `#4ADE80` | Completed actions, positive indicators |
| `warning` | `#F59E0B` | `#FBBF24` | Alerts |
| `danger` | `#EF4444` | `#F87171` | Destructive actions, errors |
| `success-text` | `#166534` | `#58C08A` | Text: completed, OK |
| `warning-text` | `#964708` | `#F0A35E` | Text: overdue, warnings |
| `danger-text` | `#A61B1B` | `#F87171` | Text: errors, delete |
| `info-text` | `#1D4ED8` | `#7FB0FF` | Text: neutral status |

Text needs a contrast of at least 4.5:1 on every background it is used on, including the hover and selected ones. `success`, `warning` and `danger` are for fills and borders: as text they are too light in light mode. White text goes on `green-700`, `red-600` or darker. Text on `fill` uses `text-on-fill` and text on `accent` uses `text-on-accent`, because both are light in dark mode.

A view has one main action, such as Accept or Save. It has the `fill` color. `accent` is for links, counts and progress, not for buttons. The selected row and the focus have a `ring` around them.

The sidebar lies on `bg-app`. The page beside it is a panel in `bg-primary` with rounded corners and a `border-soft` line.

Corners are 7px on controls and 10px on cards and dialogs. Avatars are round, with initials on a neutral color, so that color keeps its meaning.

People avatars are the same neutral color for everyone; the meeting types have the only colored marks: small squares.

Dates are written with the day first, as in "18 Dec 2026" (`DATE_LOCALE` in `web/src/lib/format.js`).

For a tint of `accent`, `danger` or `text-muted`, use the Tailwind color (`bg-accent/10`). `bg-[var(--accent)]/10` has no effect.

### 1.3 Dark Mode

- Dark until you choose **Light theme** at the bottom of the sidebar (or Settings → Appearance)
- Preference persisted in `localStorage`
- All color tokens swap via CSS custom properties on `<html data-theme="dark">`

### 1.4 Responsive Layout

| Breakpoint | Name | Layout |
|------------|------|--------|
| < 640px | Mobile | Single column, collapsible sidebar, bottom nav |
| 640-1024px | Tablet | Sidebar collapsed by default, two-column content |
| > 1024px | Desktop | Persistent sidebar, three-column where applicable |

---

## 2. Layout & Navigation

### 2.1 Shell Layout

```
┌──────────────────────┬───────────────────────────────────────────┐
│ ▤ Meeting Minutes  ▯ │╭─────────────────────────────────────────╮│
│ [ Search        ⌘K ] ││                                         ││
│                      ││                                         ││
│  Meetings            ││                                         ││
│  Action items      3 ││           Page (framed panel)           ││
│  Decisions           ││                                         ││
│  Brief               ││                                         ││
│  Chat                ││                                         ││
│  People              ││                                         ││
│  Series              ││                                         ││
│  Stats               ││                                         ││
│                      ││                                         ││
│  Templates           ││                                         ││
│  Settings            ││                                         ││
│  Light theme         ││                                         ││
│ [● Record   ⌥⇧R | ≡] │╰─────────────────────────────────────────╯│
└──────────────────────┴───────────────────────────────────────────┘
```

There is no top bar. A page has its own bar at the top, 48px high, with its name and its filters or buttons (`PageHeader.svelte`). It stays in view while the page scrolls.

### 2.2 Sidebar

212px wide, always visible on desktop. The button beside the name hides it; then a bar at the top of the page has a button to show it again, the search and Record. In windows up to 1024px wide it is hidden at first and opens over the page.

- **Search** is the only search box for meetings (3.1.2)
- **Record** at the bottom starts at once (`⌥⇧R`). The part on the right opens the Record page without starting, to choose the device and language. While recording, it shows the time and opens the Record page, and a bar above every page shows time, sound level and Stop

| Place | Pages |
|-------|-------|
| List | Meetings `/`, Action items `/actions`, Decisions `/decisions`, Brief `/brief`, Chat `/chat`, People `/people`, Series `/series`, Stats `/stats` |
| Bottom | Templates `/templates`, Settings `/settings`, and the theme |

The number beside **Action items** is how many proposed actions wait for review in all meetings (`web/src/lib/stores/review.js`). The open page has a tinted background and `aria-current`.

### 2.3 Keys

Single keys work when no field has the focus and no dialog is open (`isShortcut` in `web/src/lib/keys.js`). The pages show them in a line at the bottom.

| Key | Where | Does |
|-----|-------|------|
| `⌘K` / `Ctrl+K` | everywhere | Search |
| `⌥⇧R` / `Alt+Shift+R` | everywhere | Start or stop recording |
| `J` / `K` | Meetings, Action items | Next and previous row |
| `Enter` | Meetings, Action items | Open the meeting |
| `1`–`6` | a meeting | Open a tab |
| `A` / `E` / `X` | where actions wait for review | Accept, edit or reject the selected proposal |
| `Space` / `E` | Action items, on a row | Check it off, edit it |

Accepting or rejecting with a key shows a message with the action, so a key pressed by accident is noticed. A rejected action can be restored on the meeting's Actions tab.

---

## 3. Pages & Views

### 3.1 Meetings Page (`/`)

The default landing page. Shows all meetings with powerful filtering.

#### 3.1.1 Layout

A list on the left, the selected meeting (3.2) on the right. In windows narrower than 1024px only one of them is shown.

```
┌───────────────────────────────┬─────────────────────────────┐
│ Meetings                 ▦  + │  Roadmap Q1 planning        │
│ Friday 18 December            │  …                          │
│ ■ 1-on-1 Alex  1 to review 13:00                            │
│ ■ Roadmap Q1 planning Planning 11:30                        │
│ Thursday 17 December          │                             │
│ ■ Northwind call  Customer 10:00                            │
│ J K Move  ↵ Open  1–6 Tabs    │                             │
└───────────────────────────────┴─────────────────────────────┘
```

**List** (default): all meetings, newest first, under the day they were on: Today, Yesterday, "Friday 18 December" (`groupByDay` in `web/src/lib/meetings.js`). A row is one line, so that about twenty fit on a screen: a square in the color of the type, the title, then `N to review` when there are proposed actions (`MeetingListItem.proposed_action_count`) or else the short name of the type (`short` in `web/src/lib/meetingTypes.js`), and the time. The day is a band above its meetings. The tooltip has the type, the people and the summary. Delete appears on hover.

The calendar button and **+** (upload a transcript) are in the bar at the top of the list.

**Calendar**: a month with dots in the color of the meeting type's group. A day shows its meetings below the calendar. The view is remembered in the browser.

#### 3.1.2 Address and Search

The address is what the page shows, so refresh, Back, Forward and bookmarks work:

| Parameter | Meaning | Adds a step for Back |
|-----------|---------|----------------------|
| `meeting` | The open meeting. Without it, the latest one is shown, or the first of the day | yes |
| `tab` | The open tab, also on `/meeting/:id`. Left out for Minutes | no |
| `day` | The day in the calendar (`YYYY-MM-DD`); opens the calendar | yes |
| `q` | The search | no |

**Search** is the box in the sidebar, the only one. It searches while typing (300ms) and shows the results with the matching text in place of the list. What is open on the right stays open.

The browser tab shows the title of the open meeting, person or series, or else the name of the page (`web/src/lib/stores/title.js`).

#### 3.1.3 Empty States

When no meetings exist yet:

```
┌─────────────────────────────────────────────────┐
│                                                 │
│            📋                                   │
│     No meetings yet                            │
│                                                 │
│  Record your first meeting to get started.     │
│                                                 │
│        [ Start Recording ]                     │
│                                                 │
└─────────────────────────────────────────────────┘
```

---

### 3.2 Meeting Detail Page (`/meeting/:id`)

The richest page. Shows everything about a single meeting.

#### 3.2.1 Layout

```
┌────────────────────────────────────────────────┬──────────────────┐
│ Roadmap planning › Friday 18 December, 11:30   │ Details          │
│                                [Edit] [Export] ├──────────────────┤
│ Q1 roadmap planning                            │ Type    ■ Planning│
│ [Minutes] Transcript  Actions 4  Decisions 3 … │ Length  52 min   │
│ ┌ To review 2 ──────────────────────────────┐  │ Series  Roadmap… │
│ │ Tell Northwind …   [Accept A][Edit E][X]  │  │ Tags    roadmap  │
│ │ Test the migration …                      │  ├──────────────────┤
│ └───────────────────────────────────────────┘  │ People 4         │
│ Summary                                        │ (JW) Jonas Weber │
│ Search quality comes first in Q1, …            │ …                │
│ Decisions 3                                    ├──────────────────┤
│ ⌑ Ship search relevance first           (PN)   │ Risks 2          │
│ Agreed actions 2                               │ ⚠ The migration… │
│ ☐ Ask finance to approve …   Mon 21 Dec (SM)   │                  │
│ Discussion 4                       Expand all  │                  │
│ › Search quality                     (PN)(TO)  │                  │
│ [Regenerate]                          [Delete] │                  │
└────────────────────────────────────────────────┴──────────────────┘
```

The bar at the top and the tabs stay in view while the page scrolls. The **Details** panel stays in view beside the meeting. When the pane is narrower than 46rem it comes below the meeting, and the names are under the title instead.

#### 3.2.2 Tabs

| Tab | Content |
|-----|---------|
| **Minutes** (default) | Rendered markdown of the generated minutes. Clean typography. |
| **Transcript** | Full transcript with speaker labels and timestamps. Optionally with audio player synced to timestamps. |
| **Actions** | Action items extracted from this meeting. Newly-generated items render as **proposals** with Accept / Edit / Reject controls (see § 3.2.7). Confirmed items render with a status checkbox. The tab shows the number of confirmed items and, when there are proposals, an accent-colored `M to review` label. |
| **Decisions** | Decisions made in this meeting. Each with description and who made it. |
| **Analytics** | Talk time, questions and monologues per speaker. |
| **Add context** | Last, because it is for adding and not for reading. Three collapsible sections: notes from a meeting app, invite and participants, files and links (spec/09). Sections with content are open and marked as added. The tab shows the number of things added, and `failed` when the notes could not be processed. |

Tabs stay on one line and scroll sideways when they don't fit. The open tab is kept in view.

The row with the tabs is sticky: it stays at the top while the page scrolls. Opening another tab after scrolling shows that tab from its start.

#### 3.2.3 Header Section

- **Edit panel**: one **Edit** button opens the title, type and language together. Each has its own button, because the server runs one job per meeting at a time (409 otherwise). **Change type** and **Transcribe again** ask for confirmation and save a changed title first. While minutes are being written, only the title can be changed. `Esc` closes the panel.
- **Title**: Large heading. `Enter` in the edit panel saves. Saving calls `PATCH /api/meetings/:id` with `{title}`; the server rewrites the embedded title in `data/minutes/{id}.md` (`# heading`) and `data/minutes/{id}.json` (`metadata.title`), refreshes the FTS index, mirrors the new title to `data/notes/{id}.json` (so a future regeneration won't overwrite it), and renames the Obsidian export from `{date} {old_safe_title}.md` to `{date} {new_safe_title}.md`. Internal data files under `recordings/`, `transcripts/`, `minutes/`, and `notes/` are keyed by `meeting_id` (UUID) and are not renamed.
- **Bar at the top**: the series, if any, and the day and time, plus the state when it matters: `Regenerating minutes…`, `Regeneration failed` or `Language unsure`. **Edit** and **Export** are on the right. **Export** offers PDF, Word and Markdown
- **Details panel**: type, length, series, language, tone, rating (effectiveness), topics and tags; the people, 8 at first, with their sentiment; the risks
- **Tags**: In the Details panel. Click **Add tag** to add, click `×` on a tag to remove.

#### 3.2.4 Minutes Tab

In this order. Sections without content are left out:

- **To review**: the proposals, 4 at first, with Accept, Edit and Reject and their keys (`ReviewList.svelte`, 3.2.7).
- **Summary**.
- **Decisions**: a line per decision, with the reason under it and the initials of who made it.
- **Agreed actions**: the confirmed ones, with a checkbox, the due date and the owner's initials. Rejected ones are only on the Actions tab.
- **Discussion**: a line per item in `discussion_points`, with the initials of who took part. Click it for the text and the tone. **Expand all / Collapse all** is beside the heading. When `discussion_points` is empty but `sections[]` has content, those are shown the same way, without the ones that have their own place on the page.
- **Detailed notes**: open at first, can be folded.
- **Follow-ups**, with owner and timeframe, and **Parking lot**.
- **Raw markdown**, which shows the minutes as one text.

Risks, topics and tone are in the Details panel.

The data comes from `MinutesResponse`. Fields are populated from `minutes.structured_json` in the DB or fall back to reading the on-disk minutes JSON file.

#### 3.2.5 Transcript Tab

```
┌─────────────────────────────────────────────────────────────┐
│  ▶ 00:00 ─────────●───────────────────── 14:32  🔊         │
├─────────────────────────────────────────────────────────────┤
│                                                             │
│  00:00  Alice                                               │
│  Good morning everyone, let's get started with the standup. │
│                                                             │
│  00:05  Bob                                                 │
│  Hey, so yesterday I finished the CI pipeline fix...        │
│                                                             │
│  00:42  Carol                                               │
│  I've been working on the onboarding flow...                │
│                                                             │
└─────────────────────────────────────────────────────────────┘
```

- **Audio player**: Minimal, at the top. Play/pause, seek bar, current time, volume. Only shown if audio file exists.
- **Speaker legend bar**: above the segments, shows each unique speaker with a color dot (up to 8 cycling colors). Speaker labels (`SPEAKER_00`) are resolved to real names via the `speakers[].name` mapping in the transcript JSON.
- **Transcript segments**: Each segment shows timestamp (clickable — seeks audio), speaker name with a colored dot matching the legend, and text.
- **Search**: a field in the sticky row, under the tabs. It shows only the lines whose text or speaker matches, with the matches marked and a count, and ignores case and accents (`web/src/lib/textSearch.js`). "Show in transcript" clears the search and goes to that line. `Esc` clears it.
- **Active segment highlighting**: The currently playing segment has a tinted background that follows playback.
- **"✎ Name speakers" button** (top-right of legend bar): when any generic `SPEAKER_XX` labels are present, this button opens an inline editor with one text input per unique speaker. Saving calls `PATCH /api/meetings/:id/transcript/speakers` which rewrites segments and the speakers array in the transcript JSON, updates `data/notes/{id}.json` so reprocess/regenerate use the names, and optionally regenerates minutes with the new names. Use "Save only" to update transcript without regenerating.
- **Names from the invite**: when generic labels remain and people from the pasted invite or participant list have no voice yet, a line above the transcript names them and opens the editor. The editor offers them as buttons under one row at a time: the focused one, else the first without a name. Nothing is assigned without a click.
- **Click-to-seek**: Click any timestamp to jump audio to that point.

#### 3.2.7 Actions Tab — Review Workflow

LLM-extracted action items land as **proposals** on this tab and only become tracked actions after the user accepts them. The contract is the same one specified in `specs/02-minutes-generation.md` § 4A.3.3: only `proposal_state == "confirmed"` items reach the global tracker, the rendered markdown, the Obsidian / DOCX exports, the chat embeddings, and the prior-action carryover.

**To review** (`ReviewList.svelte`) is at the top of the tab when there are proposals, with **Accept all** and **Reject all** in its heading:

- **Accept all** → `POST /api/action-items/bulk-review/{meeting_id}` with every proposed id under `confirm`.
- **Reject all** → same endpoint with every proposed id under `reject`.

One proposal is selected: the first, or the one clicked or reached with `J` / `K`. It has **Accept** (`A`), **Edit** (`E`) and **Reject** (`X`). After a decision the next one is selected. **Edit** opens fields for the description, owner and due date; Save keeps it a proposal.

Below it are the confirmed actions and then the rejected ones (`ActionItemRow.svelte`):

| State | Marker | Body | Trailing controls |
|-------|--------|------|------|
| Confirmed, open | checkbox | description, due date (in a warning color when overdue), owner | **Edit**, on hover and focus |
| Confirmed, done | filled checkbox | line-through description | (checkbox toggles back to open) |
| Rejected | none | line-through description, dimmed | **Restore** (flips back to confirmed) |

On the Action items page a row also has the owner's name and the meeting, in columns when the page is at least 50rem wide.

Per-row Accept / Reject calls `PATCH /api/action-items/{id}` with `{proposal_state: "confirmed" | "rejected"}`. **Edit** PATCHes `{description, owner, due_date}`.

After any Accept / Reject / Edit, the parent `MeetingDetail` refetches the meeting via `onActionRowUpdate` so counts, the tab label, the lists on the Minutes tab, and the rendered minutes markdown all stay in sync. The server side already re-rendered the on-disk `## Action Items` section + Obsidian export via `resync_action_items_artifacts`, so an Obsidian user pivots to their vault and sees the curated set immediately.

**Regenerate caveat.** Hitting **Regenerate** on a meeting wipes and re-extracts action items; every fresh item lands back as `proposed` and the user re-reviews. This is intentional and called out in the regenerate confirmation modal.

#### 3.2.8 Action Bar

Bottom of the page. **Export** is in the header (3.2.3).

| Button | Style | Action |
|--------|-------|--------|
| **Regenerate** | Ghost/outlined | Re-run LLM generation with current transcript |
| **Delete** | Ghost/outlined, danger color | Confirmation modal, then delete all data |

---

### 3.3 Action Items Page (`/actions`)

All action items across meetings. Proposals wait in a card at the top; the list below it has only **confirmed** ones, so the tracker stays clean.

#### 3.3.1 Layout

```
┌─────────────────────────────────────────────────────────────┐
│ Action items                       [Owner ▾] [Status ▾]     │
├─────────────────────────────────────────────────────────────┤
│ ┌ To review 9            Accept all from before a date… ──┐ │
│ │ Tell Northwind …            [Accept A] [Edit E] [Rej X]  │ │
│ │ Test the migration …                                     │ │
│ │ Show all 9                                               │ │
│ └──────────────────────────────────────────────────────────┘ │
│ Overdue 1                                                   │
│ ☐ Review API spec       (BO) Bob    Mon 29 Mar  Daily Standup│
│ Next 7 days 1                                               │
│ ☐ Send revised pricing  (DA) Dave   Thu 1 Apr   Q2 Pricing  │
│ Completed 4 ›                                               │
├─────────────────────────────────────────────────────────────┤
│ J K Move  A Accept  E Edit  X Reject  Space Done  ↵ Open    │
└─────────────────────────────────────────────────────────────┘
```

- The card has the proposals from the latest meetings first: 3, or all with **Show all N**. It is left out when nothing waits
- Checkbox or `Space` toggles status between open/done (instant, optimistic update). The next row then has the focus
- Each item links to its source meeting; `Enter` opens it
- The due date of overdue items has a warning color. An item is overdue from the day after its due date
- Grouped by due date, soonest first (`groupByDue` in `web/src/lib/actions.js`): **Overdue**, **Next 7 days** (today up to and including 7 days from now), **Later**, **No date**. Then **Completed** and **Rejected or cancelled**, folded at first. Empty groups are left out. Click a band to fold a group; this is kept in the browser
- A due date can be text, because the minutes may say "next week". It is shown as it is, in **No date**
- Confirmed open items have an **Edit** button on hover and focus, and `E`, for the text, owner and due date
- All items are loaded, in every review state, 200 per request. After a change the list is refreshed in place and keeps its scroll position

#### 3.3.2 Filters

- **Owner**: everyone with an action. Applies to the card too
- **Status**: Open and completed (default), Open, Completed
- **Due date**: no filter; the list is grouped by it

#### 3.3.3 Backlog clear

**Accept all from before a date…** in the heading of the card opens a date field and an **Accept all** button. It calls `POST /api/action-items/confirm-before` with `{before_date}`; the server flips every still-proposed action from meetings on or before that date to `confirmed` and re-renders each affected meeting's markdown + Obsidian export. It is meant for the backlog that the proposal-state migration leaves.

---

### 3.4 Decisions Page (`/decisions`)

Chronological log of all decisions across meetings.

```
┌─────────────────────────────────────────────────────────────┐
│  Decisions                                🔍 Search...      │
│                                                             │
│  27 Mar 2026                                                │
│  ─────────────────────────────────────────────────────────  │
│  Adopt tiered pricing model for Q2                          │
│  Alice · Q2 Pricing Decision                                │
│  ─────────────────────────────────────────────────────────  │
│  Delay EU launch to Q3                                      │
│  Dave · Q2 Pricing Decision                                 │
│                                                             │
│  25 Mar 2026                                                │
│  ─────────────────────────────────────────────────────────  │
│  Use PostgreSQL for the new service                         │
│  Bob · Sprint Planning                                      │
└─────────────────────────────────────────────────────┘   │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  Delay EU launch to Q3                              │   │
│  │  Made by: Dave · Q2 Pricing Decision                │   │
│  └─────────────────────────────────────────────────────┘   │
│                                                             │
│  Mar 25, 2026                                              │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  Use PostgreSQL for the new service                 │   │
│  │  Made by: Bob · Sprint Planning                     │   │
│  └─────────────────────────────────────────────────────┘   │
│                                                             │
└─────────────────────────────────────────────────────────────┘
```

- Grouped by date
- Each decision links to source meeting
- All decisions are loaded, 200 per request. The search looks in the decision, the person and the meeting title

---

### 3.5 People Page (`/people`)

Directory of all people who have appeared in meetings.

```
┌─────────────────────────────────────────────────────────────┐
│  People                                 🔍 Search...       │
│                                                             │
│  ┌────┐  Alice (alice@company.com)                         │
│  │ AW │  12 meetings · 3 open actions · Last: Mar 28      │
│  └────┘                                                    │
│                                                             │
│  ┌────┐  Bob (bob@company.com)                             │
│  │ BJ │  10 meetings · 2 open actions · Last: Mar 28      │
│  └────┘                                                    │
│                                                             │
│  ┌────┐  Carol (carol@company.com)                         │
│  │ CS │  8 meetings · 0 open actions · Last: Mar 28       │
│  └────┘                                                    │
│                                                             │
└─────────────────────────────────────────────────────────────┘
```

- Avatar with initials (colored by hash of name)
- Clicking a person shows their meeting history, action items, and decisions
- Sort by meeting count, name, or last seen

#### Person Detail (`/people/:id`)

- Meeting history (list of meetings this person attended, reverse chronological)
- Open action items assigned to them
- Decisions they made
- Stats: total meetings, avg meeting duration, most common meeting types

**Edit / Delete / Merge actions** (top-right of the header):

- **✎ Edit** — toggles inline inputs for name and email. Save calls `PATCH /api/people/:id`. Renaming automatically propagates the new name to `action_items.owner` and `decisions.made_by` so historical attributions stay consistent. 409 returned if the email is already used by another person (use Merge instead).
- **Merge…** — opens a modal with a dropdown of all other people (sorted by name, showing meeting count). Target is the person to keep. Checkbox (default on) controls whether historical `owner`/`made_by` references to the source name are rewritten to the target's name. Calls `POST /api/people/:id/merge {target_id, rename_actions}`. After merge, user is redirected to the target's detail page. The source person's email is carried over if the target had none.
- **Delete** — shows a ConfirmModal explaining that historical attributions are preserved; on confirm, calls `DELETE /api/people/:id`. Person is removed from `meeting_attendees` rows; historical `owner`/`made_by` strings are left alone (they're strings, not FKs).

---

### 3.6 Stats Page (`/stats`)

Dashboard with meeting analytics. Uses lightweight charting (Chart.js or uPlot).

#### 3.6.1 Summary Cards (top row)

```
┌────────────┐  ┌────────────┐  ┌────────────┐  ┌────────────┐
│   Total    │  │  This Week │  │ Open Actions│  │  Avg Dur.  │
│    47      │  │     5      │  │     8       │  │   28 min   │
│  meetings  │  │  meetings  │  │   items     │  │            │
└────────────┘  └────────────┘  └────────────┘  └────────────┘
```

#### 3.6.2 Charts

| Chart | Type | Data |
|-------|------|------|
| **Meetings over time** | Area chart | Meetings per week over the last 3 months |
| **By type** | Horizontal bar | Meetings per type, most first, in the color of the type's group (§4.2) |
| **Action items per week** | Line chart | Created vs. completed action items per week |

Charts should use the accent color palette, be interactive (hover for tooltips), and respect dark mode. Lines are straight, because a curve shows values that were never measured.

**Effectiveness** is a table and not a chart: four values for up to 23 types don't fit in one. Each cell has a small bar and the percentage. Types without minutes that have this information say so (`meetings_with_data`).

---

### 3.7 Record Page (`/record`)

Controls for starting/stopping recording. Shows live status.

#### 3.7.1 Idle State

```
┌─────────────────────────────────────────────────────────────┐
│                                                             │
│                        ⏺                                    │
│                  Start Recording                            │
│                                                             │
│   Audio Device: MeetingCapture                    [Change]  │
│   Whisper Model: medium                                     │
│   Pipeline: automatic                                       │
│                                                             │
│   Recent recordings:                                        │
│   · Daily Standup — Mar 28, 15:00 — ✅ Processed           │
│   · Q2 Pricing — Mar 27, 14:00 — ✅ Processed              │
│                                                             │
└─────────────────────────────────────────────────────────────┘
```

#### 3.7.2 Recording State

```
┌─────────────────────────────────────────────────────────────┐
│                                                             │
│ 🔴 Recording  04:32  ▁▂▃▅▃▂▁▂▃                    [⏹ Stop] │
├─────────────────────────────────────────────────────────────┤
│  Your notes                  [Preview]  │  Title            │
│  ┌───────────────────────────────────┐  │  Who's in the     │
│  │                                   │  │  meeting?         │
│  │                                   │  │  Kind of meeting  │
│  │                                   │  │  Spoken language  │
│  └───────────────────────────────────┘  │                   │
│  Anything specific to focus on?         │                   │
│  Meeting invite · Attached files                            │
│                  [Cancel Recording]                         │
└─────────────────────────────────────────────────────────────┘
```

- Notes come first and get most of the space. What the minutes need to know is beside them, below them in a narrow window
- **Who's talking now?**: above the notes, a button for each typed name and each person from the pasted invite or participant list. A tap saves the name with the position in the audio (`POST /api/recording/speaker-taps/{id}`, sidecar key `speaker_taps`); after diarization it names the voice speaking at that moment (`system1/speaker_taps.py`). The last tap can be undone. Hidden when there are no names
- Invite names are not put in the "Who's in the meeting?" field: typed names are assigned in speaking order and set the number of speakers
- An invite pasted before recording is kept with the form in this tab until the recording starts, and can be removed
- Pulsing red dot animation
- Live elapsed time counter
- Audio level visualizer (waveform or VU meter) using logarithmic dB-scaled levels
- The Record button at the bottom of the sidebar shows a pulsing red dot and the time while recording (visible from any page)
- Recording and pipeline status updates are delivered in real time via WebSocket push (replaced HTTP polling). Each pipeline job is tracked with step/progress/error and auto-cleans up after 60 seconds.
- **Auto-detect capture device**: On page load, calls `GET /api/auto-detect-device` which prefers MeetingCapture aggregate devices, tests each candidate by opening a brief stream to verify it is online, and skips offline devices. Shows an "auto-detected" indicator next to the device name.
- Audio device selection uses native sample rate detection (queries device for its default rate)
- PortAudio re-scan (`sd._terminate()` + `sd._initialize()`) is used to detect newly connected audio devices without restarting

#### 3.7.3 Processing State

```
┌─────────────────────────────────────────────────────────────┐
│                                                             │
│   Processing meeting a1b2c3d4...                           │
│                                                             │
│   ✅  Audio saved (recordings/a1b2c3d4.flac)               │
│   ⏳  Transcribing... (42%)                                │
│   ○   Generating minutes                                   │
│   ○   Indexing                                             │
│                                                             │
│              [ View when ready ]                            │
│                                                             │
└─────────────────────────────────────────────────────────────┘
```

- Step-by-step progress indicator
- Each step: pending (○), in progress (⏳ with optional %), complete (✅), failed (❌)
- On completion, link to the meeting detail page

---

### 3.8 Settings Page (`/settings`)

Visual config editor. Changes write to `config/config.yaml`.

- The sections are links on the left (`?section=`), one shown at a time: General, Recording, AI model, Minutes, Storage & backup, Security, Export, Advanced
- **Never save what was not loaded**: when the settings can't be loaded, the page shows the error and no form. Otherwise saving would replace everything with defaults, including the database path
- **Save only what changed**: the form is compared with what was loaded, and only the top-level parts of the config that differ are sent
- With unsaved changes, a bar with Save and Undo changes stays at the bottom. Going to another page asks first, except when a recording is about to start

#### 3.8.1 Sections

| Section | Settings |
|---------|----------|
| **Recording** | Audio device (dropdown of system devices), sample rate, auto-stop silence threshold |
| **Transcription** | Engine selector (Faster Whisper / Whisper.cpp) with install status badges, Whisper model (dropdown with size/accuracy descriptions + hardware-recommended model hint), language |
| **Speaker ID** | Enable/disable diarization, HuggingFace token status |
| **Performance & Hardware** | MPS CPU fallback toggle (Apple Silicon) — sets `PYTORCH_ENABLE_MPS_FALLBACK=1`. Requires service restart to take effect. Persists to `performance.pytorch_mps_fallback` in config.yaml and is applied at startup via `AppConfig.model_post_init()`. |
| **Minutes Generation** | LLM provider (Anthropic, OpenAI, OpenRouter, Ollama), model (dynamic dropdown fetched from provider APIs — including Ollama local models with size/family info), Ollama status indicator (running/version/not installed), hardware-aware model recommendations, custom model text input, temperature slider, max tokens |
| **Pipeline** | Mode selector (automatic / semi-automatic / manual) |
| **Storage** | Database path, data directory |
| **Appearance** | Dark mode toggle |

**Local AI features in Settings:**
- **Transcription engine selector**: Dropdown to choose between Faster Whisper (GPU-accelerated, best accuracy) and Whisper.cpp (lower memory, faster on CPU). Install status badges show which engines are available.
- **Hardware detection**: `GET /api/config/hardware` detects GPU type, VRAM, RAM and recommends optimal Whisper model and Ollama models. Recommendations shown inline in the settings UI.
- **Ollama integration**: When Ollama is selected as provider, the model dropdown is populated by querying the local Ollama instance (`GET /api/config/provider-models?provider=ollama`). Models show parameter size and disk size. An Ollama status badge shows whether the server is running and its version.
- **Model refresh**: All providers (including Ollama) support a Refresh button to re-fetch available models.

Each setting has a label, description, and appropriate input control (dropdown, slider, toggle, text input). Clicking a label goes to its field.

---

## 4. Components Library

### 4.1 Core Components

| Component | Description |
|-----------|-------------|
| `MeetingRow` | One-line row in the meeting list. |
| `MeetingCard` | Row with a summary, in the meeting history of a person. |
| `MeetingTypeBadge` | Square in the color of the type's group (§4.2) and its name. |
| `ActionItemRow` | One confirmed or rejected action: checkbox, description, owner, due date, meeting. Toggle updates DB (§3.2.7). |
| `ReviewList` | Proposals to accept, edit or reject, with the keys A, E and X (§3.2.7). |
| `PageHeader` | The bar at the top of a page, with its name and filters. |
| `Key` | A key to press, as shown beside buttons and at the bottom of pages. |
| `Segmented` | Switch between a few views. |
| `Icon` | Line icons for the menu and buttons. |
| `DecisionCard` | Decision description with maker and source meeting link. |
| `PersonAvatar` | Circle with initials, in a neutral color. |
| `SearchBar` | Debounced input with filter chips, command palette shortcut (`Cmd+K`). |
| `AudioPlayer` | Minimal play/pause/seek/volume. Syncs with transcript segments. |
| `MarkdownRenderer` | Renders minutes markdown with proper styling. Interactive checkboxes. |
| `TagEditor` | Inline tag list with add/remove. Autocompletes from existing tags. |
| `DateRangePicker` | Two-date picker with presets (Today, This Week, etc.). |
| `EmptyState` | Centered icon + message + CTA button for empty pages. |
| `Skeleton` | Content placeholder animation (shimmer) for loading states. |
| `ConfirmModal` | Confirmation dialog for destructive actions (delete). |
| `Toast` | Bottom-right notification for success/error feedback. |
| `StatusStepper` | Vertical step list showing pipeline progress (recording page). |

### 4.2 Meeting Type Colors

A type has the color of its group. 23 separate colors can't be told apart, least of all as calendar dots.

| Group | Types | Token | Light Mode | Dark Mode |
|-------|-------|-------|-----------|-----------|
| Team meetings | `standup`, `team_meeting`, `retrospective`, `planning`, `brainstorm`, `decision_meeting` | `type-team` | `#19966E` | `#1EA87B` |
| 1-on-1s | `one_on_one_direct_report`, `one_on_one_leader`, `one_on_one_peer`, `one_on_one` | `type-one-on-one` | `#1D6FD8` | `#4F8AFB` |
| Leadership & reviews | `leadership_meeting`, `board_meeting`, `business_review`, `performance_review`, `architecture_review`, `incident_review` | `type-leadership` | `#A3279E` | `#C04BB9` |
| Customers, vendors & interviews | `customer_meeting`, `account_strategy`, `partner_meeting`, `vendor_meeting`, `interview`, `interview_debrief` | `type-external` | `#C2570C` | `#C96A1A` |
| Other | `other` and types without a group | `type-other` | `#6B7280` | `#8B909C` |

The four colors stay distinguishable with red-green color blindness. The calendar shows one dot per group.

The values are in `web/src/app.css`; which type is in which group is in `web/src/lib/meetingTypes.js`. Every badge, dot and chart reads that list, so a new meeting type only has to be added there.

---

## 5. REST API (Backend)

The web UI is powered by a FastAPI backend. All state changes go through the API; the UI never touches SQLite directly.

### 5.1 Endpoints

```
GET    /api/meetings                         # List meetings (paginated, filtered)
       ?q=<search>&type=<type>&after=<date>&before=<date>&person=<email>
       &limit=20&offset=0
GET    /api/meetings/:id                     # Meeting detail — includes: tldr, confidentiality, minutes_markdown,
                                              # summary, detailed_notes, action_items, decisions, discussion_points,
                                              # risks_and_concerns, open_questions, follow_ups, parking_lot,
                                              # prior_action_updates, email_draft, key_topics,
                                              # meeting_effectiveness, sections
GET    /api/meetings/:id/transcript          # Full transcript with segments (id, start, end, speaker, text) + speakers mapping
PATCH  /api/meetings/:id/transcript/speakers # Rename speakers. Body: {"mapping": {"SPEAKER_00": "Tom"}} or {"ordered_names": ["Tom", "Mary"]}
GET    /api/meetings/:id/audio               # Stream audio file
PATCH  /api/meetings/:id                     # Update tags, status, title.
                                              # A title change rewrites the embedded title in the on-disk minutes
                                              # JSON/MD, refreshes the FTS index, mirrors the new title to the
                                              # notes sidecar, and renames the Obsidian export. Internal files
                                              # are keyed by UUID and stay put. Body: {"title": "..."}
DELETE /api/meetings/:id                     # Delete meeting + all data

GET    /api/search?q=<query>                 # Full-text search
       &type=<type>&after=<date>&before=<date>&limit=20

GET    /api/action-items                     # All action items (filtered)
       ?owner=<email>&status=<open|done|all>&overdue=true
PATCH  /api/action-items/:id                 # Update status
       { "status": "done" }

GET    /api/decisions                        # All decisions (filtered, paginated)
       ?after=<date>&before=<date>&limit=50

GET    /api/people                           # All known people
GET    /api/people/:id                       # Person detail
GET    /api/people/:id/meetings              # Meetings for a person
GET    /api/people/:id/action-items          # Action items for a person
PATCH  /api/people/:id                       # Rename (propagates to action_items.owner + decisions.made_by) and/or change email
DELETE /api/people/:id                       # Delete person (removes from meeting_attendees, keeps historical owner/made_by strings)
POST   /api/people/:id/merge                 # Merge into another. Body: {"target_id": "...", "rename_actions": true}

GET    /api/stats                            # Aggregate statistics
GET    /api/stats/meetings-over-time         # Weekly meeting count series
GET    /api/stats/by-type                    # Meeting type distribution
GET    /api/stats/action-velocity            # Created vs. completed actions per week

POST   /api/recording/start                  # Start recording, returns meeting_id
POST   /api/recording/stop                   # Stop recording, triggers pipeline
GET    /api/recording/status                 # Current recording state + elapsed time

GET    /api/config                           # Get current config
PATCH  /api/config                           # Update config
       { "recording": { "audio_device": "MeetingCapture" } }
GET    /api/config/provider-models?provider=X  # Fetch models (Anthropic/OpenAI/OpenRouter/Ollama)
GET    /api/config/custom-models             # Previously used custom models
GET    /api/config/hardware                  # Detect GPU/RAM, recommend models
GET    /api/config/transcription-engines     # List available transcription engines + install status

GET    /api/audio-devices                    # List available audio devices
GET    /api/auto-detect-device               # Auto-select best capture device

POST   /api/meetings/:id/regenerate          # Re-run minutes generation
POST   /api/meetings/:id/export              # Export (body: { format: "pdf" | "md" })
```

### 5.2 WebSocket

```
WS /ws/recording                             # Live recording status updates
   → { "state": "recording", "elapsed_seconds": 42, "audio_level": 0.7 }
   → { "state": "processing", "step": "transcribing", "progress": 0.42 }
   → { "state": "done", "meeting_id": "..." }

WS /ws/pipeline/:meeting_id                  # Pipeline progress for a specific meeting
   → { "step": "transcribing", "progress": 0.8 }
   → { "step": "generating", "progress": 0.0 }
   → { "step": "done" }
```

### 5.3 Response Shapes

All list endpoints return:
```json
{
  "items": [...],
  "total": 47,
  "limit": 20,
  "offset": 0
}
```

Error responses:
```json
{
  "error": "Meeting not found",
  "detail": "No meeting with ID abc123"
}
```

---

## 6. Tech Stack

| Layer | Technology | Rationale |
|-------|-----------|-----------|
| **Frontend framework** | Svelte 5 + SvelteKit | Minimal boilerplate, fast, small bundle |
| **Build** | Vite | Fast HMR, standard tooling |
| **Styling** | Tailwind CSS | Utility-first, easy dark mode, consistent spacing |
| **Charts** | Chart.js (via svelte-chartjs) | Lightweight, well-documented |
| **Markdown** | `marked` + `DOMPurify` | Render minutes safely |
| **HTTP client** | `fetch` (native) | No extra dependency needed |
| **Audio** | HTML5 `<audio>` + Web Audio API | Waveform visualization, time sync |
| **Backend** | FastAPI | Already in the stack, async, auto-docs |
| **WebSocket** | FastAPI WebSocket | Live recording status |
| **Serving** | FastAPI serves Svelte build as static files | Single process, no nginx |

### 6.1 Frontend Directory Structure

```
web/
├── package.json
├── svelte.config.js
├── vite.config.js
├── tailwind.config.js
├── src/
│   ├── app.html                    # HTML shell
│   ├── app.css                     # Tailwind imports + custom properties
│   ├── lib/
│   │   ├── api.js                  # API client (fetch wrappers)
│   │   ├── stores/
│   │   │   ├── meetings.js         # Meeting list store
│   │   │   ├── recording.js        # Recording state store (WebSocket)
│   │   │   └── theme.js            # Dark mode store
│   │   └── components/
│   │       ├── MeetingCard.svelte
│   │       ├── MeetingTypeBadge.svelte
│   │       ├── ActionItemRow.svelte
│   │       ├── AudioPlayer.svelte
│   │       ├── SearchBar.svelte
│   │       ├── MarkdownRenderer.svelte
│   │       ├── PersonAvatar.svelte
│   │       ├── TagEditor.svelte
│   │       ├── StatusStepper.svelte
│   │       ├── EmptyState.svelte
│   │       ├── ConfirmModal.svelte
│   │       ├── Toast.svelte
│   │       └── Skeleton.svelte
│   └── routes/
│       ├── +layout.svelte          # Shell (sidebar)
│       ├── +page.svelte            # / (Meetings list)
│       ├── meeting/
│       │   └── [id]/+page.svelte   # /meeting/:id (Meeting detail)
│       ├── actions/+page.svelte    # /actions
│       ├── decisions/+page.svelte  # /decisions
│       ├── people/
│       │   ├── +page.svelte        # /people
│       │   └── [id]/+page.svelte   # /people/:id
│       ├── stats/+page.svelte      # /stats
│       ├── record/+page.svelte     # /record
│       └── settings/+page.svelte   # /settings
└── static/
    └── favicon.svg
```

---

## 7. Keyboard Shortcuts

| Shortcut | Action |
|----------|--------|
| `Cmd+K` / `Ctrl+K` | Focus global search (command palette) |
| `⌥⇧R` / `Alt+Shift+R` | Toggle recording start/stop (`Cmd+R` would block reloading the page) |
| `Esc` | Close modal / clear search / navigate back |
| `J` / `K` | Navigate down/up in meeting list |
| `Enter` | Open selected meeting |
| `Space` | Toggle audio play/pause (on transcript tab) |
| `←` / `→` | Seek audio ±5 seconds |

---

## 8. Accessibility

- All interactive elements are keyboard-navigable
- ARIA labels on icon-only buttons
- Focus rings visible in keyboard-navigation mode (hidden on mouse click)
- Color is never the only differentiator (icons + text accompany color coding)
- Respects `prefers-reduced-motion` (disables transitions)
- Minimum contrast ratios meet WCAG AA (4.5:1 for text)
- A page that can't load its content says so, with "Try again" (`LoadError.svelte`). It never looks empty

---

## 9. Launch Configuration

```yaml
# config/config.yaml additions
api:
  enabled: true
  host: "127.0.0.1"
  port: 8080

web_ui:
  enabled: true
  port: 3000              # Dev server port (Vite); production is served by FastAPI
```

**Development**:
```bash
# Terminal 1: API server
mm serve                  # FastAPI on :8080

# Terminal 2: Svelte dev server with HMR
cd web && npm run dev     # Vite on :3000, proxies /api → :8080
```

**Production**:
```bash
cd web && npm run build   # Build to web/build/
mm serve                  # FastAPI serves API + static build on :8080
```

Single process, single port, no reverse proxy needed.
