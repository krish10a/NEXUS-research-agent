"use client";

import dynamic from "next/dynamic";
import { useEffect, useRef, useState } from "react";

interface ChartSeries {
  name?: string;
  label?: string;
  values?: number[];
  data?: number[];
}

interface ChartKVItem {
  label?: string;
  name?: string;
  value?: number | string;
  count?: number | string;
}

interface RawChartSpec {
  type?: string;
  chartType?: string;
  title?: string;
  labels?: string[];
  series?: ChartSeries[];
  items?: ChartKVItem[];
  metrics?: ChartKVItem[];
  data?: {
    labels?: string[];
    values?: number[];
    datasets?: ChartSeries[];
  };
  options?: {
    indexAxis?: string;
  };
}

interface NormalizedChart {
  kind: "bar" | "line" | "pie" | "radar";
  title: string;
  labels: string[];
  series: { name: string; values: number[] }[];
  horizontal: boolean;
}

const PALETTE = ["#38bdf8", "#22d3ee", "#818cf8", "#34d399", "#fbbf24", "#f472b6"];

function parseNumeric(v: unknown): number {
  if (typeof v === "number" && !Number.isNaN(v)) return v;
  if (typeof v === "string") {
    const cleaned = v.replace(/[^0-9.-]/g, "");
    const num = Number(cleaned);
    return Number.isNaN(num) ? 0 : num;
  }
  return 0;
}

function normalizeChart(raw: RawChartSpec): NormalizedChart {
  const rawKind = (raw.chartType ?? raw.type ?? "bar").toLowerCase();
  const kind: NormalizedChart["kind"] =
    rawKind === "line" || rawKind === "pie" || rawKind === "radar" ? rawKind : "bar";

  let labels: string[] = [];
  let series: { name: string; values: number[] }[] = [];

  if (Array.isArray(raw.labels) && Array.isArray(raw.series) && raw.series.length > 0) {
    labels = raw.labels.map(String);
    series = raw.series.map((s) => ({
      name: s.name ?? s.label ?? "Value",
      values: (Array.isArray(s.values) ? s.values : s.data ?? []).map(parseNumeric),
    }));
  } else if (raw.data && Array.isArray(raw.data.labels)) {
    labels = raw.data.labels.map(String);
    if (Array.isArray(raw.data.datasets) && raw.data.datasets.length > 0) {
      series = raw.data.datasets.map((d) => ({
        name: d.name ?? d.label ?? "Value",
        values: (Array.isArray(d.data) ? d.data : d.values ?? []).map(parseNumeric),
      }));
    } else if (Array.isArray(raw.data.values)) {
      series = [{ name: "Value", values: raw.data.values.map(parseNumeric) }];
    }
  } else {
    const kv = Array.isArray(raw.items) && raw.items.length > 0
      ? raw.items
      : Array.isArray(raw.metrics) && raw.metrics.length > 0
        ? raw.metrics
        : [];
    if (kv.length > 0) {
      labels = kv.map((it) => String(it.label ?? it.name ?? "Item"));
      series = [
        {
          name: "Value",
          values: kv.map((it) => parseNumeric(it.value ?? it.count ?? 0)),
        },
      ];
    }
  }

  const maxLabelLen = labels.reduce((acc, l) => Math.max(acc, l.length), 0);
  const horizontal =
    kind === "bar" && (raw.options?.indexAxis === "y" || (labels.length > 0 && maxLabelLen > 18));

  return {
    kind,
    title: raw.title ?? "Data Breakdown",
    labels,
    series: series.length > 0 ? series : [{ name: "Value", values: [] }],
    horizontal,
  };
}

function SvgFallbackBars({ chart }: { chart: NormalizedChart }) {
  const vals = chart.series[0]?.values ?? [];
  const maxVal = Math.max(1, ...vals);
  return (
    <div className="space-y-2.5 py-2">
      {chart.labels.map((lbl, idx) => {
        const v = vals[idx] ?? 0;
        const pct = Math.max(3, Math.round((v / maxVal) * 100));
        return (
          <div key={idx} className="space-y-1">
            <div className="flex justify-between text-[11px] text-slate-300">
              <span>{lbl}</span>
              <span className="font-semibold text-cyan-300 tabular-nums">{v}</span>
            </div>
            <div className="h-3 w-full rounded-full bg-slate-800/80 overflow-hidden">
              <div
                className="h-full rounded-full bg-gradient-to-r from-cyan-500 to-sky-400"
                style={{ width: `${pct}%` }}
              />
            </div>
          </div>
        );
      })}
    </div>
  );
}

