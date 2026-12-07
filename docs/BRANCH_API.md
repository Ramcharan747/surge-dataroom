# Branch API (Package I): the contract

Version 3, 17 Nov 2026. Owner: Package I (`backend/dataroom/branches_api.py`, migrations 048, 049 and 050).
Readers: Package H (Redact panel, "Save to"), Package J (branch menu, View as, branch panel, Share "Sees",
Who sees what). Kept in two places with the same text: `docs/BRANCH_API.md` in the `branchapi` worktree and
`~/Work/surge-dataroom-briefs/BRANCH_API.md`.

**Changes since the first version** (newest first):

- **v3, 17 Nov 2026 (the calls Package J's screens assumed, `frontend/src/branchApi.ts` on `branchui`
  1d43331; every shape below is the one J reads, so J changes nothing).**
  1. *History timeline in the panel's shape* (5.8): `GET /api/branches/{id}/timeline`, newest first, each
     entry with a short sentence (`text`, the list puts the name first), `kind` in J's words, where the
     change sits (`rects`, `page`), `live` / `draft`, and `state_id` to preview. Restore, undo, name and view
     also answer at `/api/branch-entries/{entry_id}/...` (the panel's paths; `/api/branch-history/...` stays).
     `GET /api/branches/{id}/history` also carries `states` (2.3), which the panel reads visits from.
  2. *Show changes* (5.9): `GET /api/branches/{id}/changes?entry=` each person's marks up to an entry.
  3. *See through* is the permission `files.see_through` (after `files.redact`; Admin and every role that
     can redact), replacing v2's `branches.see_through`. The words come with 2.5 for its holders (with who
     redacted and when), from 5.7, and for main's applied redactions from 6.3. Each use is an audit line
     (`branch.see_through`, `file.see_through`), no longer a history entry (`looked_through` is never made).
  4. *Main's versions* (section 6): `GET /api/files/{id}/versions` gains `by_id`, `restored_from` and
     `boxes`; `POST /api/files/{id}/versions/{v}/restore` makes the old version current as a new one.
  5. *Who sees what as a spreadsheet*: `GET /api/rooms/{id}/lines.xlsx` (2.8).
  6. *View as at a history entry*: 3.12 takes `entry_id` (same as 5.3).
  7. *Edit approval is gone from the database too* (migration 050): `branch_draft` never makes a
     `needs_approval` state, publishing (041's `branch_publish`, or Package F's `branch_publish_core` and
     `branch_rebase_draft` when installed) never asks for a second person, and `branch_edit_approve` /
     `branch_edit_send_back` are dropped. Follow main approval is unchanged.

