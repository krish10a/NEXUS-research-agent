"use client";

import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { MermaidDiagram } from "./MermaidDiagram";
import { NexusChart } from "./NexusChart";
import { NexusVisual } from "./NexusVisual";

export function slugifyHeading(text: string): string {
  return text
    .toLowerCase()
    .replace(/[^a-z0-9\s-]/g, "")
    .trim()
    .replace(/\s+/g, "-")
    .slice(0, 48);
}

const VISUAL_TYPES = new Set(["kpi_grid", "framework_steps", "comparison_cards", "timeline"]);
const CHART_TYPES = new Set(["bar", "line", "pie", "radar"]);

function detectJsonVisualKind(raw: string): "visual" | "chart" | null {
  try {
    const obj = JSON.parse(raw) as Record<string, unknown>;
    if (!obj || typeof obj !== "object") return null;
    const t = String(obj.type ?? "").toLowerCase();
    if (VISUAL_TYPES.has(t)) return "visual";
    if (t === "nexus-chart" || obj.chartType !== undefined) return "chart";
    if (CHART_TYPES.has(t) && (obj.series !== undefined || obj.data !== undefined)) {
      return "chart";
    }
    return null;
  } catch {
    return null;
  }
}

function linkifyCitations(text: string): string {
  // Expand multi-citations like [4, 7] or [2, 5, 8] into individual clickable superscript links.
  return text.replace(/(?<!\])\[(\d{1,2}(?:\s*,\s*\d{1,2})*)\](?!\()/g, (_m, group: string) =>
    group
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean)
      .map((num) => `[${num}](#cite-${num})`)
      .join("")
  );
}

export function MarkdownView({
  content,
  onCiteClick,
}: {
  content: string;
  onCiteClick?: (index: number) => void;
}) {
  const prepared = linkifyCitations(content);
  return (
    <div className="prose prose-invert max-w-none space-y-3 text-slate-200/95">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          h1: ({ children }) => (
            <h1 className="text-2xl font-semibold text-white mt-4 mb-2 tracking-tight">
              {children}
            </h1>
          ),
          h2: ({ children }) => {
            const id = slugifyHeading(String(children));
            return (
              <h2
                id={id}
                className="scroll-mt-4 mt-8 mb-3 flex items-center gap-2.5 text-xl font-semibold tracking-tight text-white border-b border-slate-800/70 pb-2"
              >
                <span className="inline-block h-4 w-1 rounded-full bg-cyan-400/90 shrink-0" />
                <span>{children}</span>
              </h2>
            );
          },
          h3: ({ children }) => (
            <h3 className="text-[15px] font-semibold text-cyan-300 mt-5 mb-1.5">{children}</h3>
          ),
          p: ({ children }) => (
            <p className="text-[15px] leading-[1.78] text-slate-200/95">{children}</p>
          ),
          ul: ({ children }) => (
            <ul className="list-disc pl-5 space-y-2 text-[15px] leading-[1.75] text-slate-200/95">
              {children}
            </ul>
          ),
          ol: ({ children }) => (
            <ol className="list-decimal pl-5 space-y-2 text-[15px] leading-[1.75] text-slate-200/95">
              {children}
            </ol>
          ),
          strong: ({ children }) => <strong className="font-semibold text-white">{children}</strong>,
          blockquote: ({ children }) => (
            <blockquote className="my-4 rounded-r-xl border-l-2 border-cyan-400 bg-gradient-to-r from-cyan-500/10 to-transparent px-4 py-3 text-[14px] leading-relaxed text-slate-200">
              {children}
            </blockquote>
          ),
          a: ({ href, children }) => {
            if (href?.startsWith("#cite-") && onCiteClick) {
              const num = Number(href.slice(6));
              return (
                <button
                  type="button"
                  onClick={() => onCiteClick(num)}
                  className="ml-0.5 inline-flex items-center rounded-full border border-cyan-500/25 bg-cyan-500/15 px-1.5 py-0.5 text-[10px] font-medium leading-none text-cyan-300 hover:bg-cyan-500/30 align-super cursor-pointer transition-colors"
                >
                  {children}
                </button>
              );
            }
            return (
              <a
                href={href}
                target="_blank"
                rel="noopener noreferrer"
                className="text-sky-400 underline decoration-sky-500/40 hover:text-sky-300"
              >
                {children}
              </a>
            );
          },
          pre: ({ children }) => <>{children}</>,
          code: ({ className, children }) => {
            const raw = String(children).replace(/\n$/, "");
            if (className?.includes("language-mermaid")) {
              return <MermaidDiagram chart={raw} />;
            }
            if (className?.includes("language-nexus-visual")) {
              return <NexusVisual spec={raw} />;
            }
            if (className?.includes("language-nexus-chart")) {
              return <NexusChart spec={raw} />;
            }
            if (
              !className ||
              className.includes("language-json")
            ) {
              const autoKind = detectJsonVisualKind(raw);
              if (autoKind === "visual") return <NexusVisual spec={raw} />;
              if (autoKind === "chart") return <NexusChart spec={raw} />;
            }
            if (className?.includes("language-")) {
              return (
                <pre className="my-4 overflow-x-auto rounded-xl border border-slate-800 bg-slate-950/90 p-4 text-xs leading-6 text-sky-100">
                  <code>{raw}</code>
                </pre>
              );
            }
            return (
              <code className="rounded border border-cyan-500/20 bg-cyan-500/10 px-1.5 py-0.5 text-[12px] text-cyan-300">
                {children}
              </code>
            );
          },
          table: ({ children }) => (
            <div className="my-4 overflow-x-auto rounded-xl border border-slate-800/90 bg-slate-950/40">
              <table className="w-full border-collapse text-xs">{children}</table>
            </div>
          ),
          thead: ({ children }) => <thead className="bg-slate-900/90">{children}</thead>,
          tr: ({ children }) => (
            <tr className="even:bg-slate-900/30 hover:bg-slate-800/40 transition-colors">
              {children}
            </tr>
          ),
          th: ({ children }) => (
            <th className="border-b border-slate-800 px-3.5 py-2.5 text-left font-semibold text-slate-200">
              {children}
            </th>
          ),
          td: ({ children }) => (
            <td className="border-b border-slate-800/60 px-3.5 py-2.5 text-slate-300 align-top">
              {children}
            </td>
          ),
        }}
      >
        {prepared}
      </ReactMarkdown>
    </div>
  );
}
