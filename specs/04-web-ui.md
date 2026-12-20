# System 4: Web UI

## Overview

A visually polished, browser-based single-page application. In production, everything (API + UI) is served from `localhost:8080` by FastAPI. In development, the Svelte dev server runs at `localhost:3000` and proxies API requests to `:8080`. Built with Svelte + Vite on the frontend and FastAPI on the backend. The UI provides an intuitive way to browse, search, and manage meetings without touching the CLI.

---

## 1. Design Principles

### 1.1 Visual Identity

- **Clean, warm, professional** — think Linear meets Notion. Not sterile or clinical.
- **Generous whitespace** — content breathes. No cramped tables or walls of text.
- **Soft color palette** — muted backgrounds, accent colors for interactive elements, never garish.
- **Typography-first** — IBM Plex Sans, served by the app itself (`web/src/lib/fonts`). 14px for the interface, 15px for text to read (`text-read` and `.markdown-content`), never smaller than 12px. Monospace only for IDs and timestamps.
- **Subtle motion** — transitions on route changes (150-200ms fade), hover states, skeleton loaders instead of spinners.

### 1.2 Color System

| Token | Light Mode | Dark Mode | Usage |
|-------|-----------|-----------|-------|
| `bg-primary` | `#EEF2F3` | `#0C1518` | Page background |
| `bg-surface` | `#FFFFFF` | `#132024` | Cards, panels, modals |
| `bg-surface-hover` | `#E6ECEE` | `#1B2B30` | Hover state on surfaces |
| `border-subtle` | `#D3DCDF` | `#263A40` | Dividers, card borders |
| `text-primary` | `#0F2127` | `#E6EFF1` | Headings, body text |
| `text-secondary` | `#405158` | `#A9BBC1` | Metadata, timestamps, labels |
| `text-muted` | `#54656C` | `#8CA0A7` | Hints, dates and names in lists, placeholders |
| `accent` | `#0B6673` | `#62C9D6` | Links, active states, primary buttons |
| `accent-hover` | `#084F5A` | `#86DAE4` | Hover on accent elements |
| `on-accent` | `#FFFFFF` | `#04252B` | Text and icons on an accent background |
| `success` | `#22C55E` | `#4ADE80` | Completed actions, positive indicators |
| `warning` | `#F59E0B` | `#FBBF24` | Overdue items, alerts |
| `danger` | `#EF4444` | `#F87171` | Destructive actions, errors |
| `success-text` | `#166534` | `#4ADE80` | Text: completed, OK |
| `warning-text` | `#854D0E` | `#FBBF24` | Text: overdue, warnings |
| `danger-text` | `#A61B1B` | `#F87171` | Text: errors, delete |
| `info-text` | `#1D4ED8` | `#60A5FA` | Text: neutral status |

Text needs a contrast of at least 4.5:1 on every background it is used on, including the hover and selected ones. `success`, `warning` and `danger` are for fills and borders: as text they are too light in light mode. White text goes on `green-700`, `red-600` or darker, and text on `accent` uses `text-on-accent`, because the accent is light in dark mode.

The sidebar is dark in both themes. It sets its own values for these tokens in `.sidebar` in `app.css`.

Corners are 4px on controls and cards and 6px on dialogs. Badges and avatars are round.

For a tint of `accent`, `danger` or `text-muted`, use the Tailwind color (`bg-accent/10`). `bg-[var(--accent)]/10` has no effect.

### 1.3 Dark Mode

