"use client";

import mermaid from "mermaid";
import { Maximize2, X } from "lucide-react";
import { useEffect, useId, useState } from "react";

let initialized = false;

function sanitizeMermaid(raw: string): string {
  // Replace literal \n inside node labels with <br/> and quote unquoted labels.
  return raw
    .replace(/\\n/g, "<br/>")
    .split("\n")
    .map((line) => {
      if (line.trim().startsWith("%%")) return line;
      return line.replace(/(\w+)\[([^\]"]+)\]/g, (_m, id: string, label: string) => {
        const clean = label.replace(/"/g, "'").trim();
        return `${id}["${clean}"]`;
      });
    })
    .join("\n");
}

export function MermaidDiagram({ chart }: { chart: string }) {
  const reactId = useId().replace(/[:]/g, "");
  const [svg, setSvg] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [expanded, setExpanded] = useState(false);

  useEffect(() => {
    let active = true;
    async function render() {
      try {
        if (!initialized) {
          mermaid.initialize({
            startOnLoad: false,
            theme: "base",
            securityLevel: "strict",
            flowchart: {
              nodeSpacing: 45,
              rankSpacing: 55,
              padding: 18,
              useMaxWidth: true,
            },
            themeVariables: {
              darkMode: true,
              background: "#090f1a",
              primaryColor: "#0e293d",
              primaryTextColor: "#e2e8f0",
              primaryBorderColor: "#38bdf8",
              lineColor: "#22d3ee",
              secondaryColor: "#111c2d",
              tertiaryColor: "#0f172a",
              fontSize: "12px",
            },
          });
          initialized = true;
        }
        const safeChart = sanitizeMermaid(chart);
        const { svg: rendered } = await mermaid.render(`mmd_${reactId}`, safeChart);
        if (active) {
          setSvg(rendered);
          setFailed(false);
        }
      } catch {
        if (active) setFailed(true);
      }
    }
    render();
    return () => {
      active = false;
    };
  }, [chart, reactId]);

  if (failed) {
    return (
      <pre className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs text-slate-300">
        {chart}
      </pre>
    );
  }
  if (!svg) {
    return (
      <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-3 text-xs text-slate-400">
        Rendering diagram...
      </div>
    );
  }

  return (
    <>
      <div className="relative my-4 overflow-x-auto rounded-xl border border-cyan-500/20 bg-[#090f1a] p-6">
        <button
          type="button"
          onClick={() => setExpanded(true)}
          className="absolute right-2.5 top-2.5 inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900/90 px-2 py-1 text-[10px] text-slate-300 hover:border-cyan-500/50 hover:text-cyan-200"
          title="Expand diagram"
        >
          <Maximize2 className="h-3 w-3" />
          Expand
        </button>
        <div className="min-w-fit" dangerouslySetInnerHTML={{ __html: svg }} />
      </div>

      {expanded && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-6 backdrop-blur-sm">
          <div className="relative max-h-[90vh] w-full max-w-5xl overflow-auto rounded-2xl border border-cyan-500/30 bg-[#090f1a] p-6 shadow-2xl">
            <button
              type="button"
              onClick={() => setExpanded(false)}
              className="absolute right-4 top-4 rounded-lg border border-slate-700 bg-slate-900 p-1.5 text-slate-300 hover:text-white"
            >
              <X className="h-4 w-4" />
            </button>
            <div className="mb-3 text-xs font-semibold uppercase tracking-wider text-cyan-300">
              Architecture Diagram
            </div>
            <div className="flex justify-center" dangerouslySetInnerHTML={{ __html: svg }} />
          </div>
        </div>
      )}
    </>
  );
}
