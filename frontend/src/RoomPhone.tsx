// Small phone pieces for the room area (Overview, People, Access, Activity, room and app Settings).
// Phone stopgap, 14 Nov 2026: only phone screens draw these; the desktop never does.
import { ReactNode, useEffect, useState } from "react";
import { fmtDate, fmtDateTime, isoDay, ListRow, PushPage, useToast } from "./ui";

/** An iOS switch. Shows the new value at once; goes back if the change was refused (onChange returned nothing). */
export function Switch({ on, onChange, label, disabled }: { on: boolean; onChange: (v: boolean) => any; label: string; disabled?: boolean }) {
  const [p, setP] = useState<boolean | null>(null);
  useEffect(() => { setP(null); }, [on]);
  const v = p ?? on;
  return <button type="button" role="switch" aria-checked={v} aria-label={label} disabled={disabled} className={"tgl" + (v ? " on" : "")}
    onClick={async e => { e.stopPropagation(); const n = !v; setP(n); const r = await onChange(n); if (!r) setP(null); }}><i /></button>;
}

/** A row with a switch at the right (the iOS Settings pattern). */
export const SwitchRow = ({ title, sub, on, onChange, disabled, icon }: { title: ReactNode; sub?: ReactNode; on: boolean; onChange: (v: boolean) => any; disabled?: boolean; icon?: string }) =>
  <ListRow icon={icon} title={title} sub={sub} className="swr"><Switch on={on} onChange={onChange} disabled={disabled} label={typeof title === "string" ? title : "Switch"} /></ListRow>;

/** A pushed page on the grey of an inset list (a settings page, a person, a firm). */
export const GPage = ({ title, back, onBack, actions, children, className, large, sub }: { title: string; back: string; onBack: () => void; actions?: ReactNode; children: ReactNode; className?: string; large?: boolean; sub?: ReactNode }) =>
  <PushPage title={title} back={{ label: back }} onBack={onBack} actions={actions} large={large} sub={sub} className={"pgrp" + (className ? " " + className : "")}><div className="pgb">{children}</div></PushPage>;

/** A row holding a field (a name, a number, a date): the label on the left, the field filling the rest. */
export const FieldRow = ({ label, children, sub, className }: { label: ReactNode; children: ReactNode; sub?: ReactNode; className?: string }) =>
  <div className={"lrow pfr" + (sub ? " two" : "") + (className ? " " + className : "")}><span className="lrt"><span className="lrtt">{label}</span>{sub && <span className="lrs">{sub}</span>}</span>{children}</div>;

/** A date as an iOS Settings value row ("Access ends   15 Jan 2027 >"): the native date picker sits
 *  invisibly over the row, so a tap opens the system wheel on the phone. */
export const DateRow = ({ label, value, sub, disabled, onPick, aria }: { label: ReactNode; value: string; sub?: ReactNode; disabled?: boolean; onPick: (v: string) => void; aria: string }) =>
  <ListRow title={label} sub={sub} value={value ? fmtDate(value + "T12:00:00") : "Not set"} chevron={!disabled} className="pdrow">
    {!disabled && <input type="date" className="pdov" aria-label={aria} value={value}
      onClick={e => { try { (e.currentTarget as any).showPicker?.(); } catch { /* not allowed here */ } }}
      onChange={e => e.target.value && onPick(e.target.value)} />}
  </ListRow>;

/** The day heading of a feed: Today, Yesterday, 12 Nov (with the year when it is not this one). */
export function dayLabel(iso: string) {
  const d = isoDay(iso), today = isoDay(new Date().toISOString()), yest = isoDay(new Date(Date.now() - 864e5).toISOString());
  if (d === today) return "Today";
  if (d === yest) return "Yesterday";
  const full = fmtDate(iso), y = String(new Date().getFullYear());
  return full.endsWith(" " + y) ? full.slice(0, -5) : full;
}
/** Group rows by day, keeping their order. */
export function byDay<T>(rows: T[], at: (r: T) => string): [string, T[]][] {
  const out: [string, T[]][] = [];
  for (const r of rows) { const k = dayLabel(at(r)); const last = out[out.length - 1]; if (last && last[0] === k) last[1].push(r); else out.push([k, [r]]); }
  return out;
}
/** A time of day, 17:58, in the person's zone (the part of fmtDateTime after the date). */
export const clock = (iso: string) => fmtDateTime(iso).split(", ").pop() || "";

/** A whole number in a row, with its unit: saves on leaving the field or Return; out of range is refused with a toast. */
export function NumInput({ value, min, max, unit, disabled, onSave, label }: { value: number; min: number; max: number; unit?: string; disabled?: boolean; onSave: (n: number) => Promise<any>; label: string }) {
  const [v, setV] = useState(String(value)), toast = useToast();
  useEffect(() => { setV(String(value)); }, [value]);
  const commit = async () => {
    const t = v.trim(), n = Number(t);
    if (t === String(value)) return;
    if (!Number.isInteger(n) || n < min || n > max) { toast(`Enter a whole number from ${min} to ${max}.`, { bad: true }); setV(String(value)); return; }
    if (!(await onSave(n))) setV(String(value));
  };
  return <span className="pnum"><input inputMode="numeric" aria-label={label} value={v} disabled={disabled} onChange={e => setV(e.target.value)} onBlur={commit}
    onKeyDown={e => { if (e.key === "Enter") (e.target as HTMLInputElement).blur(); }} />{unit && <span className="pnu">{unit}</span>}</span>;
}
