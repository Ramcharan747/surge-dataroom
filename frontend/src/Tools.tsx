// The viewer toolbar's Tools menu (Ram, 16 Nov). Package J builds it, package H mounts it in Viewer.tsx through
// viewerslots.tsx: <ToolsMenu items={...} />. Redact, Compare versions and Who has read it sit in one menu, each
// with the shortcut that works with the menu closed (H binds them). Edit, Share and Download stay as buttons and
// Comments stays an icon with its count; View as never changes this toolbar, only the line under it.
//
// "See through redactions" is added here for team members whose role holds that permission (Ram, 16 Nov), in the
// normal viewer and in View as. Its state lives in the viewer's branch hook (ViewAs.tsx), which publishes it
// through seeThrough below, so Viewer.tsx needs no change for it. Shift+S toggles it.
import { ReactNode, useEffect, useState } from "react";
import { I, MenuButton, MenuItem } from "./ui";

export type ToolItem = { key: string; label: string; icon: string; shortcut: string; on?: boolean; count?: number; onSelect: () => void; onWarm?: () => void };
export type ToolsMenuProps = { items: ToolItem[]; label?: string };

// ---------------------------------------------------------------- See through, shared with the branch hook
type See = { allowed: boolean; on: boolean; locked: boolean; toggle: () => void };
let see: See = { allowed: false, on: false, locked: false, toggle: () => {} };
const subs = new Set<() => void>();
export const seeThrough = {
  set(s: See) { if (s.allowed === see.allowed && s.on === see.on && s.locked === see.locked && s.toggle === see.toggle) return; see = s; subs.forEach(f => f()); },
  get: () => see,
  use(): See { const [, n] = useState(0); useEffect(() => { const f = () => n(x => x + 1); subs.add(f); return () => { subs.delete(f); }; }, []); return see; },
};

export function ToolsMenu({ items, label = "Tools" }: ToolsMenuProps): ReactNode {
  const s = seeThrough.use();
  const all: MenuItem[] = items.map(i => ({ label: i.label + (i.count ? ` · ${i.count}` : ""), icon: i.icon, hint: i.shortcut, check: i.on ? true : undefined, warm: i.onWarm, fn: i.onSelect }) as MenuItem);
  if (s.allowed) all.push("-" as any, { label: "See through redactions", icon: "eye", hint: "⇧S", check: s.on ? true : undefined,
    off: s.locked, sub: s.locked ? "Always on while redacting" : undefined, fn: s.toggle } as MenuItem);
  const on = items.some(i => i.on) || s.on;
  return <MenuButton className={"btn sm tools" + (on ? " on" : "")} label={label} title="Redact, compare versions, who has read it" items={all}>
    <span className="lb">{label}</span><I n="down" s /></MenuButton>;
}
export default ToolsMenu;
