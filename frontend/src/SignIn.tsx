import { FormEvent, useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import { usePhone } from "./ui";

const digits = (v: string) => v.replace(/\D/g, "").slice(0, 6);
/** The 6-digit code. Desktop: the one field it always was. Phone (docs/PHONE.md section 3): six boxes drawn
 *  over one real field (autocomplete one-time-code, numeric keypad), paste keeps only the digits, six
 *  digits submit on their own, and WebOTP fills it where the browser offers it (Android, SMS only). */
export function CodeField({ value, onChange, onComplete }: { value: string; onChange: (v: string) => void; onComplete: (v: string) => void }) {
  const phone = usePhone(), [on, setOn] = useState(true), done = useRef(onComplete); done.current = onComplete;
  const set = (raw: string) => { const c = digits(raw); onChange(c); if (phone && c.length === 6 && c !== value) done.current(c); };
  useEffect(() => {
    if (!phone || !("OTPCredential" in window)) return;
    const ac = new AbortController();
    (navigator.credentials as any).get({ otp: { transport: ["sms"] }, signal: ac.signal }).then((o: any) => { if (o?.code) set(o.code); }).catch(() => { /* not offered */ });
    return () => ac.abort();
  }, [phone]);   // eslint-disable-line
  const paste = (e: React.ClipboardEvent<HTMLInputElement>) => { const t = e.clipboardData.getData("text"); if (t) { e.preventDefault(); set(t); } };
  if (!phone) return <input className="inp mono" inputMode="numeric" autoComplete="one-time-code" autoFocus maxLength={6} placeholder="6 digit code" value={value}
    onChange={e => onChange(digits(e.target.value))} onPaste={paste} aria-label="6 digit code" style={{ letterSpacing: ".3em", fontSize: 16 }} />;
  return <div className={"otp" + (on ? " on" : "")}>
    <input type="text" inputMode="numeric" autoComplete="one-time-code" pattern="\d{6}" maxLength={6} autoFocus enterKeyHint="go" value={value} aria-label="6 digit code"
      onChange={e => set(e.target.value)} onPaste={paste} onFocus={() => setOn(true)} onBlur={() => setOn(false)} />
    {Array.from({ length: 6 }, (_, i) => <span key={i} aria-hidden="true" className={"otb" + (i === Math.min(value.length, 5) ? " cur" : "")}>{value[i] || ""}</span>)}
  </div>;
}
/** Phone: "Resend in 24 s", then a Resend button, 30 seconds after each code is sent. */
export function Resend({ sent, onResend, children }: { sent: number; onResend: () => void; children?: React.ReactNode }) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(t); }, []);
  const left = Math.max(0, 30 - Math.floor((now - sent) / 1000));
  return <div className="resend">{children}<span>{left ? `Resend in ${left} s` : <button type="button" className="link" onClick={onResend}>Resend the code</button>}</span></div>;
}

