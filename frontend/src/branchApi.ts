// The branch screens' one door to the server (package J, 16 Nov 2026). Every path the branch menu, View as,
// the branch panel, Needs update, the Share dialog's "Sees" column, Who sees what and the recipient's
// "Request this" use is in this file, and the server's shapes are turned into the screens' shapes here, so a
// change to package I's contract (~/Work/surge-dataroom-briefs/BRANCH_API.md, version 1) is a change here only.
//
// Not yet in that contract, and assumed here until package I (or N, R) publishes them, each marked ASSUMED:
// the history timeline and its actions (Ram, 16 Nov: Google Sheets style version history), the edit compare
// (package N), and the recipient's Request this (package R).
import { api } from "./api";

// ---------------------------------------------------------------- Ram's open questions, as one constant each
/** Who may approve "Follow main": "any" = any other team member with branches.approve (the default),
 *  "named" = the asker names a teammate, shown as "Waiting for Jacob Lee" (any approver may still answer). */
export const FOLLOW_APPROVER: "any" | "named" = "any";
/** Undoing a change on a live branch makes a draft that needs Publish (true), or goes live at once (false). */
export const UNDO_NEEDS_PUBLISH = true;
/** Where "Who sees what" lives: under the room's Access tab (true) or as its own room tab (false). */
export const WHO_SEES_WHAT_UNDER_ACCESS = true;
/** "Request this" goes to Questions; it also tells the branch's owner directly when this is true. */
export const REQUEST_NOTIFIES_OWNER = true;
/** The role permission that shows See through (Ram, 16 Nov; package I adds it). Team only: outsiders never see it. */
export const SEE_THROUGH_PERM = "files.see_through";
/** See through is staff-only and per session: it is never remembered between sessions while this is false. */
export const SEE_THROUGH_REMEMBERED = false;

// ---------------------------------------------------------------- the screens' shapes
/** A line of a file: a branch id, or null for main. */
export type LineId = string | null;
export type Who = { id: string; name: string };
export type Person = { id: string; name: string; email?: string; org_id?: string | null; org?: string | null; via?: "person" | "firm" | "group" };
export type Firm = { id: string; name: string; people?: number };

export type AudienceEntry = { id: string; kind: "person" | "firm" | "group"; account_id?: string | null; org_id?: string | null; group_id?: string | null; name: string; detail?: string; branch_id: LineId };

export type Follow = { on: boolean; asked: { by: Who; at: string; of: Who | null } | null; approved: { by: Who; at: string } | null; you_can_approve: boolean };

/** An edit to the document's text on a branch. Ram, 16 Nov: "No, history is enough": edits need no second person;
 *  each is a history entry like any other change, with Compare, Undo this change and Restore. */
export type Edit = { id: string; what: string; reason: string; requested: { at: string; by: Who } };

/** One state a branch's audience was or will be served (branch_state). */
export type BranchState = {
  id: string; seq: number; label: string; base_version: number;
  status: "draft" | "needs_approval" | "needs_update" | "live" | "superseded" | "discarded";
  build: "none" | "queued" | "building" | "ready" | "failed" | "held"; build_reason?: string | null;
  publishable: boolean; blockers: string[];
  carry?: { placed: number; moved: number; lost: number; ambiguous: number; rule_places?: number;
    marks: { layer: string; mark: string; kind?: string; status: string; method?: string; pages?: number[]; words?: string | null; layer_name?: string; reason?: string }[] } | null;
  created?: { at: string; by: Who | null }; published?: { at: string; by: Who | null } | null; superseded_at?: string | null;
  visits?: { name: string; visits: number }[];
};

export type Branch = {
  id: string; parent_id: string | null; name: string; reason?: string | null; depth: number; children: string[];
  base_version: number | null; behind: number;
  state: string; state_label: string; flags: string[]; can_update: boolean;
  people: Person[]; firms: Firm[]; entries: AudienceEntry[];
  counts: { marks: number; rules: number; edits: number; people: number };
  follow: Follow;
  frozen: { at: string; by: Who } | null; ends_at: string | null;
  live: BranchState | null; draft: BranchState | null;
};

