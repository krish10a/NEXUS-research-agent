"use client";

import { ArrowRight, Calendar, Layers, Sparkles } from "lucide-react";

type AnyObj = Record<string, unknown>;

const SKIP_FALLBACK_KEYS = new Set(["type", "title", "subtitle", "id", "step", "number", "index"]);

function pickText(obj: AnyObj, keys: string[], allowFallback = true): string {
  for (const k of keys) {
    const val = obj[k];
    if (typeof val === "string" && val.trim().length > 0) {
      return val.trim();
    }
    if (typeof val === "number" && !Number.isNaN(val)) {
      return String(val);
    }
  }
  if (allowFallback) {
    for (const [k, val] of Object.entries(obj)) {
      if (SKIP_FALLBACK_KEYS.has(k.toLowerCase())) continue;
      if (typeof val === "string" && val.trim().length > 0) {
        return val.trim();
      }
    }
  }
  return "";
}

function coerceItemToString(item: unknown): string {
  if (typeof item === "string") return item.trim();
  if (typeof item === "number") return String(item);
  if (item && typeof item === "object") {
    const o = item as AnyObj;
    const head = pickText(o, ["label", "title", "name", "metric", "key"], false);
    const tail = pickText(o, ["detail", "text", "value", "description", "summary"], false);
    if (head && tail) return `${head}: ${tail}`;
    if (head || tail) return head || tail;
    return pickText(o, [], true);
  }
  return "";
}

function pickStringList(obj: AnyObj, keys: string[]): string[] {
  const allKeys = [
    ...keys,
    "bullets",
    "points",
    "items",
    "features",
    "traits",
    "attributes",
    "pros",
    "cons",
    "details",
    "rows",
    "lines",
    "list",
    "steps",
    "examples",
  ];
  for (const k of allKeys) {
    const val = obj[k];
    if (Array.isArray(val) && val.length > 0) {
      const out = val.map(coerceItemToString).filter(Boolean);
      if (out.length > 0) return out;
    }
  }
  // Fallback: any array-valued property on obj.
  for (const val of Object.values(obj)) {
    if (Array.isArray(val) && val.length > 0) {
      const out = val.map(coerceItemToString).filter(Boolean);
      if (out.length > 0) return out;
    }
  }
  return [];
}

function pickExtraKeyValues(obj: AnyObj, exclude: Set<string>): { k: string; v: string }[] {
  const out: { k: string; v: string }[] = [];
  for (const [k, val] of Object.entries(obj)) {
    if (exclude.has(k.toLowerCase())) continue;
    if (typeof val === "string" && val.trim()) {
      out.push({ k, v: val.trim() });
    } else if (typeof val === "number" && !Number.isNaN(val)) {
      out.push({ k, v: String(val) });
    }
  }
  return out;
}

function normalizeCollection(parsed: AnyObj): AnyObj[] {
  const keys = ["items", "kpis", "steps", "cards", "columns", "events", "phases", "rows"];
  for (const k of keys) {
    const v = parsed[k];
    if (Array.isArray(v) && v.length > 0) {
      return v.filter((x): x is AnyObj => Boolean(x) && typeof x === "object");
    }
  }
  // Fallback: any array of objects on parsed.
  for (const v of Object.values(parsed)) {
    if (Array.isArray(v) && v.length > 0 && typeof v[0] === "object" && v[0] !== null) {
      return v.filter((x): x is AnyObj => Boolean(x) && typeof x === "object");
    }
  }
  return [];
}

