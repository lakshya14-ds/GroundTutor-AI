"use client";

import { useEffect, useRef, useState } from "react";
import { Document, Page, pdfjs } from "react-pdf";
import "react-pdf/dist/Page/TextLayer.css";

pdfjs.GlobalWorkerOptions.workerSrc = new URL("pdfjs-dist/build/pdf.worker.min.mjs", import.meta.url).toString();

export default function PdfSource({ file, page }: { file: Blob; page: number }) {
  const container = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(320);
  useEffect(() => {
    if (!container.current) return;
    const resize = new ResizeObserver(([entry]) => setWidth(Math.floor(entry.contentRect.width)));
    resize.observe(container.current);
    return () => resize.disconnect();
  }, []);

  return (
    <div ref={container} className="overflow-hidden rounded-xl border border-border bg-white shadow-xs">
      <Document file={file} loading={<p role="status" className="p-3">Opening PDF…</p>}
        error={<p role="alert" className="p-3">Could not display this PDF.</p>}>
        <Page pageNumber={page} width={Math.max(width, 1)} renderAnnotationLayer={false}
          loading={<p role="status" className="p-3">Rendering page {page}…</p>}
          error={<p role="alert" className="p-3">Could not display page {page}.</p>} />
      </Document>
    </div>
  );
}
