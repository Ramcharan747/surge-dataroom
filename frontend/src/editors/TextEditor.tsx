// Plain text (.txt), and the Markdown source view: CodeMirror 6.
import { markdown } from "@codemirror/lang-markdown";
import { basicSetup, EditorView } from "codemirror";
import { useEffect, useRef, useState } from "react";
import type { EditorProps } from "../Editor";
import { loadSource, saveContent } from "./save";

/** A CodeMirror editor on a string. Used on its own for .txt and inside the Markdown editor. */
export function CodeArea({ value, md, onChange }: { value: string; md?: boolean; onChange: (v: string) => void }) {
  const host = useRef<HTMLDivElement>(null);
  const change = useRef(onChange);
  change.current = onChange;
  useEffect(() => {
    const view = new EditorView({
      doc: value, parent: host.current!,
      extensions: [basicSetup, EditorView.lineWrapping, ...(md ? [markdown()] : []),
        EditorView.updateListener.of(u => { if (u.docChanged) change.current(u.state.doc.toString()); })],
    });
    view.focus();
    return () => view.destroy();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return <div className="edcode" ref={host} />;
}

export default function TextEditor({ fileId, register, onDirty }: EditorProps) {
  const [text, setText] = useState<string | null>(null);
  const [error, setError] = useState("");
  const current = useRef("");
  const original = useRef("");
  useEffect(() => {
    loadSource(fileId).then(r => r.text()).then(t => { current.current = original.current = t; setText(t); }).catch(e => setError(e.message));
  }, [fileId]);
  useEffect(() => register({
    save: async (note, base) => {
      if (current.current === original.current) return null;
      const v = await saveContent(fileId, new Blob([current.current], { type: "text/plain" }), note, base);
      original.current = current.current;
      return v;
    },
  }));
  if (error) return <div className="edload">{error}</div>;
  if (text === null) return <div className="edload"><span className="spin" /></div>;
  return <div className="edpage plain"><CodeArea value={text} onChange={v => { current.current = v; onDirty(v !== original.current); }} /></div>;
}
