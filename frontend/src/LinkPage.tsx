import { FormEvent, useEffect, useState } from "react";
import { api, ApiError } from "./api";
import { CodeField, Resend } from "./SignIn";
import { usePhone } from "./ui";

/** Coming through a share link (#/l/{token}): email, emailed code, the room's terms, then straight to
 *  the file or folder. Nothing about the file, folder or room is shown before sign-in, and every way a
 *  link can fail ends on the same message (db/migrations/019_share_links.sql). */
export type LinkTarget = { room_id: string; file_id: string | null; folder_id: string | null };
type Step = "checking" | "gone" | "busy" | "email" | "code" | "continue" | "staff" | "terms";
const GONE = "This link is not available";
const terms = (text?: string) => (text || "").split("\n").map(t => t.trim()).filter(Boolean);

export function LinkPage({ token, onDone }: { token: string; onDone: (t: LinkTarget) => void }) {
  const [step, setStep] = useState<Step>("checking");
  const [who, setWho] = useState<string>("");
  const [email, setEmail] = useState(""), [code, setCode] = useState(""), [dev, setDev] = useState("");
  const [err, setErr] = useState(""), [busy, setBusy] = useState(false);
  const [target, setTarget] = useState<LinkTarget | null>(null);
  const [inv, setInv] = useState<any>(null), [me, setMe] = useState<any>(null), [agree, setAgree] = useState(false);
  const [why, setWhy] = useState("");
  const [sent, setSent] = useState(0);
  const phone = usePhone();

  useEffect(() => { document.getElementById("boot")?.remove(); }, []);
  const fail = (e: any) => {
    if (e instanceof ApiError && (e.status === 429 || e.status === 423)) { setWhy(e.message); setStep("gone"); return; }   // 423: sign-in paused (Package Z)
    if (e instanceof ApiError && e.status === 404) { setWhy(""); setStep("gone"); return; }
    setErr(e?.message || "Could not reach the server. Try again.");
  };
  useEffect(() => {
    api.get(`/l/${encodeURIComponent(token)}`).then(r => {
      if (r.signed_in?.staff) { setWho(r.signed_in.email); setStep("staff"); }
      else if (r.signed_in) { setWho(r.signed_in.email); setStep("continue"); }
      else setStep("email");
    }).catch(fail);
  }, [token]);   // eslint-disable-line

  // After sign-in: the room's terms if this person has not accepted them yet, then the item.
  const arrived = async (t: LinkTarget & { invitation?: any }) => {
    setTarget(t);
    const i = t.invitation;                  // this room's invitation, if not yet accepted
    if (i && i.requires_terms && terms(i.terms).length) { setMe(await api.get("/me")); setInv(i); setStep("terms"); return; }
    if (i) await api.post(`/groups/${i.group_id}/accept-terms`);       // a group that asks for no terms
    onDone(t);
  };
  async function start(e?: FormEvent) {
    e?.preventDefault();
    if (!/^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$/.test(email.trim())) { setErr("Enter your work email address."); return; }
    setBusy(true); setErr("");
    try { const r = await api.post(`/l/${token}/start`, { email: email.trim() }); setDev(r.dev_code || ""); setCode(""); setStep("code"); setSent(Date.now()); }
    catch (x) { fail(x); }
    setBusy(false);
  }
  async function verify(e?: FormEvent, typed?: string) {
    e?.preventDefault();
    const code6 = typed ?? code;
    if (code6.length !== 6) { setErr("The code has 6 digits."); return; }
    setBusy(true); setErr("");
    try { await arrived(await api.post(`/l/${token}/verify`, { email: email.trim(), code: code6 })); }
    catch (x) { fail(x); }
    setBusy(false);
  }
  async function claim() {
    setBusy(true); setErr("");
    try { await arrived(await api.post(`/l/${token}/claim`)); }
    catch (x) { fail(x); }
    setBusy(false);
  }
  async function other() {
    try { await api.post("/auth/signout"); } catch { /* already gone */ }
    setEmail(""); setErr(""); setStep("email");
  }
  async function accept() {
    if (!agree || !inv || !target) return;
    setBusy(true); setErr("");
    try { await api.post(`/groups/${inv.group_id}/accept-terms`); onDone(target); }
    catch (x) { fail(x); setBusy(false); }
  }

  const body = step === "checking" ? <div className="lkp-wait" aria-busy="true" />
    : step === "gone" ? <div className="lkp-in">
      <h1>{GONE}</h1>
      <div className="mute">{why || "Ask the person who sent it for a new one."}</div>
    </div>
    : step === "staff" ? <div className="lkp-in">
      <h1>You are signed in as Surge staff</h1>
      <div className="mute">Links are for people outside Surge. Open this one in a private window to see what they see.</div>
      <button className="btn" onClick={() => { location.hash = "#/"; }}>Go to Rooms</button>
    </div>
    : step === "continue" ? <div className="lkp-in">
      <h1>Surge shared a link with you</h1>
      <div className="mute">You are signed in as <b className="ink">{who}</b>.</div>
      <button className="btn dark" disabled={busy} onClick={claim}>{busy ? "Opening" : "Continue"}</button>
      <div className="err" role="alert">{err}</div>
      <button type="button" className="link" onClick={other}>Use a different email</button>
    </div>
    : step === "email" ? <form className="lkp-in" onSubmit={start}>
      <h1>Surge shared a link with you</h1>
      <div className="mute">Enter your work email and we will send you a 6-digit code.</div>
      <input className="inp" type="email" autoFocus autoComplete="email" autoCapitalize="off" autoCorrect="off" spellCheck={false} enterKeyHint="go" placeholder="name@firm.com" value={email} onChange={e => setEmail(e.target.value)} aria-label="Email" />
      <button className="btn dark" disabled={busy}>{busy ? "Sending" : "Send me a code"}</button>
      <div className="err" role="alert">{err}</div>
    </form>
    : step === "code" ? <form className="lkp-in" onSubmit={verify}>
      <h1>Enter your code</h1>
      <div className="mute">We sent a 6-digit code to <b className="ink">{email.trim()}</b>. It works for 10 minutes.</div>
      <CodeField value={code} onChange={setCode} onComplete={c => verify(undefined, c)} />
      <button className="btn dark" disabled={busy}>{busy ? "Checking" : "Continue"}</button>
      <div className="err" role="alert">{err}</div>
      {phone ? <Resend key={sent} sent={sent} onResend={() => start()}><button type="button" className="link" onClick={() => { setStep("email"); setErr(""); }}>Use a different email</button></Resend>
        : <button type="button" className="link" onClick={() => { setStep("email"); setErr(""); }}>Use a different email</button>}
      {dev && <div className="note b devcode">Dev server: email is not connected yet, so your code is shown here: <b className="mono">{dev}</b></div>}
    </form>
    : <div className="lkp-in lkp-terms">
      <h1>Before you open it</h1>
      <div className="mute">{inv?.room_name}: you are signing in as {me?.account?.name}, {me?.account?.email}.</div>
      <ol className="terms">{terms(inv?.terms).map((t, k) => <li key={k}>{t}</li>)}</ol>
      <label className="lkp-agree"><input type="checkbox" checked={agree} onChange={e => setAgree(e.target.checked)} />
        <span>I accept these terms on behalf of {me?.account?.org}</span></label>
      <button className="btn dark" disabled={!agree || busy} onClick={accept}>{busy ? "Opening" : "Accept and open"}</button>
      <div className="err" role="alert">{err}</div>
    </div>;

  return <div className="center"><div className={"signwrap" + (step === "terms" ? " wide" : "")}>
    <div className="brand"><img src="/surge-logo.svg" alt="Surge Private Equity" /><span className="prod">Data rooms</span></div>
    <div className="signin lkp"><div key={step} className="lkp-step">{body}</div></div>
  </div></div>;
}