- **v2, 16 Nov 2026 (Ram's decisions, via the lead).**
  1. *Version history per branch, Google Sheets style* (new section 5): every change is an entry (who, when,
     what), each tied to the layer it changed. Preview any entry, restore to it, undo one change, name a
     version, and "show changes" (who made each mark). Restore and undo on a live branch make a draft, which
     reaches the audience only on Publish, like every other change. `GET /api/branches/{id}/history` now
     returns these entries; the list of served states moved to `GET /api/branches/{id}/states` (old 2.3).
  2. *No approval for edits.* An edit on a branch follows the normal publish rule only. Removed: the
     `edit_to_approve` state, the `needs_approval` refusal and blocker, the edit approve and send-back routes
     (old 3.13), `you_can_approve` and approval fields on edits. Follow main still needs a second person.
  3. *No layer switches in the UI.* `PUT /api/branches/{id}/layers/{layer_id}` (old 3.6) is gone; undo and
     restore (section 5) are how a mark or a layer is taken back. Layers are still listed (read only) for
     the Redact panel's groups.
  4. 2.5 marks carry `by`, `at` and `entry_id` (who made each mark), for "show changes".
  5. *See through is for the Surge team only.* New role permission `branches.see_through` ("See through
     redactions"), given by migration 048 to Admin and to every role that has `files.redact`. The words under
     redactions are served only to its holders: new route 5.7 (one page at a time, each use an entry in the
     history, "Maya Kent looked through 3 redactions on page 3"); `words` and `term` in Layer (1.6) are `null`
     without it. Outsiders never get see-through or any "Reveal"; their "Request this" is unchanged.

Built from `design/prototypes/branches.html`, `design/figma/BRANCHES_SPEC.md`, plan sections 8 and 12, and
the schema of Package E (migrations 040, 041). The database functions of 041 do every check again; this API
adds plain messages, one call per screen action, and shapes the screens can draw without more requests.

## 0. Rules every route follows

- **Staff only.** Every route here answers 403 `{"detail": "Not allowed"}` to anyone outside Surge, before
  anything is looked up. Branch names, audiences and states are never sent to a recipient. Recipients see
  only what Package G already gives them (their own line's pages, or "being prepared").
- **Rooms.** Staff who cannot work in the file's room get 404, as if it did not exist.
- **Permissions** (migrations 040, 048): reading needs only work in the room. Changing needs `branches.manage`.
  Approving follow main needs `branches.approve`, and never one's own request. The words under redactions
  need `files.see_through` (2.5, 5.7, 6.3). Hard remove is an Admin only. Room switch for edited branches needs `rooms.settings`. Each route below names its permission.
- **Ids** are uuids as strings. Times are ISO 8601 with offset. "Main" is `null` wherever a branch id is
  expected (a line value of `null` means main).
- **Errors** are JSON `{"detail": "<plain sentence to show>", "reason": "<key>"}`:

| HTTP | reason | When |
|---|---|---|
| 400 | `invalid` | A value is missing or wrong (bad mark, empty name, a group of another room) |
| 401 | (no reason) | Not signed in (`{"detail": "Sign in to continue"}`) |
| 403 | `forbidden` | Outside Surge, or the role lacks the permission; detail names it ("Your role cannot manage branches", "Someone else has to approve your own request" (follow main), "Your role cannot see through redactions", "Only an Admin can delete a branch for good") |
| 404 | `not_found` | No such file, branch, state, entry or layer in a room you work in |
| 409 | `clash` | Audience clash: "Northbeam Partners is already on a line of this file; move them instead", "That would put Dana Wu on two lines of this file. Set them apart first." |
| 409 | `frozen` | "That branch is frozen" (changes refused; audience, freeze, end date and follow off still allowed) |
| 409 | `ended` | "That branch has ended" |
| 409 | `removed` | "That branch was removed" |
| 409 | `preparing` | Publish before the draft is built: "This draft is still being prepared" |
| 409 | `needs_update` | Publish with marks to place again |
| 409 | `edits_off` | Publish with an edit while edited branches are switched off in the room |
| 409 | `parent` | Child: "The branch above has nothing live yet" / "The branch above changed; update this one first" |
| 409 | `unavailable` | A history preview the builder cannot make here (Package F not installed) |
| 409 | `state` | Any other refusal because of the branch's state (detail says which) |

## 1. Objects

### 1.1 Branch (summary), as in the menu, the file details and every list

```json
{
  "id": "uuid", "name": "Strategic buyers", "parent_id": null, "depth": 1, "reason": "Customer terms held back",
  "children": ["uuid"],
  "base_version": 2,                // the main version the live state is on; the open draft's when nothing is live; null if neither
  "behind": 1,                      // main.version - base_version (0 when up to date or no base)
  "state": "main_ahead",            // the ONE state to show: see 1.2
  "state_label": "Main is 1 ahead", // the text the prototype shows for it
  "flags": ["main_ahead", "draft"], // every state that applies, in the order of 1.2
  "can_update": true,               // show Update on the row (state main_ahead, and you hold branches.manage)
  "waits_for": null,                // {"id", "name"} of the parent when state is waits_for_parent
  "live": {State} | null,           // 1.4, without layers
  "draft": {State} | null,          // the open draft (draft or needs_update), 1.4
  "audience": [Entry],              // 1.3, entries that name this branch
  "people": [{"account_id", "name", "email", "org_id", "org_name", "via": "person" | "firm" | "group"}],
  "firms": [{"org_id", "name"}],    // firms with at least one person on it (for chips and avatars)
  "counts": {"layers": 2, "marks": 6, "rules": 1, "edits": 0, "people": 2},   // own layers; marks and rules over own layers that are on
  "follow": {Follow},               // 1.5
  "frozen": {"at": "...", "by": {"id", "name"}} | null,
  "ends_at": "2026-12-15T00:00:00+00:00" | null,
  "removed": {"at": "...", "by": {"id", "name"}} | null,
  "created": {"at": "...", "by": {"id", "name"}}
}
```

### 1.2 The states a branch shows (`state`, `state_label`, `flags`)

In order of precedence; `state` is the first that applies, `flags` lists all that apply.

| state | state_label | When | UI |
|---|---|---|---|
| `removed` | Removed | soft removed (its people are held until moved) | grey, no actions but View as history |
| `ended` | Ended | end date passed (this branch or one above): serves nothing | |
| `frozen` | Frozen | frozen: keeps serving its last live state, takes no changes | |
| `held` | Held | someone is held because of this branch (two groups on two lines) | red, the only red; `held` list in 2.1 names them |
| `being_prepared` | Being prepared | nothing live yet (first draft still building, or never published) | audience sees "Being prepared" |
| `needs_update` | Marks to place again | the open draft has lost or ambiguous marks (carry report) | opens the carry report |
| `waits_for_approval` | Waits for {name} | Follow main asked and not yet approved; name is the asked teammate, else "approval" | |
| `waits_for_parent` | Waits for {parent name} | main is ahead of this child, and its parent is behind main too | no Update on this row: children update after their parent |
| `main_ahead` | Main is N ahead | the live state's base is N versions behind main | Update |
| `draft` | Not shown to the audience yet | an open draft exists (a layer switched, a mark saved) and none of the above | Publish in the panel |
| `up_to_date` | Up to date | none of the above | |

### 1.3 Entry (who is on which line of a file)

```json
{"id": "uuid", "branch_id": "uuid" | null, "kind": "person" | "firm" | "group",
 "account_id": "uuid" | null, "org_id": "uuid" | null, "group_id": "uuid" | null,
 "name": "Ben Carter", "detail": "Corvane Industries",   // person: firm name; firm: "3 people"; group: "5 people"
 "added": {"at": "...", "by": {"id", "name"}}}
```

A person entry beats a firm entry, which beats a group entry. An entry with `branch_id: null` puts someone on
main: that is "set apart" from the branch their firm or group is on.

### 1.4 State (one row of a branch's history; also `live` and `draft`)

```json
{
  "id": "uuid", "seq": 3, "label": "State 3",
  "status": "draft" | "needs_update" | "live" | "superseded" | "discarded",
  "base_version": 3,
  "layers": [{"id", "name", "kind", "from": {"id", "name"} | null}],   // what it applies, ancestors first (omitted in summaries)
  "build": "none" | "queued" | "building" | "ready" | "failed" | "held",  // the rendition: held = marks to place again
  "build_reason": null,             // failed: why
  "rendition_id": "uuid" | null,
  "carry": {"placed": 5, "moved": 2, "lost": 1, "ambiguous": 0, "rule_places": 6,
            "marks": [{"layer", "mark", "kind", "status", "method", "pages", "candidates",
                       "words": "44 percent", "layer_name": "Customer terms", "reason": "Customer data"}]} | null,
  "publishable": false,
  "blockers": ["preparing"],        // reasons (keys of section 0) Publish would be refused with now
  "created": {"at", "by": {"id","name"} | null},     // by null: the follow-main job made it
  "published": {"at", "by": {"id","name"} | null} | null,   // by null: went live on its own (follow main)
  "superseded_at": "..." | null,
  "visits": [{"account_id", "name", "org_name", "visits": 3, "last_at": "..."}]   // history only: the audience's visits served this state
}
```

### 1.5 Follow

```json
{"on": false,
 "asked": {"by": {"id", "name"}, "at": "...", "of": {"id", "name"} | null} | null,   // a request waiting
 "approved": {"by": {"id", "name"}, "at": "..."} | null,
 "you_can_approve": true}          // you hold branches.approve and did not ask
```

Ram's open question (approver): default as built is **any other team member with `branches.approve`** may
approve; the request may name a teammate (`of`), who is shown ("Waiting for Jacob Lee") and is the one asked,
but any other approver may answer.

### 1.6 Layer (in the branch panel and the Redact panel)

```json
{"id": "uuid", "name": "Customer terms", "reason": "Customer data", "kind": "redaction_set" | "office_delta" | "pdf_ops" | "text_delta",
 "base_version": 2, "on": true,                       // on for this branch (inherited layers: as the parent's live state has it)
 "from": {"id", "name"} | null,                       // inherited from that branch: locked, switch it on the branch above
 "marks": [{"id": "m1", "kind": "text" | "area" | "rule" | "cells", "words": "38 percent" | null, "term": null,
            "page": 3 | null, "reason": "Customer data"}],
 "rule_count": 1, "mark_count": 3,
 "added": {"at", "by": {"id", "name"}}, "switched": {"at", "by": {"id", "name"}} | null}
```

`words` is the quoted text of a text mark and `term` the rule's term; both are `null` unless the caller holds
`files.see_through` (never sent outside). `page` is where the mark was drawn
(its own base version).

## 2. Reading

### 2.1 `GET /api/files/{file_id}/branches`  (work in the room)

The branch menu (tree), the file details "Branches" section, the Redact "Save to" list and the Share "Sees" options.

```json
{
  "file": {"id", "name", "room_id", "version": 3, "status": "published", "lined": true},
  "main": {"version": 3, "people": 4, "firms": [{"org_id", "name"}],      // outside people on main who can see the file
           "people_list": [{"account_id", "name", "org_name"}]},
  "branches": [Branch],               // tree order: each root, then its children depth first, by created time
  "held": [{"account_id", "name", "org_name", "lines": [{"id": null | "uuid", "name": "Main" | "Strategic buyers"}]}],
  "can": {"manage": true, "approve": true, "purge": false, "edits_on": false, "see_through": true},   // edits_on: room.branch_edits
  "approvers": [{"id", "name"}]       // other staff in the room with branches.approve (for "Ask to approve")
}
```

Removed branches are left out unless `?removed=1`.

### 2.2 `GET /api/branches/{branch_id}`  (work in the room)

The branch panel, Overview tab. Branch (1.1) plus:

```json
{ ...Branch,
  "parent": {"id", "name"} | null,
  "layers": [Layer],                  // ancestors' first ("From ..."), then own, in the order applied
  "rules": [{"layer_id", "mark_id", "term": "Every customer name", "found": 6 | null, "from": {"id","name"} | null}],
  "edits": [{"id", "layer_id", "what": "page 3" | null, "reason", "requested": {"at", "by"},
             "on": true}],
  "can": {"manage": true, "approve": true, "purge": false, "see_through": true}
}
```

### 2.3 `GET /api/branches/{branch_id}/states`  (work in the room)

What the audience was served: `{"states": [State]}`, newest first, every state ever made except discarded drafts
(`?all=1` includes those). Each with `visits`. "Clicking one shows that state on the page": View as with
`state_id` (3.12).

### 2.4 `GET /api/branch-states/{state_id}`  (work in the room)

One State (1.4) with layers and carry. The carry report screen and the Publish button poll this (every 1 to
2 s while `build` is `queued` or `building`).

### 2.5 `GET /api/branch-states/{state_id}/marks`  (work in the room)

Where each mark of the state lands on its base version, for See through, the dashed outlines of the Redact
panel, and a lost mark's "was here" outline.

```json
{"state_id", "base_version": 3, "resolved": true,     // false: only marks drawn on this base are given (builder not available)
 "marks": [{"layer_id", "mark_id", "status": "placed" | "lost" | "ambiguous",
            "boxes": [[page, x, y, w, h]],               // fractions of the shown page
            "was": [[page, x, y, w, h]] | null,      // lost: where it was drawn on its own base
            "entry_id": "uuid" | null,                 // the history entry (5.1) that added the mark's layer
            "by": {"id", "name"} | null, "at": "...",  // who redacted it and when
            "words": "38 percent" | null,              // the words under it: files.see_through only, else null
            "reason": "Customer data" | null}]}
```

When any `words` are served, the read is one audit line (`branch.see_through`, with the count). The screens'
See through reads this route; the carry report's outlines read it too, so a holder's carry report is also
logged as a look.

### 2.6 `GET /api/files/{file_id}/lines`  (work in the room)

Share dialog "Sees" column: every outside person who can see the file, and every firm and group with an entry.

```json
{"file_id", "version": 3,
 "people": [{"account_id", "name", "email", "org_id", "org_name",
             "line": {"id": null | "uuid", "name": "Main" | "..."},     // what decides for them now
             "via": "person" | "firm" | "group" | null,                 // null: no entry, main
             "set_apart": true,                                         // a person entry differs from their firm's line
             "held": false, "serving": "main" | "branch" | "preparing" | "held"}],
 "firms": [{"org_id", "name", "line": {"id", "name"} | null, "mixed": true, "people": 3}],   // mixed: people of the firm are on different lines
 "entries": [Entry]}
```

### 2.7 `GET /api/rooms/{room_id}/lines?by=firm|person&folder={folder_id}`  (work in the room)

Who sees what (Access tab grid). Files are rows, firms (or people) are columns.

```json
{"room_id", "by": "firm",
 "columns": [{"id": "org uuid" | "account uuid", "name", "people": 3}],
 "rows": [{"file_id", "name", "folder_id", "version": 3,
           "cells": [{"kind": "main" | "branch" | "none" | "preparing" | "held",
                      "label": "Main" | "Strategic buyers" | "No access" | "Being prepared" | "Held",
                      "branch_id": null | "uuid", "extra": 1,          // other lines inside this firm ("+1")
                      "people": [{"account_id", "name", "line": {"id", "name"} | null, "kind"}]}]}]}
```

`by=person`: one column per outside person, `extra` always 0, `people` one row.

### 2.8 `GET /api/rooms/{room_id}/lines.xlsx?by=firm|person&folder={folder_id}`  (work in the room)

The same grid as a spreadsheet: one row per file (File, Folder, Version), one column per firm or person,
each cell the line's label ("Financial sponsors (+1 more)" when a firm's people are on more than one line).
`Content-Disposition: attachment`.

## 3. Changing

Every change answers with the changed object (or `{"ok": true}`), is in the audit log, and takes effect for
the audience only when a state is published, except audience moves (who is on which line takes effect at
once; what a line serves changes only when it publishes).

### 3.1 `POST /api/files/{file_id}/branches`  (branches.manage)

"New branch", "New branch for..." in Redact and "New redaction for this person" in Share. One call.

```json
{"name": "Corvane, operations",         // defaults to the audience's name when empty
 "starts_from": null | "branch uuid",  // null: from main (a root on main's current version); a branch: a child of it
 "reason": "Plant costs" | null,
 "audience": [{"account_id"} | {"org_id"} | {"group_id"}],   // optional; each becomes an entry on this branch (moving them if already on a line)
 "follow": false, "ask": "account uuid" | null,             // share time: ask to follow main (needs a second person)
 "layer": {"name": "Added 16 Nov", "reason": "Plant costs", "marks": [Mark]} | null}   // optional first layer, see 3.5
```

201 `{"branch": Branch, "draft": State | null}`. With a layer, a draft is made and its build queued; Publish
when `build` is `ready` (3.10). A child needs its parent to have a live state (409 `parent`).

### 3.2 `PATCH /api/branches/{branch_id}`  (branches.manage)

`{"name": "..."}` Rename. Allowed when frozen. 200 Branch.

### 3.3 `PUT /api/files/{file_id}/lines`  (branches.manage)

The Share "Sees" menu: put a person, a firm or a group on a line.

```json
{"account_id" | "org_id" | "group_id": "uuid", "line": null | "branch uuid", "clear": false}
```

- Firm row: sets the firm's entry; people of the firm with their own entry keep it ("set apart").
- Person row: a person entry. If the person's line then equals what their firm or group gives them, the
  person entry is removed instead (no longer set apart).
- `clear: true` removes the entry of that person, firm or group (back to what the level below decides, else main).
- Moving replaces the existing entry in one transaction. 200 is the new `GET /api/files/{file_id}/lines`.
- 409 `clash` when a group entry would put someone on two lines.

### 3.4 `DELETE /api/audience/{entry_id}`  (branches.manage)

Removes one entry. 200 `{"ok": true}`.

### 3.5 `POST /api/branches/{branch_id}/layers`  (branches.manage)

Redact "Save to" a branch: the new marks become one layer of this branch, on the branch's base (its live
state's, else its open draft's, else main's current version), and a new draft is made. The live state keeps
serving until Publish.

```json
{"name": "Added 16 Nov", "reason": "Plant costs",
 "marks": [Mark], "draft": true}
```

A **Mark** is one of:

- `{"page": 3, "box": [x, y, w, h], "reason": "Customer data"}`: a box drawn on the page of the branch's base
  version (fractions of the shown page). The server makes the anchor: text anchors for the words under it,
  else an area anchor from the pixels.
- `{"rule": {"term": "Brazos Foods", "case": false} | {"pattern": "\\d{3}-\\d{2}-\\d{4}"}, "reason": "..."}`: a rule.
- `{"anchor": {...anchors.py anchor...}, "boxes": [[page, x, y, w, h]], "reason": "..."}`: as made elsewhere (H).

201 `{"layer": Layer, "draft": State}`. Main-line marks ("Save to Main") are not this route: they stay on the
existing redaction routes until a main-line layer route exists.

### 3.6 (removed in v2)

Layer switches are not shown any more. Take a change back with undo or restore (section 5).

### 3.7 `POST /api/branches/{branch_id}/update`  (branches.manage)

The "Update" button when main is ahead: a draft on main's current version (or `{"base_version": n}`) with the
branch's marks carried. The audience keeps the old state until Publish. A child: 409 `parent` until its
parent is live on that version. 201 State (build queued; then `needs_update` with a carry report, or ready).

### 3.8 `POST /api/branch-states/{state_id}/resolve`  (branches.manage)

The carry report's "Place again" and "Drop" for lost or ambiguous marks of the branch's own layers.

```json
{"marks": [{"layer_id", "mark_id", "place": {"page": 3, "box": [x, y, w, h]}}     // place again on the new words
           | {"layer_id", "mark_id", "drop": true}]}
```

Each affected own layer is replaced by a new layer on the draft's base (marks that carried are kept by their
anchors, placed ones at their new boxes, dropped ones left out); the old layer is switched off for this
branch (kept, never deleted). A new draft is made. 201 State. A mark of an inherited layer: 409 `parent`
("Update {parent} first").

### 3.9 `POST /api/branches/{branch_id}/draft`  (branches.manage)

A fresh draft of the branch as it is now (same base), e.g. after a failed build. 201 State.

### 3.10 `POST /api/branch-states/{state_id}/publish`  (branches.manage)

Make a draft live. The old live state is superseded in the same instant. 200 State (now `live`). Refusals:
`preparing`, `needs_update`, `edits_off`, `parent`, `frozen`, `ended`, `removed`, `clash` (someone would
be held), `state`.

### 3.11 `POST /api/branch-states/{state_id}/discard`  (branches.manage)

Carry report "Discard": the open draft is dropped (kept as `discarded`, never served). 200 `{"ok": true}`.

### 3.12 `POST /api/files/{file_id}/view-as`  (work in the room)

View as a branch (or one state of its history). The staff member gets **their own** visit and **their own**
marked copy (their code and email on every page) of that line's rendition. No session, token, copy or share
link of any recipient is made or touched. Logged `branch.viewed_as`.

```json
{"branch_id": "uuid", "state_id": "uuid" | null,   // null: the live state; else any state of that branch (history, a draft)
 "entry_id": "uuid"}                                 // optional: the branch as it was right after that history entry (as 5.3)
```

200, same fields as `POST /api/files/{id}/open` plus the line:

```json
{"session_id", "copy_id", "code", "copy_status", "pages_done", "reused",
 "rendition_id", "version": 2, "pages": 6,
 "branch": {"id", "name"}, "state": {"id", "seq", "label", "status", "published_at"},
 "audience_label": "Strategic buyers",            // "Viewing as {audience_label}"
 "detail": "On v2 · Corvane Industries · 3 people"}
```

202 `{"status": "preparing", "session_id": null}` while the state's rendition is not built (a build is queued
at priority 10); open again. 409 `state` for a state with no rendition that cannot be built (`needs_update`).
The viewer then uses the normal visit routes with `session_id` (pages, strips, find, comments). Exit is
client side (stop using the session). See through: outlines from 2.5, words from 5.7 (holders of
`branches.see_through` only). A preview of a history entry is 5.3.

