/* The file type icons, apart from Share.tsx so the first screen (Rooms, Home, the uploads panel) can
   draw them without loading the share dialog. Share.tsx re-exports them. */
export const KIND_CAT: Record<string, string> = {
  pdf: "pdf", docx: "word", docm: "word", dotx: "word", doc: "word", dot: "word", odt: "word", rtf: "word",
  xlsx: "excel", xlsm: "excel", xltx: "excel", xls: "excel", xlt: "excel", ods: "excel", csv: "excel", tsv: "excel",
  pptx: "slides", pptm: "slides", ppsx: "slides", potx: "slides", ppt: "slides", pps: "slides", odp: "slides",
  png: "image", jpg: "image", jpeg: "image", tif: "image", tiff: "image", webp: "image", gif: "image", bmp: "image", heic: "image",
  txt: "text", md: "text", markdown: "text",
};
export const extOf = (name?: string) => (name || "").toLowerCase().split(".").pop() || "";

// File type icons from Material Icon Theme (MIT, src/assets/filetypes/README.md): designer-drawn, one clear
// mark per type and no small text, so they read at 16 px (13 Nov, Ram). Vite inlines or hashes them, so the
// browser keeps them with the app.
import icPdf from "./assets/filetypes/pdf.svg";
import icWord from "./assets/filetypes/word.svg";
import icTable from "./assets/filetypes/table.svg";
import icSlides from "./assets/filetypes/powerpoint.svg";
import icImage from "./assets/filetypes/image.svg";
import icText from "./assets/filetypes/document.svg";
import icMd from "./assets/filetypes/markdown.svg";
import icFile from "./assets/filetypes/file.svg";
const V2: Record<string, [string, string]> = {
  pdf: [icPdf, "PDF"], word: [icWord, "Word"], excel: [icTable, "Spreadsheet"], slides: [icSlides, "PowerPoint"],
  image: [icImage, "Image"], text: [icText, "Text"], md: [icMd, "Markdown"], other: [icFile, "File"],
};
export const v2cat = (kind?: string, name?: string) => { const e = (kind || "").toLowerCase() || extOf(name);
  return e === "md" || e === "markdown" || extOf(name) === "md" ? "md" : KIND_CAT[(kind || "").toLowerCase()] || KIND_CAT[extOf(name)] || "other"; };
/** The file type icon: 16 in rows and results, 20 on cards and titles, 28 in phone rows, 48 when there is no thumbnail. */
export function TypeIcon({ kind, name, size = 16 }: { kind?: string; name?: string; size?: 16 | 20 | 28 | 48 }) {
  const [src, label] = V2[v2cat(kind, name)];
  return <span className={"tyi" + (size === 48 ? " l" : "")} title={label}><img src={src} width={size} height={size} alt="" draggable={false} /></span>;
}

/** The icon for a file, coloured by what it is: PDF, Word, Excel, PowerPoint, image, text. */
export const FileIcon = ({ kind, name, s }: { kind?: string; name?: string; s?: boolean }) => <TypeIcon kind={kind} name={name} size={s ? 16 : 20} />;

