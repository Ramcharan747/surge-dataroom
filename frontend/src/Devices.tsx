import { FormEvent, useEffect, useState } from "react";
import { api, ApiError, onRecheck, forgetTabs } from "./api";
import { ActionBar, ActionSheet, ago, confirmBox, Empty, fmtDateTime, I, ListGroup, ListRow, Modal, Skel, useAct, useLoad, usePhone, useRowMenu } from "./ui";
import { CodeField } from "./SignIn";

// Package Z (docs/DECISIONS.md, "Sign-in and devices"): the signed-in devices of the person, Sign out on any of
// them and Sign out everywhere; the outside person's own Your account page; and the "Confirm it is you" code
// asked for before a risky action (the server answers 428, api.ts asks here and repeats the request).

export function browser(ua?: string) {
  if (!ua) return "Unknown browser";
  const b = /Edg\//.test(ua) ? "Edge" : /Firefox\//.test(ua) ? "Firefox" : /Chrome\//.test(ua) ? "Chrome" : /Safari\//.test(ua) ? "Safari" : /python|curl|httpx|testclient/i.test(ua) ? "Script or tool" : "Browser";
  const os = /iPhone/.test(ua) ? "iPhone" : /iPad/.test(ua) ? "iPad" : /Android/.test(ua) ? "Android" : /Mac OS X/.test(ua) ? "macOS" : /Windows/.test(ua) ? "Windows" : /Linux/.test(ua) ? "Linux" : "";
  return os ? `${b} on ${os}` : b;
}
/** Where: a place when the server has one (a GeoIP file), else the network address. */
const where = (s: any) => s.place || s.ip || "Unknown";

const everywhere = async (n: number) => {
  if (!(await confirmBox({ title: "Sign out everywhere?", ok: "Sign out everywhere", danger: true,
    message: `${n > 1 ? `All ${n} devices are` : "This device is"} signed out at once, this one too. You sign in again with a code sent to your email.` }))) return;
  try { await api.post("/account/sign-out-everywhere"); } catch { /* already signed out */ }
  forgetTabs(); location.hash = "#/"; location.reload();
};

function DeviceRow({ s, onEnd }: { s: any; onEnd: (s: any) => void }) {
  const name = browser(s.user_agent);
  const rm = useRowMenu([!s.current && { label: "Sign out this device", icon: "out", danger: true, run: () => onEnd(s) }], { label: name });
  return <tr tabIndex={0} {...rm.rowProps}>
    <td><span className="ell" style={{ display: "block", maxWidth: 300 }} title={s.user_agent}>{name}</span>{s.current && <span className="sub">This device</span>}</td>
    <td className="mute">{where(s)}</td><td className="mute">{fmtDateTime(s.created_at)}</td><td className="mute">{s.current ? "Now" : ago(s.last_seen_at)}</td>
    <td className="dev-act">{!s.current && rm.button}</td></tr>;
}

/** Desktop: the devices table with a row menu, and Sign out everywhere. `a` is the /account answer. */
export function DeviceTable({ a, reload }: { a: any; reload: () => void }) {
  const act = useAct();
  const end = async (s: any) => { if (await act(() => api.post(`/account/sessions/${s.id}/end`), `Signed out ${browser(s.user_agent)}.`)) reload(); };
  return <>
    <h3 className="set-sub">Signed-in devices <span className="cnt">{a.sessions.length}</span></h3>
    <div className="set-scroll"><table className="set-tbl dev-tbl">
      <thead><tr><th>Device</th><th>Place</th><th>Signed in</th><th>Last active</th><th aria-label="Actions" /></tr></thead>
      <tbody>{a.sessions.map((s: any) => <DeviceRow key={s.id} s={s} onEnd={end} />)}</tbody>
    </table></div>
    <div className="set-acts" style={{ marginTop: 14 }}>
      <button className="btn" onClick={() => everywhere(a.sessions.length)}><I n="out" />Sign out everywhere</button>
      <span className="faint" style={{ fontSize: 12 }}>Every device, this one too. You sign in again with a code sent to your email.</span>
    </div>
  </>;
}