### 3.13 (removed in v2)

Edits need no approval. An edit (made by Package N over WOPI) follows the normal publish rule.

### 3.14 Follow main

- `PUT /api/branches/{branch_id}/follow`  (branches.manage) `{"on": true, "ask": "account uuid" | null}`: asks;
  on only when someone else approves. `{"on": false}`: off at once, no approval, also on a frozen branch;
  withdraws any request. 200 Follow.
- `POST /api/branches/{branch_id}/follow/approve`  (branches.approve, not the one who asked): 200 Follow.
- `POST /api/branches/{branch_id}/follow/decline`  (branches.approve): the request is withdrawn. 200 Follow.

### 3.15 Freeze, end date, remove

- `PUT /api/branches/{branch_id}/freeze`  (branches.manage) `{"on": true}`: 200 Branch.
- `PUT /api/branches/{branch_id}/end`  (branches.manage) `{"at": "2026-12-15T00:00:00Z" | null}`: from then
  on the branch (and its children) serves nothing ("Being prepared" for its audience); history stays. 200 Branch.
- `DELETE /api/branches/{branch_id}`  (branches.manage): soft remove; its people are held until moved; kept with
  its history. 200 Branch.
- `DELETE /api/branches/{branch_id}?purge=1`  (Admin only, after a soft remove): deleted for good with its
  children, audience, own layers and states; renditions and visits stay; the audit log keeps a snapshot.
  200 `{"ok": true}`.

