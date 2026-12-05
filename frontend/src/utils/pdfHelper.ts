import * as pdfjsLib from "pdfjs-dist";
import pdfWorkerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { PDFDocument, StandardFonts, rgb } from "pdf-lib";
import type { WhiteboardElement } from "../types";

pdfjsLib.GlobalWorkerOptions.workerSrc = pdfWorkerUrl;

export interface RenderedPdfPage {
  pageIndex: number;
  x: number;
  y: number;
  width: number;
  height: number;
  pdfWidth: number;
  pdfHeight: number;
  canvas: HTMLCanvasElement;
}

const TARGET_PAGE_WIDTH = 760;
const PAGE_GAP = 32;
const PAGE_ORIGIN_X = 60;
const PAGE_ORIGIN_Y = 72;

export async function renderPdfPages(url: string): Promise<RenderedPdfPage[]> {
  const loadingTask = pdfjsLib.getDocument({ url });
  const pdf = await loadingTask.promise;
  const pages: RenderedPdfPage[] = [];
  let cursorY = PAGE_ORIGIN_Y;

  for (let i = 1; i <= pdf.numPages; i++) {
    const page = await pdf.getPage(i);
    const baseViewport = page.getViewport({ scale: 1 });
    const displayScale = TARGET_PAGE_WIDTH / baseViewport.width;
    const renderScale = displayScale * Math.min(2, window.devicePixelRatio || 1.5);
    const renderViewport = page.getViewport({ scale: renderScale });

    const offscreen = document.createElement("canvas");
    offscreen.width = Math.floor(renderViewport.width);
    offscreen.height = Math.floor(renderViewport.height);
    const ctx = offscreen.getContext("2d");
    if (ctx) {
      await page.render({
        canvas: offscreen,
        canvasContext: ctx,
        viewport: renderViewport,
      }).promise;
    }

    const displayHeight = baseViewport.height * displayScale;
    pages.push({
      pageIndex: i - 1,
      x: PAGE_ORIGIN_X,
      y: cursorY,
      width: TARGET_PAGE_WIDTH,
      height: displayHeight,
      pdfWidth: baseViewport.width,
      pdfHeight: baseViewport.height,
      canvas: offscreen,
    });
    cursorY += displayHeight + PAGE_GAP;
  }

  return pages;
}

function hexToRgb(hex: string) {
  const clean = hex.replace("#", "");
  if (clean.length !== 6) return rgb(0.07, 0.09, 0.15);
  const r = parseInt(clean.slice(0, 2), 16) / 255;
  const g = parseInt(clean.slice(2, 4), 16) / 255;
  const b = parseInt(clean.slice(4, 6), 16) / 255;
  return rgb(r, g, b);
}

function elementOverlapsPage(el: WhiteboardElement, page: RenderedPdfPage): boolean {
  if (el.deleted) return false;
  if (el.points.length > 0) {
    return el.points.some(
      (p) =>
        p.x >= page.x - 40 &&
        p.x <= page.x + page.width + 40 &&
        p.y >= page.y - 40 &&
        p.y <= page.y + page.height + 40
    );
  }
  const ex1 = Math.min(el.x, el.x + el.width);
  const ex2 = Math.max(el.x, el.x + el.width);
  const ey1 = Math.min(el.y, el.y + el.height);
  const ey2 = Math.max(el.y, el.y + el.height);
  return (
    ex2 >= page.x &&
    ex1 <= page.x + page.width &&
    ey2 >= page.y &&
    ey1 <= page.y + page.height
  );
}

