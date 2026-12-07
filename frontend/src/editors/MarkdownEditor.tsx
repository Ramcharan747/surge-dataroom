// Markdown with a rich editor (TipTap). The file stays Markdown: what is saved is Markdown text,
// and the PDF readers see is made from it on the server. Colour and size have no Markdown syntax,
// so they are kept as small <span style> tags, which Markdown allows and the server keeps.
import { Markdown } from "@tiptap/markdown";
import { Color, FontSize, TextStyle } from "@tiptap/extension-text-style";
import { EditorContent, useEditor, useEditorState } from "@tiptap/react";
import StarterKit from "@tiptap/starter-kit";
import { Underline } from "@tiptap/extension-underline";
import { type ReactNode, useEffect, useRef, useState } from "react";
import type { EditorProps } from "../Editor";
import { EI } from "./icons";
import { loadSource, saveContent } from "./save";
import { CodeArea } from "./TextEditor";

const COLOURS: [string, string | null][] = [["Default", null], ["Navy", "#091b43"], ["Sky", "#00a3ff"], ["Slate", "#8f99b1"],
  ["Red", "#c4321c"], ["Green", "#1a7f4b"], ["Amber", "#b26a00"], ["Purple", "#6b3fa0"]];
const SIZES = ["12px", "14px", "16px", "20px", "24px", "32px"];

// TextStyle with a Markdown form: <span style="color: ...; font-size: ...">text</span>
// Underline is written as <u>, which every Markdown reader shows (TipTap's own "++" form is not standard Markdown).
const U = Underline.extend({ renderMarkdown(node: any, h: any) { return `<u>${h.renderChildren(node)}</u>`; } });

const StyledText = TextStyle.extend({
  renderMarkdown(node: any, h: any) {
    const a = node.attrs || {}, style = [a.color && `color: ${a.color}`, a.fontSize && `font-size: ${a.fontSize}`].filter(Boolean).join("; ");
    return style ? `<span style="${style}">${h.renderChildren(node)}</span>` : h.renderChildren(node);
  },
});

/** Markdown the formatted editor cannot carry through unchanged; such files open as Markdown text. */
const unsupported = (md: string) => /^\s*\|.*\|\s*$/m.test(md) ? "tables" : /<(?!\/?(span|u)\b)[a-z][^>]*>/i.test(md.replace(/```[\s\S]*?```/g, "")) ? "HTML" : null;

export default function MarkdownEditor({ fileId, register, onDirty }: EditorProps) {
  const [src, setSrc] = useState<string | null>(null);
  const [mode, setMode] = useState<"rich" | "source">("rich");
  const [why, setWhy] = useState<string | null>(null);
  const [error, setError] = useState("");
  const text = useRef("");            // the current Markdown, whichever view is in front
  const original = useRef("");
  useEffect(() => {
    loadSource(fileId).then(r => r.text()).then(t => {
      text.current = original.current = t; const u = unsupported(t); setWhy(u); if (u) setMode("source"); setSrc(t);
    }).catch(e => setError(e.message));
  }, [fileId]);
  useEffect(() => register({
    save: async (note, base) => {
      if (text.current === original.current) return null;
      const v = await saveContent(fileId, new Blob([text.current], { type: "text/markdown" }), note, base);
      original.current = text.current;
      return v;
    },
  }));
  const changed = (md: string) => { text.current = md; onDirty(md !== original.current); };
  if (error) return <div className="edload">{error}</div>;
  if (src === null) return <div className="edload"><span className="spin" /></div>;
  // Like the editing-mode menu at the right end of the Google Docs toolbar
  const view = <select className="inp sm edsel" aria-label="View" value={mode} onChange={e => setMode(e.target.value as "rich" | "source")}>
    <option value="rich" disabled={!!why}>Formatted</option><option value="source">Markdown</option></select>;
  return <div className="edmd">
    {mode === "rich" ? <Rich key="rich" initial={text.current} onChange={changed} view={view} />
      : <><div className="edtools" role="toolbar" aria-label="Markdown"><span className="grow" />
        <span title={why ? `This file has ${why}, which only the Markdown view keeps intact` : undefined}>{view}</span></div>
        <div className="edpage plain"><CodeArea key="src" md value={text.current} onChange={changed} /></div></>}
  </div>;
}