- Toggle in the top-right corner (sun/moon icon)
- Follows system preference on first visit (`prefers-color-scheme`)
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
┌─────────────────────────────────────────────────────────────────┐
│  ┌─────────┐   Meeting Minutes Taker          🔍  ☀️  ⚙️       │
│  │ Logo    │                                                    │
├──┴─────────┴────────────────────────────────────────────────────┤
│  │           │                                                  │
│  │  Sidebar  │               Main Content Area                  │
│  │           │                                                  │
│  │  📋 Meetings │                                               │
│  │  ✅ Actions   │                                               │
│  │  📌 Decisions │                                               │
│  │  👤 People    │                                               │
│  │  📊 Stats     │                                               │
│  │           │                                                  │
│  │  ──────── │                                                  │
│  │  ⏺ Record │                                                  │
│  │  ⚙ Settings│                                                  │
│  │           │                                                  │
└──┴───────────┴──────────────────────────────────────────────────┘
```

### 2.2 Sidebar Navigation

The sidebar is the primary navigation. It is always visible on desktop (240px wide), collapsible on tablet/mobile.

| Item | Icon | Route | Description |
|------|------|-------|-------------|
| **Meetings** | `📋` | `/` | Default view. Meeting list and search. |
| **Action Items** | `✅` | `/actions` | Cross-meeting action item tracker |
| **Decisions** | `📌` | `/decisions` | Decision log across all meetings |
| **People** | `👤` | `/people` | People directory with meeting history |
| **Stats** | `📊` | `/stats` | Meeting analytics and charts |
| — separator — | | | |
| **Record** | `⏺` | `/record` | Recording controls |
| **Settings** | `⚙` | `/settings` | Configuration editor |

Active item has accent-colored left border and tinted background.

### 2.3 Top Bar

- **Left**: App logo/icon + "Meeting Minutes" title (clickable → home)
- **Center**: Global search input (always visible on desktop, icon-only on mobile that expands)
- **Right**: Record button, dark mode toggle, settings gear. While recording, a bar below the top bar shows time, sound level and Stop on every page

---

## 3. Pages & Views

### 3.1 Meetings Page (`/`)

The default landing page. Shows all meetings with powerful filtering.

#### 3.1.1 View Modes

Three view modes, toggleable via segmented control in the top-right:

**List View** (default):

```
┌─────────────────────────────────────────────────────────────┐
│  🔍 Search meetings...          [Type ▾] [Date ▾] [≡ ▦ 📅]│
├─────────────────────────────────────────────────────────────┤
│                                                             │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  Daily Standup                          Mar 28, 2026│   │
│  │  standup · 15 min · Alice, Bob, Carol               │   │
│  │  Sprint velocity discussed. Bob blocked on API...   │   │
│  │  ✅ 2 actions · 📌 1 decision                       │   │
│  └─────────────────────────────────────────────────────┘   │
│                                                             │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  Q2 Pricing Decision                   Mar 27, 2026│   │
│  │  decision_meeting · 45 min · Alice, Dave, Eve       │   │
│  │  Decided to adopt tiered pricing model...           │   │
│  │  ✅ 4 actions · 📌 3 decisions                      │   │
│  └─────────────────────────────────────────────────────┘   │
│                                                             │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  1:1 with Bob                          Mar 26, 2026│   │
│  │  one_on_one · 30 min · Alice, Bob                   │   │
│  │  Career growth discussion. Bob interested in...     │   │
│  │  ✅ 1 action                                        │   │
│  └─────────────────────────────────────────────────────┘   │
│                                                             │
│                     Load More ↓                             │
└─────────────────────────────────────────────────────────────┘
```

Each meeting card shows:
- **Title** (bold, large)
- **Date** (right-aligned, secondary text)
- **Metadata row**: meeting type badge (colored pill), duration, attendee names (truncated with `+N more`)
- **Summary snippet**: first 1-2 lines of the summary, faded overflow
- **Counts row**: action item count (confirmed-only, matching the global tracker), decision count — clickable to jump to those sections
- **"N to review" pill**: when the meeting has any `proposal_state == "proposed"` items, a small accent-colored pill appears on the metadata row (`MeetingListItem.proposed_action_count` from the API). One click jumps to the meeting's Actions tab so the user can review without context-switching.
- **Hover**: subtle lift shadow, entire card is clickable

**Grid View**:

Same data, displayed as a 2-3 column card grid. Better for visual scanning. Cards are taller, show a colored strip on top based on meeting type.

**Calendar View**:

Month calendar with dots/pills on days that have meetings. Clicking a day shows that day's meetings in a side panel. Meeting type indicated by dot color.

#### 3.1.2 Filters & Search

- **Search bar**: Full-text search with debounced input (300ms). Shows results inline, replacing the list.
- **Type filter**: Dropdown multi-select with colored meeting type badges
- **Date filter**: Date range picker (presets: Today, This Week, This Month, This Quarter, Custom)
- **Person filter**: Searchable dropdown of known attendees
- **Active filters** shown as dismissible chips below the search bar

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
┌─────────────────────────────────────────────────────────────┐
│  ← Back to Meetings                                        │
│                                                             │
│  Daily Standup                                      [Edit]  │
│  (standup)  Mar 28 · 15 min  ★★★★☆  Daily standup series →  │
│  (A)(B)(C) Alice, Bob, Carol                                │
│                                                             │
│  ┌─────────┬──────────┬────────────┬────────────┐          │
│  │ Minutes │Transcript│ Actions (2)│ Decisions(1)│ [Export] │
│  ├─────────┴──────────┴────────────┴────────────┤          │
│  │                                               │          │
│  │  ## Summary                                   │          │
│  │  Sprint velocity discussed. Team agreed to...│          │
│  │                                               │          │
│  │  ## Decisions           ## Risks & Concerns   │          │
│  │  ◆ Ship on Thursday     ⚠ API spec is late    │          │
│  │                                               │          │
│  │  ## Alice                                     │          │
│  │  - **Done**: Completed the API refactor...   │          │
│  │  - **Today**: Working on auth flow...        │          │
│  │  - **Blockers**: None                        │          │
│  │                                               │          │
│  │  ## Bob                                       │          │
│  │  - **Done**: Fixed the CI pipeline...        │          │
│  │  - **Today**: Database migration script...   │          │
│  │  - **Blockers**: Waiting on API spec from... │          │
│  │                                               │          │
│  │  ## Action Items                              │          │
│  │  ☐ Review API spec — Bob (Due: Mar 29)       │          │
│  │  ☐ Update sprint board — Alice               │          │
│  │                                               │          │
│  └───────────────────────────────────────────────┘          │
│                                                             │
│  ┌───────────────────────────────────┐                     │
│  │ 🏷 Tags: engineering, sprint-14   │  [+ Add tag]       │
│  └───────────────────────────────────┘                     │
│                                                             │
│  [Regenerate]                                     [Delete]  │
└─────────────────────────────────────────────────────────────┘
```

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

