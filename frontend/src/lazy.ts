import { lazy } from "react";
/* Pages that load when first needed, so the first screen on a phone (Rooms, Home, sign-in) downloads only
   what it draws (docs/PHONE.md section 14). Rooms prefetch their code when the browser is idle. */
export const loadRoom = () => import("./Room");
export const Room = lazy(() => loadRoom().then(m => ({ default: m.Room })));
export const Viewer = lazy(() => import("./Viewer").then(m => ({ default: m.Viewer })));
export const Editor = lazy(() => import("./Editor").then(m => ({ default: m.Editor })));
export const Compare = lazy(() => import("./Compare").then(m => ({ default: m.Compare })));
export const Trace = lazy(() => import("./Trace").then(m => ({ default: m.Trace })));
export const SettingsPage = lazy(() => import("./Settings").then(m => ({ default: m.SettingsPage })));
export const TimeZoneSelect = lazy(() => import("./Settings").then(m => ({ default: m.TimeZoneSelect })));
export const zoneToast = (z: string) => import("./Settings").then(m => m.zoneToast(z));
/** Fetch the room code while nothing else is happening, so opening a room never waits for it. */
export function prefetchRooms() {
  const idle = (window as any).requestIdleCallback || ((f: () => void) => setTimeout(f, 1500));
  idle(() => { loadRoom().catch(() => {}); });
}
export const SettingsSection = lazy(() => import("./Settings").then(m => ({ default: m.SettingsSection })));