export type FileBranches = {
  file_id: string; file_name: string; room_id: string; main_version: number;
  main: { people: Person[]; firms: Firm[] };
  branches: Branch[];                       // tree order
  held: { account_id: string; name: string; org?: string }[];
  can: { manage: boolean; approve: boolean; edits_on: boolean };
  approvers: Who[];
  me: string;                               // the signed-in account id
};

/** The panel's view of one branch. */
export type BranchDetail = Branch & { parent: Who | null; edits: Edit[] };

/** One entry of a branch's history (ASSUMED shape until BRANCH_API.md lists it). Each maps to layer events
 *  underneath (a layer added, switched off, published, an audience change), but the word layer is never shown. */
export type HistoryEntry = {
  id: string; at: string; by: Who | null;   // null: the follow-main job
  kind: "marks" | "unmarks" | "edit" | "approved" | "audience" | "restored" | "published" | "updated" | "follow" | "frozen" | "created" | "undone";
  text: string;                             // "redacted 3 items on page 3", "approved FY2024 note", "added Priya Shah to the audience"
  page?: number | null;
  name?: string | null;                     // "Name this version"
  live?: boolean;                           // the state the audience is served now ends at this entry
  draft?: boolean;                          // not shown to the audience yet
  state_id?: string | null;                 // the state the branch was at after this entry: preview opens it (3.12)
  rects?: PageRect[];                       // where this change sits, highlighted in the preview
  version?: number; note?: string | null;  // main's history: the version this entry made, and its upload note
  can_undo: boolean; can_restore: boolean;
  edit?: string | null;                     // an edit's id: the entry offers Compare
};
/** Marks on a page coloured by who made them ("Show changes"). */
export type Change = { by: Who; tone: number; rects: PageRect[] };

/** A hidden piece of text for See through. */
export type SeeMark = PageRect & { words: string | null; by: string | null; at: string | null };
export type Rect = { x: number; y: number; w: number; h: number };
export type PageRect = Rect & { page: number };

export type CarryMark = { id: string; layer: string; words: string; layer_name: string; page: number; rects?: Rect[]; was_rects?: Rect[] };
export type CarryReport = { from_version: number; to_version: number; lost: CarryMark[]; moved: CarryMark[]; same: CarryMark[]; placed: CarryMark[];
  rules?: { found: number; was?: number }; children: string[] };

export type CompareColumn = { title: string; sub: string; text: string; ins?: [number, number][] };
export type EditCompare = { title: string; sub: string; columns: CompareColumn[]; moved: boolean; new_version?: number };

export type GridCell = { kind: "main" | "branch" | "none" | "preparing" | "held"; label: string; branch_id: string | null; extra: number;
  people: { account_id: string; name: string; line: { id: string | null; name: string } | null }[] };
export type Grid = { columns: { id: string; name: string; people?: number }[]; rows: { file_id: string; name: string; folder_id?: string; cells: GridCell[] }[] };

export type Lines = {
  people: { account_id: string; name: string; email?: string; org_id?: string | null; org_name?: string | null; line: { id: string | null; name: string };
    via: "person" | "firm" | "group" | null; set_apart: boolean; held: boolean }[];
  firms: { org_id: string; name: string; line: { id: string | null; name: string } | null; mixed: boolean; people: number }[];
  entries: AudienceEntry[];
};

// ---------------------------------------------------------------- server shapes to screen shapes
const who = (x: any): Who | null => x ? { id: x.id, name: x.name } : null;
const rect = (b: number[]): PageRect => ({ page: b[0], x: b[1], y: b[2], w: b[3], h: b[4] });
const person = (p: any): Person => ({ id: p.account_id || p.id, name: p.name, email: p.email, org_id: p.org_id, org: p.org_name ?? p.org ?? null, via: p.via });
const state = (s: any): BranchState | null => !s ? null : ({ ...s, label: s.label || `State ${s.seq}`, build: s.build || "none", publishable: !!s.publishable, blockers: s.blockers || [],
  visits: (s.visits || []).map((v: any) => ({ name: v.name, visits: v.visits })) });