export function NexusVisual({ spec }: { spec: string }) {
  let parsed: AnyObj | null = null;
  try {
    parsed = JSON.parse(spec) as AnyObj;
  } catch {
    return (
      <pre className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs text-slate-300">
        {spec}
      </pre>
    );
  }
  if (!parsed || typeof parsed !== "object") return null;

  const items = normalizeCollection(parsed);
  if (items.length === 0) return null;

  const kind = String(parsed.type ?? "kpi_grid").toLowerCase();
  const titleText = typeof parsed.title === "string" ? parsed.title : "";
  const subtitleText = typeof parsed.subtitle === "string" ? parsed.subtitle : "";

  if (kind === "kpi_grid") {
    const rendered = items
      .map((item) => ({
        label: pickText(item, ["label", "metric", "title", "name", "heading"], false) || "Metric",
        value: pickText(item, ["value", "target", "metric_value", "count", "stat"], false),
        detail: pickText(
          item,
          ["detail", "status", "description", "summary", "context", "note"],
          false
        ),
      }))
      .filter((r) => Boolean(r.value || r.detail));
    if (rendered.length === 0) return null;

    return (
      <div className="my-4 rounded-xl border border-cyan-500/25 bg-gradient-to-br from-[#0c1624] to-[#0a1019] p-4 shadow-lg">
        {(titleText || subtitleText) && (
          <div className="mb-3 flex items-center justify-between gap-2">
            <div>
              {titleText && (
                <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-cyan-300">
                  <Sparkles className="h-3.5 w-3.5" />
                  {titleText}
                </div>
              )}
              {subtitleText && <p className="text-[11px] text-slate-400">{subtitleText}</p>}
            </div>
            <span className="rounded-full border border-slate-700/80 bg-slate-900/70 px-2 py-0.5 text-[10px] text-slate-400">
              Key Metrics
            </span>
          </div>
        )}
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          {rendered.map((item, idx) => (
            <div
              key={idx}
              className="rounded-lg border border-slate-800/90 bg-slate-950/75 px-3.5 py-3"
            >
              <div className="text-[11px] text-slate-400">{item.label}</div>
              <div className="mt-1 text-xl font-semibold text-white tabular-nums">
                {item.value || "—"}
              </div>
              {item.detail && (
                <div className="mt-1 text-[11px] text-cyan-300/85 leading-snug">{item.detail}</div>
              )}
            </div>
          ))}
        </div>
      </div>
    );
  }

  if (kind === "framework_steps") {
    const rendered = items
      .map((item, idx) => {
        const stepNum = pickText(item, ["step", "number", "index"], false) || String(idx + 1);
        const title = pickText(
          item,
          ["label", "title", "name", "phase", "stage", "heading", "command", "action"],
          true
        );
        const detail = pickText(
          item,
          [
            "detail",
            "description",
            "desc",
            "summary",
            "text",
            "body",
            "content",
            "purpose",
            "output",
            "subtitle",
          ],
          false
        );
        const bullets = pickStringList(item, ["bullets", "points", "substeps"]);
        return { stepNum, title, detail, bullets };
      })
      .filter((r) => Boolean(r.title || r.detail || r.bullets.length > 0));
    if (rendered.length === 0) return null;

    return (
      <div className="my-4 rounded-xl border border-cyan-500/25 bg-gradient-to-br from-[#0c1624] to-[#0a1019] p-4 shadow-lg">
        {(titleText || subtitleText) && (
          <div className="mb-3 flex items-center justify-between gap-2">
            <div>
              {titleText && (
                <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-cyan-300">
                  <Sparkles className="h-3.5 w-3.5" />
                  {titleText}
                </div>
              )}
              {subtitleText && <p className="text-[11px] text-slate-400">{subtitleText}</p>}
            </div>
            <span className="rounded-full border border-slate-700/80 bg-slate-900/70 px-2 py-0.5 text-[10px] text-slate-400">
              Workflow
            </span>
          </div>
        )}
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5">
          {rendered.map((item, idx) => (
            <div
              key={idx}
              className="relative rounded-lg border border-slate-800 bg-slate-950/75 p-3 flex flex-col gap-1"
            >
              <div className="flex items-center justify-between">
                <span className="inline-flex h-5 min-w-5 px-1 items-center justify-center rounded-full bg-cyan-500/15 text-[10px] font-bold text-cyan-300 border border-cyan-500/30">
                  {item.stepNum}
                </span>
                {idx < rendered.length - 1 && (
                  <ArrowRight className="hidden lg:block h-3.5 w-3.5 text-slate-600" />
                )}
              </div>
              {item.title && (
                <div className="text-xs font-semibold text-white mt-1 leading-snug">
                  {item.title}
                </div>
              )}
              {item.detail && item.detail !== item.title && (
                <div className="text-[11px] text-slate-400 leading-snug">{item.detail}</div>
              )}
              {item.bullets.length > 0 && (
                <ul className="mt-1 list-disc pl-3.5 space-y-0.5 text-[10px] text-slate-400">
                  {item.bullets.map((b, bIdx) => (
                    <li key={bIdx}>{b}</li>
                  ))}
                </ul>
              )}
            </div>
          ))}
        </div>
      </div>
    );
  }

  if (kind === "comparison_cards") {
    const rendered = items
      .map((item) => {
        const title = pickText(item, ["title", "label", "name", "heading", "side", "column"], true);
        const subtitle = pickText(
          item,
          ["subtitle", "tagline", "summary", "description", "badge", "status"],
          false
        );
        const bullets = pickStringList(item, ["bullets", "points", "pros", "cons"]);
        const kv =
          bullets.length === 0
            ? pickExtraKeyValues(
                item,
                new Set(["title", "label", "name", "heading", "side", "column", "subtitle", "tagline", "summary", "description", "badge", "status", "type"])
              )
            : [];
        return { title, subtitle, bullets, kv };
      })
      .filter((r) => Boolean(r.title || r.subtitle || r.bullets.length > 0 || r.kv.length > 0));
    if (rendered.length === 0) return null;

    return (
      <div className="my-4 rounded-xl border border-cyan-500/25 bg-gradient-to-br from-[#0c1624] to-[#0a1019] p-4 shadow-lg">
        {(titleText || subtitleText) && (
          <div className="mb-3 flex items-center justify-between gap-2">
            <div>
              {titleText && (
                <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-cyan-300">
                  <Sparkles className="h-3.5 w-3.5" />
                  {titleText}
                </div>
              )}
              {subtitleText && <p className="text-[11px] text-slate-400">{subtitleText}</p>}
            </div>
            <span className="rounded-full border border-slate-700/80 bg-slate-900/70 px-2 py-0.5 text-[10px] text-slate-400">
              Comparison
            </span>
          </div>
        )}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {rendered.map((item, idx) => (
            <div
              key={idx}
              className="rounded-lg border border-slate-800 bg-slate-950/75 p-3.5 space-y-2"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 text-xs font-semibold text-white">
                  <Layers className="h-3.5 w-3.5 text-cyan-400 shrink-0" />
                  {item.title}
                </div>
              </div>
              {item.subtitle && (
                <p className="text-[11px] text-cyan-200/80 leading-relaxed">{item.subtitle}</p>
              )}
              {item.bullets.length > 0 && (
                <ul className="list-disc pl-4 space-y-1 text-[11px] text-slate-300 leading-relaxed">
                  {item.bullets.map((pt, pIdx) => (
                    <li key={pIdx}>{pt}</li>
                  ))}
                </ul>
              )}
              {item.kv.length > 0 && (
                <div className="space-y-1 border-t border-slate-800/70 pt-1.5">
                  {item.kv.map((row, rIdx) => (
                    <div key={rIdx} className="flex justify-between gap-2 text-[11px]">
                      <span className="text-slate-400 capitalize">{row.k}:</span>
                      <span className="text-slate-200 text-right">{row.v}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          ))}
        </div>
      </div>
    );
  }

  // Timeline fallback
  const rendered = items
    .map((item, idx) => ({
      date: pickText(item, ["date", "label", "phase", "time", "period"], false) || `Phase ${idx + 1}`,
      title: pickText(item, ["title", "name", "heading", "value", "event"], true),
      detail: pickText(item, ["detail", "description", "summary", "text"], false),
    }))
    .filter((r) => Boolean(r.title || r.detail));
  if (rendered.length === 0) return null;

  return (
    <div className="my-4 rounded-xl border border-cyan-500/25 bg-gradient-to-br from-[#0c1624] to-[#0a1019] p-4 shadow-lg">
      {titleText && (
        <div className="mb-3 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-cyan-300">
          <Sparkles className="h-3.5 w-3.5" />
          {titleText}
        </div>
      )}
      <div className="space-y-2.5 border-l border-cyan-500/30 pl-4 ml-1">
        {rendered.map((item, idx) => (
          <div key={idx} className="relative">
            <span className="absolute -left-[21px] top-1 h-2.5 w-2.5 rounded-full bg-cyan-400 ring-4 ring-[#0c1624]" />
            <div className="flex items-center gap-2 text-[11px] text-cyan-300">
              <Calendar className="h-3 w-3" />
              <span>{item.date}</span>
            </div>
            <div className="text-xs font-semibold text-white">{item.title}</div>
            {item.detail && <div className="text-[11px] text-slate-400">{item.detail}</div>}
          </div>
        ))}
      </div>
    </div>
  );
}
