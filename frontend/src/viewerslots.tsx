/// <reference types="vite/client" />
// Where Package J's viewer pieces plug into Viewer.tsx (Package H owns Viewer.tsx; J writes new files only).
//
// Viewer.tsx mounts, and nothing else of J's is edited there:
//   const br = useBranchViewer({ doc, me, enabled, redacting, onShare, onNewBranch })      (ViewAs.tsx)
//   {br.control} after the file name; {br.line} under the bar; {br.side} as the side panel; {br.overlay(n)} on each page;
//   {br.dialogs}; br.footer in the footer. The visit is opened as br.openBody asks: a line with POST /files/{id}/view-as
//   (BRANCH_API.md 3.12), Main's earlier version {as_version: n} with POST /files/{id}/open {version: n}.
//   <ToolsMenu items={...} /> in the toolbar (Tools.tsx): Redact, Compare, Reading, each with its shortcut.
//
// J's files are found by name at build time (import.meta.glob), so Viewer.tsx builds before they exist and
// picks them up the moment they land, with no edit here or in Viewer.tsx. Until then the stand-ins below
// keep the viewer exactly as it is: no branch control, and the Tools menu drawn with the app's MenuButton.
import { ReactNode } from "react";
import { I, MenuButton } from "./ui";

export type LineId = string | null;

/** What J's useBranchViewer returns (ViewAs.tsx). */
export type BranchViewer = {
  files: any | null;                          // GET /api/files/{id}/branches, J's shape
  current: LineId; setCurrent: (l: LineId) => void;
  openBody: { as_branch: string; as_state?: string; as_version?: number } | undefined;   // as_version: Main's earlier version
  openKey: string;
  control: ReactNode; line: ReactNode; side: ReactNode | null; dialogs: ReactNode;
  overlay: (n: number) => ReactNode;
  footer: string | null;
};
export type BranchViewerArgs = {
  doc: { id: string; roomId: string; name: string }; me: any; enabled: boolean; redacting?: boolean;
  onShare?: () => void; onNewBranch?: (from: LineId) => void; initialLine?: LineId;
};

/** One item of the toolbar's Tools menu (Ram, 16 Nov: Redact, Compare and Reading in one menu, each with its shortcut). */
export type ToolItem = { key: string; label: string; icon: string; shortcut: string; on?: boolean; count?: number;
  onSelect: () => void; onWarm?: () => void };
export type ToolsMenuProps = { items: ToolItem[]; label?: string };

const mods = import.meta.glob(["./ViewAs.tsx", "./Tools.tsx"], { eager: true }) as Record<string, any>;

const NONE: BranchViewer = { files: null, current: null, setCurrent: () => {}, openBody: undefined, openKey: "main",
  control: null, line: null, side: null, dialogs: null, overlay: () => null, footer: null };
function noBranches(_: BranchViewerArgs): BranchViewer { return NONE; }

/** J's hook, or one that gives empty slots. Chosen once when the module loads, so hook order never changes. */
export const useBranchViewer: (a: BranchViewerArgs) => BranchViewer = mods["./ViewAs.tsx"]?.useBranchViewer || noBranches;

/** The stand-in Tools menu: the app's own menu, each item with its shortcut on the right. */
function PlainTools({ items, label = "Tools" }: ToolsMenuProps) {
  if (!items.length) return null;                       // J's menu draws See through even with no items; this one has nothing
  const on = items.some(i => i.on), n = items.reduce((s, i) => s + (i.count || 0), 0);
  return <MenuButton className={"btn sm tools" + (on ? " on" : "")} label={label} title="Redact, compare versions, who has read it"
    items={items.map(i => ({ label: i.label, icon: i.icon, hint: i.shortcut, check: i.on ? true : undefined, warm: i.onWarm, fn: i.onSelect }))}>
    <I n="more" /><span className="lb">{label}</span>{n > 0 && <span className="n" style={{ fontSize: 11 }}>{n}</span>}<I n="down" s /></MenuButton>;
}
export const ToolsMenu: (p: ToolsMenuProps) => ReactNode = mods["./Tools.tsx"]?.ToolsMenu || mods["./Tools.tsx"]?.default || PlainTools;