const follow = (f: any): Follow => ({ on: !!f?.on, asked: f?.asked ? { by: who(f.asked.by)!, at: f.asked.at, of: who(f.asked.of) } : null,
  approved: f?.approved ? { by: who(f.approved.by)!, at: f.approved.at } : null, you_can_approve: !!f?.you_can_approve });
function branch(b: any): Branch {
  return { id: b.id, parent_id: b.parent_id, name: b.name, reason: b.reason, depth: b.depth || 1, children: b.children || [],
    base_version: b.base_version, behind: b.behind || 0, state: b.state || "up_to_date", state_label: b.state_label || "Up to date", flags: b.flags || [],
    can_update: !!b.can_update, people: (b.people || []).map(person), firms: (b.firms || []).map((f: any) => ({ id: f.org_id, name: f.name })),
    entries: b.audience || [], counts: { marks: b.counts?.marks || 0, rules: b.counts?.rules || 0, edits: b.counts?.edits || 0, people: b.counts?.people ?? (b.people || []).length },
    follow: follow(b.follow), frozen: b.frozen ? { at: b.frozen.at, by: who(b.frozen.by)! } : null, ends_at: b.ends_at, live: state(b.live), draft: state(b.draft) };
}
const edit = (e: any): Edit => ({ id: e.id, what: e.what ? `Edit, ${e.what}` : "Edit", reason: e.reason, requested: { at: e.requested.at, by: who(e.requested.by)! } });

/** The carry report from a draft state and where its marks land (2.4 and 2.5). */
function carryOf(s: any, marks: any, kids: string[], from: number): CarryReport {
  const at = new Map<string, any>((marks?.marks || []).map((m: any) => [`${m.layer_id}:${m.mark_id}`, m]));
  const one = (m: any): CarryMark => { const r = at.get(`${m.layer}:${m.mark}`);
    const boxes = (r?.boxes || []).map(rect), was = (r?.was || []).map(rect);
    return { id: m.mark, layer: m.layer, words: m.words || "Marked area", layer_name: m.reason || m.layer_name || "", page: (boxes[0] || was[0])?.page ?? m.pages?.[0] ?? 1,
      rects: boxes.map(({ page, ...b }: PageRect) => ({ ...b, page })) as any, was_rects: was as any }; };
  const ms = s?.carry?.marks || [];
  return { from_version: from, to_version: s.base_version,
    lost: ms.filter((m: any) => m.status === "lost" || m.status === "ambiguous").map(one),
    moved: ms.filter((m: any) => m.status !== "lost" && m.status !== "ambiguous" && m.method !== "same" && m.method !== "exact" && m.status !== "placed_by_hand").map(one),
    same: ms.filter((m: any) => m.status !== "lost" && m.status !== "ambiguous" && (m.method === "same" || m.method === "exact")).map(one),
    placed: ms.filter((m: any) => m.status === "placed_by_hand").map(one),
    rules: s?.carry?.rule_places != null ? { found: s.carry.rule_places } : undefined, children: kids };
}