### 3.16 `PUT /api/rooms/{room_id}/branch-edits`  (rooms.settings)

`{"on": true}` Edited branches on or off for the room (off by default, Ram). 200 `{"on": true}`.

## 4. What the screens map to

| Screen (spec frame) | Calls |
|---|---|
| B1 Branch menu | 2.1; row click 3.12; Update 3.7; "..." 2.2; New branch 3.1 |
| B2, B3 View as, See through | 3.12, then the visit routes; See through: 2.5 on a branch, 6.3 on main (files.see_through only) |
| B4 Redact, save to a branch | 2.1 for "Save to"; 3.12 to switch the viewer; 2.2 for marks by layer; 3.5 Save; 2.5 outlines |
| B5 Redact, new branch for a person | 3.1 with `audience`, `starts_from`, `layer` |
| B6 Share: Sees, Follow main | 2.6, 3.3, 3.14 (`ask`), 2.1 `approvers` |
| B7 Branch panel | 2.2, 3.10, 3.14, 3.15 |
| B8 Branch history | 5.8 timeline, 5.3 to 5.6 at /branch-entries, 5.9 show changes, 2.3 (in 5.2) visits; main's Version history: 6.1, 6.2; Disclosure record is Package K |
| B12 export | 2.8 |
| B9 Needs update | 3.7, 2.4 (carry), 2.5 (`was`), 3.8, 3.10, 3.11 |
| B10 Compare an edit | Package N (three-way data) |
| B11 File details: Branches | 2.1 (roots, children count, firms) |
| B12 Who sees what | 2.7; a cell's "View as" 3.12 |
| B13, B14 Recipient | nothing here (Package G: 202 "preparing") |