/** Phone: the devices as rows; a tap on another device offers Sign out this device. */
export function PDevices({ a, reload, max = 0, onAll }: { a: any; reload: () => void; max?: number; onAll?: () => void }) {
  const act = useAct();
  const [pick, setPick] = useState<any>(null);
  const list = max ? a.sessions.slice(0, max) : a.sessions;
  return <>
    <ListGroup head="Signed-in devices">{list.map((s: any) => <ListRow key={s.id} icon="globe" title={browser(s.user_agent)} sub={`${where(s)}${s.current ? " · this device" : ""}`}
      value={s.current ? "Now" : ago(s.last_seen_at)} onClick={s.current ? undefined : () => setPick(s)} />)}
      {max > 0 && a.sessions.length > max && <ListRow title={`Show all ${a.sessions.length}`} chevron onClick={onAll} />}</ListGroup>
    <ListGroup foot="Every device, this one too, is signed out at once. You sign in again with a code sent to your email.">
      <ListRow title="Sign out everywhere" danger onClick={() => everywhere(a.sessions.length)} /></ListGroup>
    {pick && <ActionSheet title={browser(pick.user_agent)} onClose={() => setPick(null)} items={[{ label: "Sign out this device", danger: true,
      fn: async () => { if (await act(() => api.post(`/account/sessions/${pick.id}/end`), `Signed out ${browser(pick.user_agent)}.`)) reload(); } }]} />}
  </>;
}

/** Desktop, outside people: Your account (from the menu under their name). */
export function AccountPage() {
  const a = useLoad<any>(() => api.get("/account"), [], "/account");
  return <div className="pagew acctw">
    <ActionBar title="Your account" />
    <div className="set-col">
      {a.error ? <Empty title="Your account could not be loaded">{a.error}</Empty> : !a.data ? <Skel kind="line" n={4} /> : <>
        <div className="srow"><div className="sl"><b>Name</b></div><div className="sc"><span className="set-ro">{a.data.name}</span></div></div>
        <div className="srow"><div className="sl"><b>Email</b></div><div className="sc"><span className="set-ro">{a.data.email}</span></div></div>
        <DeviceTable a={a.data} reload={a.reload} />
      </>}
    </div>
  </div>;
}

/** The "Confirm it is you" code, for any request the server answered with 428. Mounted once in the app. */
export function Recheck() {
  const [ask, setAsk] = useState<{ done: (ok: boolean) => void } | null>(null);
  const [email, setEmail] = useState(""), [code, setCode] = useState(""), [err, setErr] = useState(""), [busy, setBusy] = useState(false), [dev, setDev] = useState("");
  const phone = usePhone();
  const send = async () => {
    setErr("");
    try { const r = await api.post("/auth/recheck/start"); setEmail(r.email); setDev(r.dev_code || ""); }
    catch (e: any) { setErr(e.message || "The code could not be sent. Try again."); }
  };
  useEffect(() => onRecheck(done => { setCode(""); setErr(""); setAsk({ done }); }), []);
  useEffect(() => { if (ask) send(); }, [ask]);   // eslint-disable-line
  if (!ask) return null;
  const close = (ok: boolean) => { ask.done(ok); setAsk(null); };
  const confirm = async (e?: FormEvent, typed?: string) => {
    e?.preventDefault();
    const c = typed ?? code;
    if (c.length !== 6) { setErr("The code has 6 digits."); return; }
    setBusy(true); setErr("");
    try { await api.post("/auth/recheck/verify", { code: c }); close(true); }
    catch (x: any) { if (x instanceof ApiError && x.status === 423) { close(false); location.reload(); return; } setErr(x.message || "That code is wrong or has expired."); setCode(""); }
    setBusy(false);
  };
  return <Modal title="Confirm it is you" onClose={() => close(false)} alert={false} footer={<>
    <button type="button" className="link" onClick={send}>Send a new code</button><span className="grow" />
    {!phone && <button className="btn" onClick={() => close(false)}>Cancel</button>}
    <button className="btn dark" disabled={busy} onClick={() => confirm()}>{busy ? "Checking" : "Confirm"}</button></>}>
    <form onSubmit={confirm} className="recheck">
      <p className="mute" style={{ margin: "0 0 12px" }}>This change needs a fresh code. {email ? <>We sent one to <b style={{ color: "var(--ink)" }}>{email}</b>.</> : "We are sending one to your email."} It works for 10 minutes.</p>
      <CodeField value={code} onChange={setCode} onComplete={c => confirm(undefined, c)} />
      <div className="err" role="alert">{err}</div>
      {dev && <div className="note b devcode">Dev server: your code is <b className="mono">{dev}</b></div>}
    </form>
  </Modal>;
}

/** Phone, outside people: their devices on the Account screen. */
export function MyDevices() {
  const a = useLoad<any>(() => api.get("/account"), [], "/account");
  return a.data ? <PDevices a={a.data} reload={a.reload} /> : null;
}