function EChartInner({ chart }: { chart: NormalizedChart }) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const [fallback, setFallback] = useState(false);

  useEffect(() => {
    let disposed = false;
    let instance: { dispose: () => void; resize: () => void } | null = null;
    let ro: ResizeObserver | null = null;

    async function mount() {
      try {
        if (!hostRef.current) return;
        const echarts = await import("echarts/core");
        const { BarChart, LineChart, PieChart, RadarChart } = await import("echarts/charts");
        const { GridComponent, LegendComponent, TooltipComponent } = await import(
          "echarts/components"
        );
        const { CanvasRenderer } = await import("echarts/renderers");

        echarts.use([
          BarChart,
          LineChart,
          PieChart,
          RadarChart,
          GridComponent,
          TooltipComponent,
          LegendComponent,
          CanvasRenderer,
        ]);
        if (disposed || !hostRef.current) return;

        const ec = echarts.init(hostRef.current, undefined, { renderer: "canvas" });
        instance = ec;

        if (chart.kind === "pie") {
          const vals = chart.series[0]?.values ?? [];
          ec.setOption({
            color: PALETTE,
            tooltip: { trigger: "item", backgroundColor: "#0f172a", borderColor: "#334155" },
            legend: { bottom: 0, textStyle: { color: "#94a3b8", fontSize: 11 } },
            series: [
              {
                type: "pie",
                radius: ["42%", "70%"],
                data: chart.labels.map((name, i) => ({ name, value: vals[i] ?? 0 })),
                label: { color: "#e2e8f0", fontSize: 11 },
              },
            ],
          });
        } else if (chart.kind === "radar") {
          const maxVal = Math.max(1, ...chart.series.flatMap((s) => s.values));
          ec.setOption({
            color: PALETTE,
            tooltip: { backgroundColor: "#0f172a", borderColor: "#334155" },
            legend: { bottom: 0, textStyle: { color: "#94a3b8", fontSize: 11 } },
            radar: {
              indicator: chart.labels.map((name) => ({ name, max: Math.ceil(maxVal * 1.2) })),
              axisName: { color: "#cbd5e1", fontSize: 11 },
              splitLine: { lineStyle: { color: "#1e293b" } },
            },
            series: [
              {
                type: "radar",
                data: chart.series.map((s) => ({ name: s.name, value: s.values })),
              },
            ],
          });
        } else if (chart.horizontal) {
          ec.setOption({
            color: PALETTE,
            tooltip: { trigger: "axis", backgroundColor: "#0f172a", borderColor: "#334155" },
            grid: { left: 16, right: 32, top: 18, bottom: 28, containLabel: true },
            xAxis: {
              type: "value",
              axisLabel: { color: "#94a3b8", fontSize: 11 },
              splitLine: { lineStyle: { color: "#1e293b" } },
            },
            yAxis: {
              type: "category",
              data: chart.labels,
              axisLabel: { color: "#cbd5e1", fontSize: 11 },
              axisLine: { lineStyle: { color: "#334155" } },
            },
            series: chart.series.map((s) => ({
              name: s.name,
              type: "bar",
              barMaxWidth: 28,
              label: { show: true, position: "right", color: "#cbd5e1", fontSize: 11 },
              itemStyle: { borderRadius: [0, 5, 5, 0] },
              data: s.values,
            })),
          });
        } else {
          ec.setOption({
            color: PALETTE,
            tooltip: { trigger: "axis", backgroundColor: "#0f172a", borderColor: "#334155" },
            legend:
              chart.series.length > 1
                ? { bottom: 0, textStyle: { color: "#94a3b8", fontSize: 11 } }
                : undefined,
            grid: {
              left: 16,
              right: 16,
              top: 24,
              bottom: chart.series.length > 1 ? 42 : 28,
              containLabel: true,
            },
            xAxis: {
              type: "category",
              data: chart.labels,
              axisLabel: { color: "#94a3b8", fontSize: 11 },
              axisLine: { lineStyle: { color: "#334155" } },
            },
            yAxis: {
              type: "value",
              axisLabel: { color: "#94a3b8", fontSize: 11 },
              splitLine: { lineStyle: { color: "#1e293b" } },
            },
            series: chart.series.map((s) => ({
              name: s.name,
              type: chart.kind === "line" ? "line" : "bar",
              smooth: chart.kind === "line",
              barMaxWidth: 42,
              label:
                chart.kind === "bar"
                  ? { show: true, position: "top", color: "#cbd5e1", fontSize: 11 }
                  : undefined,
              itemStyle: chart.kind === "bar" ? { borderRadius: [5, 5, 0, 0] } : undefined,
              data: s.values,
            })),
          });
        }

        ro = new ResizeObserver(() => ec.resize());
        ro.observe(hostRef.current);
      } catch {
        if (!disposed) setFallback(true);
      }
    }

    mount();
    return () => {
      disposed = true;
      ro?.disconnect();
      instance?.dispose();
    };
  }, [chart]);

  if (fallback) {
    return <SvgFallbackBars chart={chart} />;
  }
  return <div ref={hostRef} className="w-full h-[320px]" style={{ width: "100%", height: 320 }} />;
}

const DynamicEChart = dynamic(() => Promise.resolve(EChartInner), { ssr: false });

export function NexusChart({ spec }: { spec: string }) {
  let parsed: RawChartSpec | null = null;
  try {
    parsed = JSON.parse(spec) as RawChartSpec;
  } catch {
    return (
      <pre className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs text-slate-300">
        {spec}
      </pre>
    );
  }

  const normalized = normalizeChart(parsed);
  if (normalized.labels.length === 0) return null;

  return (
    <div className="my-4 rounded-xl border border-slate-800 bg-[#0b121e] p-4 shadow-md">
      <div className="mb-2 flex items-center justify-between gap-2">
        <div className="text-xs font-semibold text-slate-200">{normalized.title}</div>
        <span className="rounded-full border border-slate-800 bg-slate-950 px-2 py-0.5 text-[10px] text-slate-400">
          {normalized.kind}
        </span>
      </div>
      <DynamicEChart chart={normalized} />
    </div>
  );
}