## 5. Version history (Google Sheets style)

Every change to a branch is an entry: who, when, what. Entries are written by the database (migration 048)
whatever made the change, so nothing can skip them. They are never edited or deleted (only a version's name
changes) and go with the branch only when an Admin deletes it for good. Branches never appear in main's
version history. Each entry keeps the branch's recipe right after it (its own layers that were on, in order,
the parent's live layers for a child, and the base version), so any entry can be previewed or restored.

### 5.1 Entry

```json
{"id": "uuid", "seq": 14,                              // 1, 2, 3 ... per branch
 "kind": "created" | "renamed" | "layer_added" | "edit_added" | "layer_on" | "layer_off" | "audience_added" |
         "audience_removed" | "published" | "frozen" | "unfrozen" | "end_set" | "follow_asked" | "follow_on" |
         "follow_off" | "removed" | "restored" | "undone",
 "at": "2026-11-16T10:04:00+00:00", "by": {"id", "name"} | null,   // null: the system (follow main went live)
 "what": "Maya Kent added 3 redactions on pages 2, 3",             // the sentence the history list shows
 "layer": {"id", "name", "marks": 3, "pages": [2, 3]} | null,      // the layer this change was about
 "ref": {"id", "seq"} | null,                                     // restored / undone: the entry acted on
 "detail": {...},                                                 // kind specific, as stored
 "base_version": 3,
 "name": "Sent to Corvane" | null, "named": {"at", "by"} | null,  // a named version
 "can_preview": true,     // the branch had marks right after it (a recipe exists)
 "can_restore": true,     // a manager may restore to it (not the newest entry, branch not frozen or removed)
 "can_undo": true}        // a marks change whose layer is still as that change left it
```