/** Sign in with an emailed code. Also shown over the app when a session ends, so your place is kept. */
export function SignIn({ onDone, note, email: known, page = false }: { onDone: () => void; note?: string; email?: string; page?: boolean }) {
  const [email, setEmail] = useState(known || "");
  const [code, setCode] = useState("");
  const [step, setStep] = useState<"email" | "code" | "paused">("email");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [dev, setDev] = useState("");
  const [sent, setSent] = useState(0);
  const phone = usePhone();

  async function start(e?: FormEvent) {
    e?.preventDefault();
    if (!/^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$/.test(email.trim())) { setErr("Enter your work email address."); return; }
    setBusy(true); setErr("");
    try { const r = await api.post("/auth/start", { email }); setDev(r.dev_code || ""); setCode(""); setStep("code"); setSent(Date.now()); }
    catch (x) { if (x instanceof ApiError && x.status === 423) setStep("paused"); else setErr(x instanceof ApiError && x.status !== 500 ? x.message : "Could not reach the server. Try again."); }
    setBusy(false);
  }
  async function verify(e?: FormEvent, typed?: string) {
    e?.preventDefault();
    const code6 = typed ?? code;
    if (code6.length !== 6) { setErr("The code has 6 digits."); return; }
    setBusy(true); setErr("");
    try { await api.post("/auth/verify", { email, code: code6 }); onDone(); }
    catch (x: any) { if (x instanceof ApiError && x.status === 423) setStep("paused"); else { setErr(x.message || "That code is wrong or has expired."); setCode(""); } }
    setBusy(false);
  }
  const back = () => { setStep("email"); setErr(""); setCode(""); };
  const body = step === "paused" ? <div className="paused" role="alert">
      <h1>Sign-in is paused</h1>
      <div className="mute">For your security, signing in from here is paused for now. Try again later, or ask your Surge contact to let you back in.</div>
      <button type="button" className="link" onClick={back}>Back to sign in</button>
    </div> : step === "email" ? <form onSubmit={start} noValidate>
      <h1>{note ? "Sign in again" : "Sign in"}</h1>
      <div className="mute">{note || "Surge data rooms are by invitation. Use the email address your invitation was sent to."}</div>
      <label className="fl" htmlFor="sgn-email">Work email</label>
      <input id="sgn-email" className="inp" type="email" autoFocus autoComplete="email" autoCapitalize="off" autoCorrect="off" spellCheck={false} enterKeyHint="go" placeholder="name@firm.com" value={email} onChange={e => setEmail(e.target.value)} />
      <button className="btn dark" disabled={busy}>{busy ? "Sending" : "Continue"}</button>
      <div className="err" role="alert">{err}</div>
    </form> : <form onSubmit={verify} noValidate>
      <h1>Check your email</h1>
      <div className="mute">If <b style={{ color: "var(--ink)" }}>{email}</b> has access, a code is on its way. It works for 10 minutes.</div>
      <label className="fl">Code</label>
      <CodeField value={code} onChange={setCode} onComplete={c => verify(undefined, c)} />
      <button className="btn dark" disabled={busy}>{busy ? "Checking" : "Sign in"}</button>
      <div className="err" role="alert">{err}</div>
      {phone ? <Resend key={sent} sent={sent} onResend={() => start()}><button type="button" className="link" onClick={back}>Use a different email</button></Resend>
        : <div className="sgn-links"><button type="button" className="link" onClick={() => start()} disabled={busy}>Send a new code</button><button type="button" className="link" onClick={back}>Use a different email</button></div>}
      {dev && <div className="note b devcode">Dev server: email is not connected yet, so your code is shown here: <b className="mono">{dev}</b></div>}
    </form>;
  // Signed out after a while: the card over the app, so the person's place is kept behind it.
  if (!page) return <div className="center"><div className="signwrap">
    <div className="brand"><img src="/surge-logo.svg" alt="Surge Private Equity" /><span className="prod">Data rooms</span></div>
    <div className="signin">{body}</div></div></div>;
  // The sign-in page (docs/DECISIONS.md, "Sign-in page look"): the photo on the left half, the form on the
  // right; under 900 px only the form. The photo is asked for after the form is on screen (SignInArt).
  return <div className="sgn">
    <SignInArt />
    <main className="sgn-side">
      <div className="sgn-form"><img className="sgn-logo" src="/surge-logo.svg" alt="Surge Private Equity" /><div className="signin flat">{body}</div></div>
      <footer className="sgn-foot"><p>No access? Ask the person who invited you.</p><small>Confidential. Use of this data room is subject to the terms in your invitation.</small></footer>
    </main>
  </div>;
}

/** The sign-in photo. Set PHOTO to the file name (in /signin/, a 1x and an @2x WebP) once one is chosen; with
 *  none the left half is the plain navy panel. Nothing is fetched until the page has loaded and the browser is
 *  idle, and never under 900 px, so the photo never slows sign-in; it fades in once it has arrived. */
const PHOTO = "team-glass-room";   // generated for Surge with ChatGPT, 23 Nov 2026 (Ram picked 4 of 5)
function SignInArt() {
  const [src, setSrc] = useState("");
  useEffect(() => {
    if (!PHOTO || matchMedia("(max-width:899px)").matches) return;
    let gone = false;
    const go = () => {
      const url = `/signin/${PHOTO}${(devicePixelRatio || 1) > 1.2 ? "@2x" : ""}.webp`;
      const img = new Image(); img.decoding = "async"; img.onload = () => { if (!gone) setSrc(url); }; img.src = url;
    };
    const later = () => ((window as any).requestIdleCallback || setTimeout)(go);
    if (document.readyState === "complete") later(); else addEventListener("load", later, { once: true });
    return () => { gone = true; removeEventListener("load", later); };
  }, []);
  return <div className="sgn-art" aria-hidden="true"><div className={"sgn-frame" + (PHOTO ? " photo" : "")}>
    {src && <div className="sgn-img" style={{ backgroundImage: `url("${src}")` }} />}
    <img className="sgn-mark" src="/surge-logo.svg" alt="" />
  </div></div>;
}