// ---------------------------------------------------------------- the calls
const q = encodeURIComponent;
const wait = (ms: number) => new Promise(r => setTimeout(r, ms));
export const branchApi = {
  /** 2.1 The tree for one file. Staff only. */
  list: async (fileId: string, me = ""): Promise<FileBranches> => {
    const d = await api.get(`/files/${fileId}/branches`);
    return { file_id: d.file.id, file_name: d.file.name, room_id: d.file.room_id, main_version: d.main.version,
      main: { people: (d.main.people_list || []).map(person), firms: (d.main.firms || []).map((f: any) => ({ id: f.org_id, name: f.name })) },
      branches: (d.branches || []).map(branch), held: d.held || [],
      can: { manage: !!d.can?.manage, approve: !!d.can?.approve, edits_on: !!d.can?.edits_on },
      approvers: (d.approvers || []).map(who), me };
  },
  /** 2.2 One branch for the panel. */
  detail: async (b: string): Promise<BranchDetail> => { const d = await api.get(`/branches/${b}`); return { ...branch(d), parent: who(d.parent), edits: (d.edits || []).map(edit) }; },
  /** 3.1 New branch (from main, or inside a branch), with its audience. */
  create: (fileId: string, body: { name: string; starts_from: string | null; reason?: string | null; audience?: ({ account_id: string } | { org_id: string } | { group_id: string })[]; follow?: boolean; ask?: string | null }) =>
    api.post(`/files/${fileId}/branches`, body),
  rename: (b: string, name: string) => api.patch(`/branches/${b}`, { name }),
  remove: (b: string) => api.del(`/branches/${b}`),

  /** 2.6 and 3.3: who is on which line (Share "Sees"). */
  lines: (fileId: string): Promise<Lines> => api.get(`/files/${fileId}/lines`),
  place: (fileId: string, target: { account_id?: string; org_id?: string; group_id?: string }, line: LineId): Promise<Lines> => api.put(`/files/${fileId}/lines`, { ...target, line }),

  /** 3.7 Update: a draft on main's current version with the marks carried. Then the state is asked for again
   *  (2.4) until it is built, and where its marks land (2.5) makes the carry report. */
  update: async (b: string, kids: string[], from: number, still: () => boolean, onState: (s: BranchState, r: CarryReport | null) => void) => {
    let s = await api.post(`/branches/${b}/update`, {});
    for (let k = 0; k < 120 && still(); k++) {
      if (s.build !== "queued" && s.build !== "building") break;
      onState(state(s)!, null); await wait(1500); s = await api.get(`/branch-states/${s.id}`);
    }
    const marks = await api.get(`/branch-states/${s.id}/marks`).catch(() => null);
    onState(state(s)!, carryOf(s, marks, kids, from));
  },
  /** 3.8 Place a lost mark again on the words clicked, or drop it. Answers with the new draft. */
  resolve: async (stateId: string, m: CarryMark, how: { place: PageRect } | { drop: true }, kids: string[], from: number): Promise<{ s: BranchState; r: CarryReport }> => {
    const body = "drop" in how ? { layer_id: m.layer, mark_id: m.id, drop: true } : { layer_id: m.layer, mark_id: m.id, place: { page: how.place.page, box: [how.place.x, how.place.y, how.place.w, how.place.h] } };
    let s = await api.post(`/branch-states/${stateId}/resolve`, { marks: [body] });
    for (let k = 0; k < 60 && (s.build === "queued" || s.build === "building"); k++) { await wait(1200); s = await api.get(`/branch-states/${s.id}`); }
    const marks = await api.get(`/branch-states/${s.id}/marks`).catch(() => null);
    return { s: state(s)!, r: carryOf(s, marks, kids, from) };
  },
  draft: (b: string) => api.post(`/branches/${b}/draft`, {}),
  publish: (st: string) => api.post(`/branch-states/${st}/publish`),
  discard: (st: string) => api.post(`/branch-states/${st}/discard`),
  state: async (st: string) => state(await api.get(`/branch-states/${st}`))!,

  follow: (b: string, on: boolean, ask?: string | null) => api.put(`/branches/${b}/follow`, { on, ask: ask ?? null }),
  followApprove: (b: string) => api.post(`/branches/${b}/follow/approve`),
  followDecline: (b: string) => api.post(`/branches/${b}/follow/decline`),
  freeze: (b: string, on: boolean) => api.put(`/branches/${b}/freeze`, { on }),
  setEnd: (b: string, at: string | null) => api.put(`/branches/${b}/end`, { at }),

  /** ASSUMED (package N): the two- or three-way compare of an edit. No approve: Ram, 16 Nov, "history is enough". */
  compare: (e: string): Promise<EditCompare> => api.get(`/branch-edits/${e}/compare`),

  /** 2.3 States served (used for the visits under each published entry). */
  states: async (b: string): Promise<BranchState[]> => ((await api.get(`/branches/${b}/history`)).states || []).map(state),
  /** ASSUMED: the history timeline (Google Sheets style), newest first. */
  history: async (b: string): Promise<HistoryEntry[]> => ((await api.get(`/branches/${b}/timeline`)).entries || []).map((e: any) =>
    ({ ...e, rects: (e.rects || e.boxes || []).map((r: any) => Array.isArray(r) ? rect(r) : r) })),
  restore: (entry: string) => api.post(`/branch-entries/${entry}/restore`),
  nameVersion: (entry: string, name: string | null) => api.put(`/branch-entries/${entry}/name`, { name }),
  undo: (entry: string) => api.post(`/branch-entries/${entry}/undo`),
  /** Main's version history (Ram, 16 Nov: "Version history" in the branch menu), from the existing
   *  GET /files/{f}/versions, shaped as history entries so one panel draws both. A version's changed areas
   *  (`boxes`) and the restore call are ASSUMED until the versions API has them. */
  mainHistory: async (fileId: string, current: number): Promise<HistoryEntry[]> => (await api.get(`/files/${fileId}/versions`) as any[]).map(v => {
    const how = v.source === "redaction" ? `redacted, making v${v.version}` : v.source === "edit" ? `edited, making v${v.version}`
      : v.source === "restore" ? `restored v${v.restored_from ?? "an earlier version"} as v${v.version}` : `uploaded v${v.version}`;
    return { id: `v${v.version}`, version: v.version, at: v.created_at, by: v.by ? { id: v.by, name: v.by } : null, kind: v.source === "redaction" ? "marks" : v.source === "edit" ? "edit" : v.source === "restore" ? "restored" : "published",
      text: how, note: v.note || null, name: null, live: v.version === current, draft: false, can_undo: false, can_restore: v.version !== current,
      rects: (v.boxes || []).map((r: any) => Array.isArray(r) ? rect(r) : r) } as HistoryEntry;
  }),
  restoreVersion: (fileId: string, version: number) => api.post(`/files/${fileId}/versions/${version}/restore`),

  /** ASSUMED: each person's marks up to an entry, for "Show changes". */
  changes: async (b: string, entry?: string | null): Promise<Change[]> =>
    ((await api.get(`/branches/${b}/changes${entry ? `?entry=${q(entry)}` : ""}`)).people || []).map((p: any, k: number) => ({ by: who(p.by)!, tone: p.tone ?? k, rects: (p.boxes || []).map(rect) })),
  disclosure: (b: string) => `/api/branches/${b}/disclosure.pdf`,

  /** See through (team only, SEE_THROUGH_PERM): every hidden piece of text as an outlined box with its words,
   *  who redacted it and when. On a branch, 2.5 for a state; on main, its applied redactions. The words, who and
   *  when are ASSUMED fields until package I lists them; without them the box is drawn over main's own words. */
  seeThrough: async (fileId: string, stateId: string | null): Promise<SeeMark[]> => {
    const d = await api.get(stateId ? `/branch-states/${stateId}/marks` : `/files/${fileId}/see-through`);
    return (d.marks || []).filter((m: any) => !m.status || m.status === "placed").flatMap((m: any) => (m.boxes || []).map((b: number[], k: number) =>
      ({ ...rect(b), words: k === 0 ? m.words || null : null, by: m.by?.name || null, at: m.at || null })));
  },

  /** 3.12 View as: the staff member's own visit of a line's render (a state, or the branch as it was at a history
   *  entry, ASSUMED). 202 while it is built: asked again until it is ready. */
  viewAs: async (fileId: string, target: { branch_id: string; state_id?: string | null; entry_id?: string | null }, signal?: AbortSignal) => {
    // stops as soon as the panel that asked is closed (signal), not about 100 asks later
    for (let k = 0; ; k++) {
      if (signal?.aborted) return null;
      const r = await api.post(`/files/${fileId}/view-as`, { branch_id: target.branch_id, state_id: target.state_id || null, ...(target.entry_id ? { entry_id: target.entry_id } : {}) });
      if (r?.session_id || k > 100 || signal?.aborted) return signal?.aborted ? null : r;
      await wait(1200);
    }
  },

  /** 2.7 Who sees what. */
  grid: async (roomId: string, by: "firm" | "person", folder?: string | null): Promise<Grid> => {
    const d = await api.get(`/rooms/${roomId}/lines?by=${by}${folder ? `&folder=${q(folder)}` : ""}`);
    return { columns: d.columns || [], rows: (d.rows || []).map((r: any) => ({ ...r, cells: (r.cells || []).map((c: any) => ({ ...c, extra: c.extra || 0, people: c.people || [] })) })) };
  },
  gridExport: (roomId: string) => `/api/rooms/${roomId}/lines.xlsx`,

  /** ASSUMED (packages G and R): where the black boxes are on the recipient's own copy, and which they asked about. */
  hidden: async (fileId: string): Promise<{ boxes: (PageRect & { id: string })[]; asked: string[] }> => {
    const d = await api.get(`/files/${fileId}/hidden`);
    return { boxes: (d.boxes || []).map((b: any) => ({ id: b.id, ...rect(b.box) })), asked: d.asked || [] };
  },
  /** ASSUMED (package R): a recipient asks about one black box: it goes to Questions with the box attached. */
  requestThis: (fileId: string, box: PageRect & { id: string }, note: string) =>
    api.post(`/files/${fileId}/request-this`, { box_id: box.id, page: box.page, box: [box.x, box.y, box.w, box.h], note: note.trim() || null, notify_owner: REQUEST_NOTIFIES_OWNER }),
};

