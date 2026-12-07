// PDF: the stock PDF.js viewer from Mozilla (Apache-2.0), unchanged, served from our own origin
// (frontend/public/vendor). Its own toolbar does the editing: text, drawing, highlights, images and
// signatures. We only set its options, hide its Open, Print and Download buttons (saving is our
// "Save as new version"), and hand the result to the server. Why this and not Collabora: see
// docs/research/editing.md.
import { useEffect, useRef, useState } from "react";
import type { EditorProps } from "../Editor";
import { saveContent } from "./save";
import { FONT_CSS } from "../font";

const VIEWER = "/vendor/pdfjs-6.4.299/web/viewer.html";
const HIDE = "#printButton,#downloadButton,#secondaryOpenFile,#secondaryPrint,#secondaryDownload,#editorCommentButton{display:none!important}";

export default function PdfEditor({ fileId, register, onDirty }: EditorProps) {
  const frame = useRef<HTMLIFrameElement>(null);
  const app = useRef<any>(null);
  const dirty = useRef(false);
  const [ready, setReady] = useState(false);
  const src = `${VIEWER}?file=${encodeURIComponent(`/api/files/${fileId}/edit/source`)}`;

  useEffect(() => {
    // The viewer announces itself on our document before it starts, which is the moment to set its options.
    const configure = (e: Event) => {
      const win = (e as CustomEvent).detail?.source;
      if (!win || win !== frame.current?.contentWindow) return;
      win.PDFViewerApplicationOptions.setAll({
        disablePreferences: true, enableScripting: false, enableSignatureEditor: true, enableComment: false,
        enableAltText: false, disableHistory: true, viewerCssTheme: 1, defaultZoomValue: "page-width", externalLinkTarget: 2,
      });
      const css = new win.CSSStyleSheet(); css.replaceSync(HIDE + FONT_CSS("body,button,input,select,textarea,#toolbarContainer,#sidebarContainer"));
      win.document.adoptedStyleSheets = [...win.document.adoptedStyleSheets, css];
      const a = win.PDFViewerApplication;
      a.initializedPromise.then(() => a.eventBus.on("documentloaded", () => {
        const st = a.pdfDocument.annotationStorage, set = st.onSetModified, reset = st.onResetModified;
        st.onSetModified = () => { set?.(); dirty.current = true; onDirty(true); };
        st.onResetModified = () => { reset?.(); dirty.current = false; onDirty(false); };
        app.current = a; setReady(true);
      }));
    };
    document.addEventListener("webviewerloaded", configure);
    return () => document.removeEventListener("webviewerloaded", configure);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fileId]);

  useEffect(() => register({
    save: async (note, base) => {
      const a = app.current;
      if (!a?.pdfDocument || !dirty.current) return null;
      const bytes = await a.pdfDocument.saveDocument();
      const ver = await saveContent(fileId, new Blob([bytes], { type: "application/pdf" }), note, base);
      a.pdfDocument.annotationStorage.resetModified();
      return ver;
    },
  }));

  return <div className="edoffice">
    {!ready && <div className="edload"><span className="spin" /></div>}
    <iframe ref={frame} src={src} title="PDF editor" />
  </div>;
}