The row with the tabs and **Export** is sticky: it stays at the top while the page scrolls. Opening another tab after scrolling shows that tab from its start. **Export** offers PDF, Word and Markdown, and is only an icon in windows narrower than 1400px.

#### 3.2.3 Header Section

- **Edit panel**: one **Edit** button opens the title, type and language together. Each has its own button, because the server runs one job per meeting at a time (409 otherwise). **Change type** and **Transcribe again** ask for confirmation and save a changed title first. While minutes are being written, only the title can be changed. `Esc` closes the panel.
- **Title**: Large heading. `Enter` in the edit panel saves. Saving calls `PATCH /api/meetings/:id` with `{title}`; the server rewrites the embedded title in `data/minutes/{id}.md` (`# heading`) and `data/minutes/{id}.json` (`metadata.title`), refreshes the FTS index, mirrors the new title to `data/notes/{id}.json` (so a future regeneration won't overwrite it), and renames the Obsidian export from `{date} {old_safe_title}.md` to `{date} {new_safe_title}.md`. Internal data files under `recordings/`, `transcripts/`, `minutes/`, and `notes/` are keyed by `meeting_id` (UUID) and are not renamed.
- **Details line**: Meeting type (colored badge), date, duration, effectiveness and series on one line, plus the state when it matters: `Regenerating minutes…`, `Regeneration failed` or `Language unsure`
- **Attendees**: One line with up to 5 avatars and 3 names, `+N` for the rest. Click for everyone, with their sentiment.
- **Tags**: Inline editable. Click `+` to add, click `×` on tag to remove.

#### 3.2.4 Minutes Tab

Structured card layout (replaces the old flat markdown render), in this order: the summary, what was decided and what can go wrong, the minutes themselves, and last what has to be done.

- **TL;DR card**: prominent top card showing the `tldr` field (~100-word executive digest). Always present. Omitted only when the field is blank (rare).
- **Confidentiality pill**: badge next to the meeting title showing `public` / `internal` / `confidential` / `restricted` with escalating color (green → blue → amber → red).
- **Summary card**: accent left-border, sentiment badge in the corner, summary text.
- **Decisions** (◆) and **Risks & Concerns** (yellow left border, ⚠ per item): side by side when both fit, otherwise below each other. Both show all items. "Details →" opens the Decisions tab.
- **Detailed notes**: collapsible card, open at first.
- **Key topics chips**: hashtag-style chips from `key_topics`.
- **Discussion section**: collapsible cards for each item in `discussion_points`. Header bar shows topic title, sentiment badge, and participant avatars (up to 3 + overflow). Click to expand for full summary and complete participant list. "Expand all / Collapse all" toggle beside the heading.
- **Open Questions**: blue left-border card with ? icon per item; shows `raised_by` and `owner` chips.
- **Parking lot**: dashed-border card.
- **Follow-ups**: card with owner/timeframe badges per item.
- **Action items**, last: every item except the rejected ones, `○` for confirmed and done, `?` for proposed. The subhead reads `{C} confirmed`, plus `· {M} to review` while there are proposals. The link to the Actions tab reads "Review →" in that case and "Details →" otherwise.
- **Prior Action Item Updates**: card listing each `{action_item_id, new_status, evidence}` with a status pill (done / in_progress / cancelled) — the system auto-closed these during ingestion based on the LLM's acknowledged-closure detection.
- **Follow-up Email Draft**: card with a "Copy" button; renders `subject`, `to`, `cc`, and `body`. Only shown when `email_draft` is non-null.
- **Sections fallback**: when `discussion_points` is empty but `sections[]` (from text+regex path) has content, renders sections as collapsible cards identical to Discussion. Deduplicates sections whose headings match already-rendered cards.
- **Raw markdown toggle**: button in the top-right of the summary card switches to the original markdown blob for anyone who wants the flat view.

Card data comes from `MinutesResponse`: `tldr`, `confidentiality`, `sentiment`, `discussion_points`, `risks_and_concerns`, `open_questions`, `follow_ups`, `parking_lot`, `prior_action_updates`, `email_draft`, `key_topics`, `meeting_effectiveness`, `sections`. Fields are populated from `minutes.structured_json` in the DB or fall back to reading the on-disk minutes JSON file. Empty fields render no card (no "Not discussed" placeholders).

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
- **Click-to-seek**: Click any timestamp to jump audio to that point.

#### 3.2.7 Actions Tab — Review Workflow

LLM-extracted action items land as **proposals** on this tab and only become tracked actions after the user accepts them. The contract is the same one specified in `specs/02-minutes-generation.md` § 4A.3.3: only `proposal_state == "confirmed"` items reach the global tracker, the rendered markdown, the Obsidian / DOCX exports, the chat embeddings, and the prior-action carryover.

**Review banner** (rendered at the top of the tab when `proposedActions.length > 0`):

```
┌─────────────────────────────────────────────────────────────┐
│  5 proposed actions to review                               │
│  Accept turns each into a tracked action.   [Accept all]    │
│  Edit before accepting if the wording is off. [Reject all]  │
└─────────────────────────────────────────────────────────────┘
```

- **Accept all** → `POST /api/action-items/bulk-review/{meeting_id}` with every proposed id under `confirm`.
- **Reject all** → same endpoint with every proposed id under `reject`.

**ActionItemRow states** (`web/src/lib/components/ActionItemRow.svelte`):

| State | Marker | Body | Trailing controls |
|-------|--------|------|------|
| Proposed | dashed-border `?` circle, dashed-border container, `PROPOSED` chip | description + owner + due chips | **Accept · Edit · Reject** |
| Edit (proposed only) | same `?` circle | three inline inputs: description / owner / due_date (date picker) | **Save · Cancel** |
| Confirmed, open | square checkbox | description + owner/due chips | (none — checkbox toggles done) |
| Confirmed, done | filled green checkbox | line-through description | (checkbox toggles back to open) |
| Rejected | dashed-border `?` (muted, opacity 50%), `REJECTED` chip, line-through description | — | **Restore** (flips back to confirmed) |

Per-row Accept / Reject calls `PATCH /api/action-items/{id}` with `{proposal_state: "confirmed" | "rejected"}`. **Edit** opens an inline editor that PATCHes `{description, owner, due_date}` and (when the user clicks the green Accept on the form) flips `proposal_state` to `confirmed` in the same request.

After any Accept / Reject / Edit, the parent `MeetingDetail` refetches the meeting via `onActionRowUpdate` so counts, the tab label, the list on the Minutes tab, and the rendered minutes markdown all stay in sync. The server side already re-rendered the on-disk `## Action Items` section + Obsidian export via `resync_action_items_artifacts`, so an Obsidian user pivots to their vault and sees the curated set immediately.

**Regenerate caveat.** Hitting **Regenerate** on a meeting wipes and re-extracts action items; every fresh item lands back as `proposed` and the user re-reviews. This is intentional and called out in the regenerate confirmation modal.

#### 3.2.8 Action Bar

Bottom of the page. **Export** is beside the tabs (3.2.2).

| Button | Style | Action |
|--------|-------|--------|
| **Regenerate** | Ghost/outlined | Re-run LLM generation with current transcript |
| **Delete** | Ghost/outlined, danger color | Confirmation modal, then delete all data |

---

### 3.3 Action Items Page (`/actions`)

A filterable list of all action items across meetings. The page is scoped to **confirmed** actions by default — proposals live on the per-meeting Actions tab and don't pollute the global tracker until you bless them.

#### 3.3.1 Default: List View

```
┌─────────────────────────────────────────────────────────────┐
│  Action Items     [Confirmed | Proposed | All] [Owner ▾]   │
│                                          [Status ▾]         │
│  Confirm all proposals from before a date…                  │
│                                                             │
│  ⌄ Overdue 1                                                │
│  ☐  Review API spec                                        │
│     Bob · Overdue: Mar 29 · from Daily Standup             │
│                                                             │
│  ⌄ Next 7 days 1                                            │
│  ☐  Send revised pricing proposal to Acme                  │
│     Dave · Due Apr 1 · from Q2 Pricing Decision            │
│                                                             │
│  ⌄ No date 1                                                │
│  ☐  Update sprint board                          [Edit]    │
│     Alice · from Daily Standup                             │
│                                                             │
│  › Completed 4                                              │
│                                                             │
└─────────────────────────────────────────────────────────────┘
```

- Checkbox toggles status between open/done (instant, optimistic update)
- Each item links to its source meeting
- Overdue items have a warning color. An item is overdue from the day after its due date
- Grouped by due date, soonest first (`groupByDue` in `web/src/lib/actions.js`): **Overdue**, **Next 7 days** (today up to and including 7 days from now), **Later**, **No date**. Then **Completed** and **Rejected or cancelled**, folded at first. Empty groups are left out. Which groups are folded is kept in the browser
- A due date can be text, because the minutes may say "next week". It is shown as it is, in **No date**
- Confirmed open items have an **Edit** button on hover and focus, for the text, owner and due date
- All items are loaded, 200 per request. After a change the list is refreshed in place and keeps its scroll position

#### 3.3.2 Filters

- **Review state** (chip group, defaults to **Confirmed**):
  - **Confirmed** — what shows up in the tracker today.
  - **Proposed** — every still-unreviewed extraction across the workspace; rows render with the proposed-state ActionItemRow chrome (dashed border, Accept / Edit / Reject buttons) so you can triage in bulk without bouncing between meetings.
  - **All** — confirmed + proposed + rejected, useful for audit.
- **Owner**: Dropdown of all people with assigned actions
- **Status**: Open / In Progress / Done / All
- **Due date**: no filter; the list is grouped by it
- **Meeting**: Filter to a specific meeting's actions

#### 3.3.3 Backlog clear (admin)

A subtle inline link — **Confirm all proposals from before a date…** — sits between the filter row and the list. Clicking it expands a date picker + **Confirm all** button. Submitting calls `POST /api/action-items/confirm-before` with `{before_date}`; the server flips every still-proposed action from meetings on or before that date to `confirmed` and re-renders each affected meeting's markdown + Obsidian export. Designed for the one-time clear right after the proposal-state migration leaves a backlog of historical extractions queued for review — not a permanent admin tool.

---

### 3.4 Decisions Page (`/decisions`)

Chronological log of all decisions across meetings.

```
┌─────────────────────────────────────────────────────────────┐
│  Decision Log                              🔍 Search...    │
│                                                             │
│  Mar 27, 2026                                              │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  Adopt tiered pricing model for Q2                  │   │
│  │  Made by: Alice · Q2 Pricing Decision               │   │
│  └─────────────────────────────────────────────────────┘   │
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
- Searchable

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
| **Time in meetings** | Bar chart | Hours per week spent in meetings |
| **Action item velocity** | Line chart | Created vs. completed action items per week |
| **Top attendees** | Horizontal bar | People with most meetings this month |

Charts should use the accent color palette, be interactive (hover for tooltips), and respect dark mode.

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
│                    🔴 Recording...                          │
│                      04:32                                  │
│                                                             │
│   ▁▂▃▅▃▂▁▂▃▅▇▅▃▂▁▂▃▅▃▂   (live audio waveform)          │
│                                                             │
│   Meeting ID: a1b2c3d4-...                                 │
│   Audio Device: MeetingCapture                              │
│                                                             │
│              [ ⏸ Pause ]  [ ⏹ Stop ]                       │
│                                                             │
└─────────────────────────────────────────────────────────────┘
```

- Pulsing red dot animation
- Live elapsed time counter
- Audio level visualizer (waveform or VU meter) using logarithmic dB-scaled levels
- The top bar also shows a small pulsing red dot when recording is active (visible from any page)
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
| **Appearance** | Dark mode toggle, accent color (optional) |

**Local AI features in Settings:**
- **Transcription engine selector**: Dropdown to choose between Faster Whisper (GPU-accelerated, best accuracy) and Whisper.cpp (lower memory, faster on CPU). Install status badges show which engines are available.
- **Hardware detection**: `GET /api/config/hardware` detects GPU type, VRAM, RAM and recommends optimal Whisper model and Ollama models. Recommendations shown inline in the settings UI.
- **Ollama integration**: When Ollama is selected as provider, the model dropdown is populated by querying the local Ollama instance (`GET /api/config/provider-models?provider=ollama`). Models show parameter size and disk size. An Ollama status badge shows whether the server is running and its version.
- **Model refresh**: All providers (including Ollama) support a Refresh button to re-fetch available models.

Each setting has a label, description, and appropriate input control (dropdown, slider, toggle, text input). Changes are saved on blur or via a "Save" button at the bottom.

---

## 4. Components Library

### 4.1 Core Components

| Component | Description |
|-----------|-------------|
| `MeetingCard` | Clickable card showing meeting summary. Used in list/grid views. |
| `MeetingTypeBadge` | Pill with the meeting type, in the color of its group (§4.2). |
| `ActionItemRow` | Checkbox + description + owner + due date. Toggle updates DB. |
| `DecisionCard` | Decision description with maker and source meeting link. |
| `PersonAvatar` | Circle with initials, color derived from name hash. |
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
│       ├── +layout.svelte          # Shell (sidebar + top bar)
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
