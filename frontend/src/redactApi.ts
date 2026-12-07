// The Redact panel's typed client (Package H). Two servers: this package's own routes (backend/dataroom/
// redactmarks_api.py) and the branch API of Package I, as its contract says (~/Work/surge-dataroom-briefs/
// BRANCH_API.md, version 1, 16 Nov 2026). Only the parts the Redact panel uses are typed here; Package J has
// its own client for the branch menu, View as and the branch panel.
import { api } from "./api";

// ---------------------------------------------------------------- this package (redactmarks_api.py)
export type Rect = { x: number; y: number; w: number; h: number };
export type DrawnBox = Rect & { page: number };
/** One mark as the panel lists it: one selection, one Find hit, one accepted suggestion or one area. */
export type MarkGroup = { boxes: DrawnBox[]; reason: string; kind: "text" | "area" | "find" | "suggest" };
/** anchors.py's anchor, kept as the server made it. */
export type Anchor = { kind: "text" | "area" | "cells" | "rule"; v: number; page?: number; quote?: string; [k: string]: unknown };
/** A mark with its anchor: Package F's payload v1 mark, plus the quoted words for the list. */
export type AnchoredMark = { id: string; anchor: Anchor; boxes: [number, number, number, number, number][]; reason: string; words: string | null };
export type Check = { key: string; label: string; ok: boolean };
/** The section 5.4 report as the panel shows it. */
export type VerifyReport = {
  status: "ok" | "failed" | "checking" | "error";
  checks?: Check[];
  pages?: { page: number; ok: boolean; mode: "picture" | "native" | "wide" | "fallback" | null }[];
  failures?: string[];
  elsewhere?: { words: string | null; count: number }[];
  error?: string;
};
export type Layout = { text: string; chars: number[][] };

export const redactApi = {
  /** Boxes to anchors on a version (plan 5.1). Nothing is stored. */
  marks: (fileId: string, version: number, groups: MarkGroup[]): Promise<{ version: number; marks: AnchoredMark[]; ms: number }> =>
    api.post(`/files/${fileId}/redact/v/${version}/marks`, { groups }),
  text: (fileId: string, version: number, n: number): Promise<Layout> => api.get(`/files/${fileId}/redact/v/${version}/text/${n}`),
  find: (fileId: string, version: number, text: string): Promise<{ boxes: DrawnBox[]; pages: number[]; text: any }> =>
    api.post(`/files/${fileId}/redact/v/${version}/find`, { text }),
  /** The checks on a main version a redaction made. "checking" until done (the server answers 202). */
  verifyMain: (fileId: string, version: number): Promise<VerifyReport> => api.get(`/files/${fileId}/redact/verify/${version}`),
  verifyRendition: (fileId: string, rendition: string): Promise<VerifyReport> => api.get(`/files/${fileId}/renditions/${rendition}/verify`),
};

// ---------------------------------------------------------------- Package I (BRANCH_API.md)
export type Who = { id: string; name: string };
/** 1.4 State. */
export type BState = {
  id: string; seq: number; label: string;
  status: "draft" | "needs_approval" | "needs_update" | "live" | "superseded" | "discarded";
  base_version: number;
  build: "none" | "queued" | "building" | "ready" | "failed" | "held";
  build_reason: string | null; rendition_id: string | null;
  carry: { placed: number; moved: number; lost: number; ambiguous: number; marks: any[] } | null;
  publishable: boolean; blockers: string[];
};
/** 1.6 Layer. */
export type BLayer = {
  id: string; name: string; reason: string | null; kind: string; base_version: number; on: boolean; from: Who | null;
  marks: { id: string; kind: "text" | "area" | "rule" | "cells"; words: string | null; term: string | null; page: number | null; reason: string | null }[];
  rule_count: number; mark_count: number;
};
/** 1.1 Branch (the parts the panel reads). */
export type BBranch = {
  id: string; name: string; parent_id: string | null; depth: number; base_version: number | null; state: string; state_label: string;
  live: BState | null; draft: BState | null; people: { account_id: string; name: string; org_name: string | null }[];
  firms: { org_id: string; name: string }[];
};
/** 2.1 */
export type BFile = {
  file: { id: string; name: string; version: number };
  main: { version: number; people: number; firms: { org_id: string; name: string }[]; people_list: { account_id: string; name: string; org_name: string | null }[] };
  branches: BBranch[]; can: { manage: boolean; approve: boolean };
};
export type BMark = { anchor: Anchor; boxes: AnchoredMark["boxes"]; reason: string } | { page: number; box: [number, number, number, number]; reason: string };
export type Audience = { account_id: string } | { org_id: string } | { group_id: string };

export const branches = {
  list: (fileId: string): Promise<BFile> => api.get(`/files/${fileId}/branches`),
  get: (branchId: string): Promise<BBranch & { layers: BLayer[]; rules: { term: string; found: number | null; from: Who | null }[] }> => api.get(`/branches/${branchId}`),
  state: (stateId: string): Promise<BState> => api.get(`/branch-states/${stateId}`),
  /** 3.5 Save to a branch: one layer of the new marks, and a new draft. */
  addLayer: (branchId: string, body: { name: string; reason: string | null; marks: BMark[]; draft?: boolean }): Promise<{ layer: BLayer; draft: BState }> =>
    api.post(`/branches/${branchId}/layers`, { draft: true, ...body }),
  /** 3.1 New branch for chosen people, with its first layer. */
  create: (fileId: string, body: { name: string; starts_from: string | null; reason: string | null; audience: Audience[];
    layer: { name: string; reason: string | null; marks: BMark[] } | null }): Promise<{ branch: BBranch; draft: BState | null }> =>
    api.post(`/files/${fileId}/branches`, body),
  publish: (stateId: string): Promise<BState> => api.post(`/branch-states/${stateId}/publish`),
  /** 3.12 View as: the staff member's own visit of that line. A 202 answer has session_id null: being prepared. */
  viewAs: (fileId: string, branchId: string, stateId?: string | null): Promise<any> =>
    api.post(`/files/${fileId}/view-as`, { branch_id: branchId, state_id: stateId || null }),
  /** 2.6, for the people picker of "New branch for...". */
  lines: (fileId: string): Promise<{ people: { account_id: string; name: string; email: string; org_id: string | null; org_name: string | null; line: { id: string | null; name: string } }[];
    firms: { org_id: string; name: string; people: number; line: { id: string | null; name: string } | null }[] }> => api.get(`/files/${fileId}/lines`),
};

/** A layer's name the way the prototype names a save: "Added 16 Nov". */
export const layerName = () => "Added " + new Date().toLocaleDateString("en-GB", { day: "numeric", month: "short" });