/** Google Docs toolbar order: undo and redo, style, size, bold, italic, underline, text colour, link, lists. */
function Rich({ initial, onChange, view }: { initial: string; onChange: (md: string) => void; view: ReactNode }) {
  const editor = useEditor({
    extensions: [StarterKit.configure({ link: { openOnClick: false, autolink: true }, underline: false }), U, StyledText, Color, FontSize,
      Markdown.configure({ indentation: { style: "space", size: 2 } })],
    content: initial, contentType: "markdown", autofocus: "start",
    onUpdate: ({ editor }) => onChange(editor.getMarkdown()),
  });
  const s = useEditorState({
    editor, selector: ({ editor: e }) => e ? {
      b: e.isActive("bold"), i: e.isActive("italic"), u: e.isActive("underline"),
      h: [1, 2, 3].find(l => e.isActive("heading", { level: l })) || 0, ul: e.isActive("bulletList"), ol: e.isActive("orderedList"),
      q: e.isActive("blockquote"), pre: e.isActive("codeBlock"), link: e.isActive("link"),
      color: e.getAttributes("textStyle").color || null, size: e.getAttributes("textStyle").fontSize || "",
      undo: e.can().undo(), redo: e.can().redo(),
    } : null,
  });
  const [linking, setLinking] = useState<string | null>(null);
  const [palette, setPalette] = useState(false);
  const pal = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (!palette) return;
    const close = (e: MouseEvent) => { if (!pal.current?.contains(e.target as Node)) setPalette(false); };
    document.addEventListener("mousedown", close); return () => document.removeEventListener("mousedown", close);
  }, [palette]);
  if (!editor || !s) return null;
  const c = () => editor.chain().focus();
  const T = ({ on, title, onClick, children, disabled }: any) =>
    <button className={"edtb " + (on ? "on" : "")} title={title} aria-label={title} aria-pressed={!!on} disabled={disabled}
      onMouseDown={e => e.preventDefault()} onClick={onClick}>{children}</button>;
  const setLink = () => {
    const url = (linking || "").trim();
    if (!url) c().extendMarkRange("link").unsetLink().run();
    else c().extendMarkRange("link").setLink({ href: /^(https?:|mailto:)/i.test(url) ? url : "https://" + url }).run();
    setLinking(null);
  };
  return <>
    <div className="edtools" role="toolbar" aria-label="Formatting">
      <T title="Undo" disabled={!s.undo} onClick={() => c().undo().run()}><EI n="undo" /></T>
      <T title="Redo" disabled={!s.redo} onClick={() => c().redo().run()}><EI n="redo" /></T>
      <span className="vsep" />
      <select className="inp sm edsel" aria-label="Styles" value={s.h}
        onChange={e => { const l = +e.target.value; l ? c().setHeading({ level: l as 1 | 2 | 3 }).run() : c().setParagraph().run(); }}>
        <option value={0}>Normal text</option><option value={1}>Heading 1</option><option value={2}>Heading 2</option><option value={3}>Heading 3</option>
      </select>
      <span className="vsep" />
      <select className="inp sm edsel" aria-label="Font size" value={s.size} onChange={e => e.target.value ? c().setFontSize(e.target.value).run() : c().unsetFontSize().run()}>
        <option value="">Size</option>{SIZES.map(x => <option key={x} value={x}>{parseInt(x)}</option>)}
      </select>
      <span className="vsep" />
      <T on={s.b} title="Bold (Ctrl+B)" onClick={() => c().toggleBold().run()}><b>B</b></T>
      <T on={s.i} title="Italic (Ctrl+I)" onClick={() => c().toggleItalic().run()}><i style={{ fontFamily: "Georgia, serif" }}>I</i></T>
      <T on={s.u} title="Underline (Ctrl+U)" onClick={() => c().toggleUnderline().run()}><u>U</u></T>
      <span className="edpal" ref={pal}>
        <T title="Text colour" on={palette} onClick={() => setPalette(p => !p)}><span className="edcol"><b>A</b><i style={{ background: s.color || "var(--ink)" }} /></span></T>
        {palette && <span className="edpalpop" role="group" aria-label="Text colour">
          {COLOURS.map(([n, v]) => <button key={n} className={"edsw " + ((s.color || null) === v ? "on" : "")} title={n} aria-label={n}
            style={{ background: v || "transparent" }} onMouseDown={e => e.preventDefault()}
            onClick={() => { (v ? c().setColor(v) : c().unsetColor()).run(); setPalette(false); }}>{!v && <span>A</span>}</button>)}
        </span>}
      </span>
      <span className="vsep" />
      <T on={s.link} title="Insert link (Ctrl+K)" onClick={() => setLinking(editor.getAttributes("link").href || "")}><EI n="link" /></T>
      {linking !== null && <span className="edlink"><input className="inp sm" autoFocus placeholder="Paste or type a link" value={linking} onChange={e => setLinking(e.target.value)}
        onKeyDown={e => { if (e.key === "Enter") setLink(); if (e.key === "Escape") setLinking(null); }} aria-label="Link" />
        <button className="btn sm" onClick={setLink}>{linking ? "Apply" : "Remove"}</button></span>}
      <span className="vsep" />
      <T on={s.ul} title="Bulleted list" onClick={() => c().toggleBulletList().run()}><EI n="ul" /></T>
      <T on={s.ol} title="Numbered list" onClick={() => c().toggleOrderedList().run()}><EI n="ol" /></T>
      <T on={s.q} title="Quote" onClick={() => c().toggleBlockquote().run()}><EI n="quote" /></T>
      <T on={s.pre} title="Code block" onClick={() => c().toggleCodeBlock().run()}><EI n="codeblock" /></T>
      <span className="grow" />
      {view}
    </div>
    <div className="edpage"><EditorContent editor={editor} className="edprose" /></div>
  </>;
}