export async function exportEditedPdf(
  pdfUrl: string,
  filename: string,
  pages: RenderedPdfPage[],
  elements: WhiteboardElement[]
): Promise<void> {
  const res = await fetch(pdfUrl);
  const existingBytes = await res.arrayBuffer();
  const pdfDoc = await PDFDocument.load(existingBytes);
  const font = await pdfDoc.embedFont(StandardFonts.Helvetica);

  for (const page of pages) {
    if (page.pageIndex >= pdfDoc.getPageCount()) continue;
    const pdfPage = pdfDoc.getPage(page.pageIndex);
    const sx = page.pdfWidth / page.width;
    const sy = page.pdfHeight / page.height;
    const toX = (wx: number) => (wx - page.x) * sx;
    const toY = (wy: number) => page.pdfHeight - (wy - page.y) * sy;

    const pageEls = elements
      .filter((el) => elementOverlapsPage(el, page))
      .sort((a, b) => a.lamport_ts - b.lamport_ts);

    for (const el of pageEls) {
      const color = hexToRgb(el.stroke);
      const thickness = Math.max(1, el.stroke_width * sx);

      if (el.kind === "pen" && el.points.length >= 2) {
        for (let i = 1; i < el.points.length; i++) {
          pdfPage.drawLine({
            start: { x: toX(el.points[i - 1].x), y: toY(el.points[i - 1].y) },
            end: { x: toX(el.points[i].x), y: toY(el.points[i].y) },
            thickness,
            color,
          });
        }
      } else if ((el.kind === "line" || el.kind === "arrow") && el.points.length >= 2) {
        const a = el.points[0];
        const b = el.points[el.points.length - 1];
        const x1 = toX(a.x);
        const y1 = toY(a.y);
        const x2 = toX(b.x);
        const y2 = toY(b.y);
        pdfPage.drawLine({ start: { x: x1, y: y1 }, end: { x: x2, y: y2 }, thickness, color });

        if (el.kind === "arrow") {
          const angle = Math.atan2(y2 - y1, x2 - x1);
          const head = Math.max(8, thickness * 3.5);
          pdfPage.drawLine({
            start: { x: x2, y: y2 },
            end: {
              x: x2 - head * Math.cos(angle - Math.PI / 6),
              y: y2 - head * Math.sin(angle - Math.PI / 6),
            },
            thickness,
            color,
          });
          pdfPage.drawLine({
            start: { x: x2, y: y2 },
            end: {
              x: x2 - head * Math.cos(angle + Math.PI / 6),
              y: y2 - head * Math.sin(angle + Math.PI / 6),
            },
            thickness,
            color,
          });
        }
      } else if (el.kind === "rect") {
        const rx = toX(el.x);
        const rw = el.width * sx;
        const rh = el.height * sy;
        const ry = toY(el.y + el.height);
        pdfPage.drawRectangle({
          x: rx,
          y: ry,
          width: rw,
          height: rh,
          borderColor: color,
          borderWidth: thickness,
          color:
            el.fill && el.fill !== "transparent"
              ? hexToRgb(el.fill)
              : undefined,
        });
      } else if (el.kind === "ellipse") {
        pdfPage.drawEllipse({
          x: toX(el.x + el.width / 2),
          y: toY(el.y + el.height / 2),
          xScale: Math.abs((el.width / 2) * sx),
          yScale: Math.abs((el.height / 2) * sy),
          borderColor: color,
          borderWidth: thickness,
          color:
            el.fill && el.fill !== "transparent"
              ? hexToRgb(el.fill)
              : undefined,
        });
      } else if (el.kind === "sticky") {
        const w = (el.width || 180) * sx;
        const h = (el.height || 120) * sy;
        const rx = toX(el.x);
        const ry = toY(el.y + (el.height || 120));
        pdfPage.drawRectangle({
          x: rx,
          y: ry,
          width: w,
          height: h,
          color: rgb(0.996, 0.94, 0.54),
          borderColor: rgb(0.85, 0.78, 0.35),
          borderWidth: 1,
        });
        const lines = (el.text || "").split("\n");
        lines.forEach((line, idx) => {
          pdfPage.drawText(line, {
            x: rx + 10 * sx,
            y: ry + h - (22 + idx * 18) * sy,
            size: Math.max(9, (el.font_size || 14) * sy),
            font,
            color: rgb(0.12, 0.16, 0.23),
          });
        });
      } else if (el.kind === "text") {
        const lines = (el.text || "").split("\n");
        lines.forEach((line, idx) => {
          pdfPage.drawText(line, {
            x: toX(el.x),
            y: toY(el.y + 18 + idx * 22),
            size: Math.max(10, (el.font_size || 18) * sy),
            font,
            color,
          });
        });
      }
    }
  }

  const outBytes = await pdfDoc.save();
  const blob = new Blob([new Uint8Array(outBytes)], { type: "application/pdf" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = `edited-${filename}`;
  link.click();
  URL.revokeObjectURL(link.href);
}