`what` examples: "Maya Kent added 3 redactions on pages 2, 3", "Maya Kent added an edit", "Dana Wu added
Northbeam Partners", "Dana Wu published State 4", "Maya Kent restored the version of 14 Nov, 10:04",
"Maya Kent undid "Customer terms"", "Follow main went live".

### 5.2 `GET /api/branches/{branch_id}/history`  (work in the room)

`?named=1` lists named versions only. `?before={seq}&limit=50` pages back (default 100, newest first).

```json
{"branch": {"id", "name"}, "entries": [Entry], "more": false,
 "draft": {"id", "status", "build"} | null,     // set when restore or undo made a draft that is not live yet
 "states": [State]}                             // as 2.3 (with visits), for the panel
```

### 5.3 `POST /api/branch-history/{entry_id}/view`  (work in the room)

Preview the branch as it was right after that entry. The recipe at that point (main's version then, plus the
layers then on) is one rendition; renditions are content addressed (Package F), so a version is built once and
kept. Answers like View as (3.12) with `"entry": {"id", "seq", "name"}` and `"state": null`; the staff
member's own visit and copy, nothing of any recipient. 202 `{"status": "preparing"}` while it is built
(priority 10); open again. 409 `unavailable` when the builder cannot make a recipe here (Package F not
installed). Entries with `can_preview: false` (nothing marked yet) show main's pages of that version through
the normal file routes instead.