// ---------------------------------------------------------------- helpers shared by the screens
/** Branches in tree order with their depth, children right under their parent. */
export function treeOrder(bs: Branch[]): { b: Branch; depth: number; last: boolean }[] {
  const out: { b: Branch; depth: number; last: boolean }[] = [];
  const ids = new Set(bs.map(b => b.id));
  const kids = (p: string | null) => bs.filter(b => (b.parent_id && ids.has(b.parent_id) ? b.parent_id : null) === p);
  const walk = (p: string | null, d: number) => { const ks = kids(p); ks.forEach((b, i) => { out.push({ b, depth: d, last: i === ks.length - 1 }); walk(b.id, d + 1); }); };
  walk(null, 0);
  return out;
}

/** The audience as people see it: one firm's name when a whole firm is on the line, else the names. */
export function audienceName(b: Branch | undefined): string {
  if (!b || !b.people.length) return "Nobody yet";
  const orgs = [...new Set(b.people.map(p => p.org || ""))];
  if (orgs.length === 1 && orgs[0]) {
    const whole = b.entries.some(e => e.kind === "firm") && b.people.every(p => p.via !== "person");
    return whole ? orgs[0] : b.people.map(p => p.name).join(", ");
  }
  return orgs.filter(Boolean).length ? orgs.filter(Boolean).join(", ") : b.people.map(p => p.name).join(", ");
}
export const sees = (b: Branch) => `${audienceName(b)} ${b.people.length > 1 ? "see" : "sees"}`;

/** "On v3 · 3 marks · 1 rule · 1 edit": never the word layer (Ram, 16 Nov). */
export function branchMeta(b: Branch): string {
  const c = b.counts, parts = [b.base_version ? `On v${b.base_version}` : "Not published yet"];
  parts.push(`${c.marks} ${c.marks === 1 ? "mark" : "marks"}`);
  if (c.rules) parts.push(`${c.rules} ${c.rules === 1 ? "rule" : "rules"}`);
  if (c.edits) parts.push(`${c.edits} ${c.edits === 1 ? "edit" : "edits"}`);
  return parts.join(" · ");
}

/** Broadcast after any change, so every branch screen of the file reloads its tree. */
export const branchesChanged = (fileId: string) => window.dispatchEvent(new CustomEvent("vdr:branches", { detail: { fileId } }));