### 5.4 `POST /api/branch-history/{entry_id}/restore`  (branches.manage)

The branch's own layers are set back to what they were right after that entry (switched, never deleted), as
one new entry (`restored`). A child keeps following its parent's current live state. Nothing reaches the
audience until Publish: the answer carries the new draft (or a refusal while one cannot be made).

200 `{"entry": Entry, "branch": Branch, "draft": State | null}`. 409 `frozen`, `removed`, `ended`.

### 5.5 `POST /api/branch-history/{entry_id}/undo`  (branches.manage)

Undo one change to the marks: the layer that entry added or switched on goes off; one it switched off comes
back. A new entry (`undone`); the change stays in the history. Same answer as 5.4. 409 `state` for an entry
that is not a marks change ("restore an earlier version instead") or is already undone.

### 5.6 `PUT /api/branch-history/{entry_id}/name`  (branches.manage)

`{"name": "Sent to Corvane"}` names a version (1 to 120 characters); `{"name": null}` clears it. Allowed on a
frozen branch. 200 Entry.

5.3 to 5.6 also answer at `/api/branch-entries/{entry_id}/view`, `/restore`, `/undo` and `/name` (Package J's paths).

### 5.7 `POST /api/branch-states/{state_id}/see-through`  (files.see_through)

`{"page": 3}`. The words under each redaction of that state on that page, one page at a time (2.5 gives the
whole state at once). Each call that shows words is one audit line (`branch.see_through`); it is not a
history entry (the history is what was done to the branch).

```json
{"state_id", "page": 3, "base_version": 3,
 "marks": [{"layer_id", "mark_id", "boxes": [[3, x, y, w, h]], "words": "38 percent", "reason": "Customer data"}]}
```

403 `forbidden` "Your role cannot see through redactions" without the permission; recipients get 403 like
every route here. Recipients never get see-through or a "Reveal"; their "Request this" goes to Questions
(unchanged).

### 5.8 `GET /api/branches/{branch_id}/timeline`  (work in the room)

The history in the shape of the branch panel's list (Package J's `HistoryEntry`), newest first. `?named=1`,
`?before={seq}&limit=` as 5.2 (default 200).

```json
{"branch": {"id", "name"}, "more": false,
 "entries": [{"id", "seq", "at", "by": {"id", "name"} | null,      // null: Follow main went live on its own
   "kind": "marks" | "unmarks" | "edit" | "audience" | "restored" | "published" | "updated" | "follow" | "frozen" | "created" | "undone",
   "event": "layer_added",                                       // the 5.1 kind underneath
   "text": "redacted 3 items on page 3",                         // without the name: the list writes "Maya Kent redacted ..."
   "page": 3 | null, "rects": [[3, x, y, w, h]],                 // where the change sits (where its marks were drawn)
   "name": "Sent to Corvane" | null, "named": {"at", "by"} | null,
   "live": false,          // the audience's live state ends at this entry (its Publish)
   "draft": false,         // a marks change after the live state: not shown to the audience yet
   "state_id": "uuid" | null,   // the state with exactly this entry's recipe, to open (3.12); null: none was made
   "base_version": 3, "layer": {...} | null, "ref": {"id", "seq"} | null,
   "can_undo": true, "can_restore": true, "can_preview": true,
   "edit": "uuid" | null}]}     // an edit's id (edit_added): the entry offers Compare (Package N)
```

`kind` mapping: layer added and layer back on are `marks`, layer off `unmarks`, an edit `edit`, audience
changes `audience`, a Publish `published` (or `updated` when it moved to another main version), Follow main
asked / on / off `follow`, freeze, unfreeze, end date and delete `frozen`, made and renamed `created`.
`text` examples: "redacted 1 item on page 1", "added Northgate to the audience", "published it to the
audience", "moved it to v3 and published it", "followed main to v3", "restored "Sent to Corvane"",
"undid "redacted 2 items on pages 2, 3"", "asked Kim to let it follow main".

### 5.9 `GET /api/branches/{branch_id}/changes?entry={entry_id}`  (work in the room)

Show changes: the branch's redactions right after that entry (default: now), grouped by who made each, for
colouring. A child's inherited marks are included under who made them on the branch above.

```json
{"entry_id", "base_version": 3,
 "people": [{"by": {"id", "name"}, "tone": 0,       // tone: 0, 1, 2 ... in order of first appearance
             "boxes": [[page, x, y, w, h]], "last_at": "..."}]}
```

## 6. Main's versions

### 6.1 `GET /api/files/{file_id}/versions`  (anyone who may see the file; the existing route)

A list, newest first. Added in v3: `by_id`, `restored_from`, `boxes`.

```json
[{"version": 3, "pages": 12, "bytes": 1234, "created_at": "...",
  "source": "upload" | "redaction" | "edit" | "restore",       // how it was made
  "note": "Restored v1" | null, "by": "Kim" | null, "by_id": "uuid" | null,
  "restored_from": 1 | null,                                    // source restore: the version it brought back
  "boxes": [[page, x, y, w, h]],                                // source redaction: the areas it took out (staff only; [] for others)
  "copies_given": 2}]
```

### 6.2 `POST /api/files/{file_id}/versions/{version}/restore`  (files.upload)

Body optional `{"note": "..."}`. That version becomes current again as a new version (`source: "restore"`,
`restored_from`), from the same stored file, with its checks, its Office original and its sheet layout.
Nothing is deleted or rewritten; copies already given out stay as they were; branches see "Main is 1 ahead"
as for any new version. 200 `{"version": 4, "restored_from": 2}`. 409 `state` "That is already the current
version"; 404 for a version that does not exist; 403 `forbidden` "Your role cannot upload files".

### 6.3 `GET /api/files/{file_id}/see-through`  (files.see_through)

See through on main: each redaction applied to main since its last upload (or restore), with the words it
took out (read from the version it was applied to), who applied it and when. One audit line per read
(`file.see_through`).

```json
{"file_id", "version": 4,
 "marks": [{"id", "status": "placed", "boxes": [[page, x, y, w, h]], "words": "38 percent" | null,
            "reason": "manual", "version": 3, "by": {"id", "name"}, "at": "..."}]}
```
