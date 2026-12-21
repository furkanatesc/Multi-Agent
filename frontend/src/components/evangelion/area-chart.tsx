"use client";

import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import "./styles/evangelion-area-chart.css";

/**
 * EvaAreaChart: an area chart card in the manner of shadcn/ui's area charts
 * (natural, linear and step curves; stacked and expanded; axes, legend,
 * tooltip, range toggle), drawn in plain SVG so every theme restyles it from
 * CSS (app/ui/evangelion/evangelion-area-chart.css). Series colours come from
 * tones, never from props, so Original, Modern and Mono stay in their palettes.
 */

export type AreaTone = "amber" | "red" | "blue" | "mint" | "grey";
export type AreaCurve = "natural" | "linear" | "step";

export interface AreaSeries {
  key: string;
  label: string;
  tone?: AreaTone;
}

export type AreaDatum = Record<string, number | string>;

export interface EvaAreaChartProps {
  data: AreaDatum[];
  /** the field holding the x label */
  xKey: string;
  series: AreaSeries[];
  curve?: AreaCurve;
  /** areas sit on top of each other */
  stacked?: boolean;
  /** stacked and scaled to 100% at every x */
  expanded?: boolean;
  /** y axis with ticks; the x axis is always labelled */
  axes?: boolean;
  legend?: boolean;
  /** svg plot height, px */
  height?: number;
  title?: string;
  titleJp?: string;
  description?: string;
  /** a line under the chart, e.g. "Trending up by 5.2% this month" */
  footer?: ReactNode;
  footerNote?: ReactNode;
  /** a range toggle in the header; each keeps the last `points` rows */
  ranges?: { label: string; points: number }[];
  formatX?: (v: number | string) => string;
  formatY?: (v: number) => string;
  className?: string;
}

export type Pt = [number, number];

// monotone cubic (Fritsch-Carlson): smooth, never overshoots the data
function monotonePath(p: Pt[]): string {
  const n = p.length;
  if (n < 2) return "";
  if (n === 2) return `M${p[0][0]},${p[0][1]}L${p[1][0]},${p[1][1]}`;
  const dx: number[] = [], m: number[] = [];
  for (let i = 0; i < n - 1; i++) {
    dx.push(p[i + 1][0] - p[i][0]);
    m.push((p[i + 1][1] - p[i][1]) / (dx[i] || 1));
  }
  const t: number[] = [m[0]];
  for (let i = 1; i < n - 1; i++) t.push(m[i - 1] * m[i] <= 0 ? 0 : (m[i - 1] + m[i]) / 2);
  t.push(m[n - 2]);
  for (let i = 0; i < n - 1; i++) {
    if (m[i] === 0) { t[i] = 0; t[i + 1] = 0; continue; }
    const a = t[i] / m[i], b = t[i + 1] / m[i], h = a * a + b * b;
    if (h > 9) { const k = 3 / Math.sqrt(h); t[i] = k * a * m[i]; t[i + 1] = k * b * m[i]; }
  }
  let d = `M${p[0][0].toFixed(1)},${p[0][1].toFixed(1)}`;
  for (let i = 0; i < n - 1; i++) {
    const h = dx[i] / 3;
    d += `C${(p[i][0] + h).toFixed(1)},${(p[i][1] + t[i] * h).toFixed(1)} ${(p[i + 1][0] - h).toFixed(1)},${(p[i + 1][1] - t[i + 1] * h).toFixed(1)} ${p[i + 1][0].toFixed(1)},${p[i + 1][1].toFixed(1)}`;
  }
  return d;
}

export function linePath(p: Pt[], curve: AreaCurve): string {
  if (curve === "natural") return monotonePath(p);
  if (curve === "step") {
    let d = `M${p[0][0].toFixed(1)},${p[0][1].toFixed(1)}`;
    for (let i = 1; i < p.length; i++) {
      const mx = (p[i - 1][0] + p[i][0]) / 2;
      d += `H${mx.toFixed(1)}V${p[i][1].toFixed(1)}`;
    }
    return d + `H${p[p.length - 1][0].toFixed(1)}`;
  }
  return p.map((q, i) => `${i ? "L" : "M"}${q[0].toFixed(1)},${q[1].toFixed(1)}`).join("");
}

// the area between an upper line and a lower line, both left to right
function bandPath(top: Pt[], base: Pt[], curve: AreaCurve): string {
  const up = linePath(top, curve);
  const back = linePath([...base].reverse(), curve).replace(/^M/, "L");
  return `${up}${back}Z`;
}

export const niceMax = (v: number) => {
  if (v <= 0) return 1;
  const e = Math.pow(10, Math.floor(Math.log10(v)));
  const f = v / e;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * e;
};

export function EvaAreaChart({
  data,
  xKey,
  series,
  curve = "natural",
  stacked = false,
  expanded = false,
  axes = false,
  legend = false,
  height = 220,
  title,
  titleJp,
  description,
  footer,
  footerNote,
  ranges,
  formatX = (v) => String(v),
  formatY = (v) => (Math.abs(v) >= 1000 ? `${(v / 1000).toFixed(1)}k` : String(Math.round(v))),
  className,
}: EvaAreaChartProps) {
  const plotRef = useRef<HTMLDivElement | null>(null);
  const [width, setWidth] = useState(560);
  const [hover, setHover] = useState<number | null>(null);
  const [range, setRange] = useState(ranges ? ranges[0].points : 0);

  useEffect(() => {
    const el = plotRef.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setWidth(Math.max(240, Math.round(e.contentRect.width))));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const rows = useMemo(() => (range ? data.slice(-range) : data), [data, range]);
  const stack = stacked || expanded;

  const geo = useMemo(() => {
    const padL = axes ? 40 : 8, padR = 8, padT = 10, padB = 26;
    const W = width, H = height;
    const iw = W - padL - padR, ih = H - padT - padB;
    const n = rows.length;
    const xs = rows.map((_, i) => padL + (n > 1 ? (i * iw) / (n - 1) : iw / 2));
    // per row: cumulative bottoms/tops for each series
    const vals = rows.map((r) => series.map((s) => Number(r[s.key]) || 0));
    const tot = vals.map((v) => v.reduce((a, b) => a + b, 0));
    let max = 0;
    vals.forEach((v, i) => { max = Math.max(max, stack ? tot[i] : Math.max(...v)); });
    const ymax = expanded ? 1 : niceMax(max * 1.05);
    const y = (v: number) => padT + ih - (v / ymax) * ih;
    const bands = series.map((_, k) => {
      const top: Pt[] = [], base: Pt[] = [];
      vals.forEach((v, i) => {
        const scale = expanded ? 1 / (tot[i] || 1) : 1;
        const below = stack ? v.slice(0, k).reduce((a, b) => a + b, 0) * scale : 0;
        top.push([xs[i], y(below + v[k] * scale)]);
        base.push([xs[i], y(below)]);
      });
      return { top, base };
    });
    const ticks = Array.from({ length: 5 }, (_, i) => (ymax * i) / 4);
    const every = Math.max(1, Math.ceil(n / Math.max(2, Math.floor(iw / 72))));
    return { W, H, padL, padT, ih, iw, xs, y, ticks, bands, vals, tot, every };
  }, [rows, series, width, height, axes, stack, expanded]);

  const onMove = (e: React.PointerEvent<SVGSVGElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    const x = e.clientX - r.left;
    let best = 0, bd = Infinity;
    geo.xs.forEach((gx, i) => { const d = Math.abs(gx - x); if (d < bd) { bd = d; best = i; } });
    setHover(best);
  };

  const hx = hover != null ? geo.xs[hover] : 0;
  const tipLeft = hover != null && hx > geo.W * 0.62;

  return (
    <div className={["eu-ac", className].filter(Boolean).join(" ")}>
      {(title || ranges) && (
        <div className="eu-ac-head">
          <div className="eu-ac-titles">
            {title && (
              <div className="eu-ac-title">
                {title}
                {titleJp && <span className="eu-ac-jp">{titleJp}</span>}
              </div>
            )}
            {description && <div className="eu-ac-desc">{description}</div>}
          </div>
          {ranges && (
            <div className="eu-ac-ranges" role="group" aria-label="Range">
              {ranges.map((r) => (
                <button
                  key={r.label}
                  type="button"
                  className="eu-ac-range"
                  aria-pressed={range === r.points}
                  onClick={() => setRange(r.points)}
                >
                  {r.label}
                </button>
              ))}
            </div>
          )}
        </div>
      )}
      <div className="eu-ac-plot" ref={plotRef}>
        <svg
          width={geo.W}
          height={geo.H}
          viewBox={`0 0 ${geo.W} ${geo.H}`}
          data-bloom
          onPointerMove={onMove}
          onPointerLeave={() => setHover(null)}
          role="img"
          aria-label={title ?? "Area chart"}
        >
          {geo.ticks.map((t, i) => (
            <line key={i} className="eu-ac-grid" x1={geo.padL} x2={geo.W - 8} y1={geo.y(t)} y2={geo.y(t)} />
          ))}
          {axes &&
            geo.ticks.map((t, i) => (
              <text key={i} className="eu-ac-tick" x={geo.padL - 8} y={geo.y(t)} textAnchor="end" dominantBaseline="central">
                {expanded ? `${Math.round(t * 100)}%` : formatY(t)}
              </text>
            ))}
          {rows.map((r, i) =>
            i % geo.every === 0 ? (
              <text key={i} className="eu-ac-tick" x={geo.xs[i]} y={geo.H - 8} textAnchor={i === 0 ? "start" : "middle"}>
                {formatX(r[xKey])}
              </text>
            ) : null,
          )}
          {geo.bands.map((b, k) => (
            <g key={series[k].key} className="eu-ac-series" data-tone={series[k].tone ?? (["amber", "blue", "red", "mint"] as AreaTone[])[k % 4]}>
              <path className="eu-ac-area" d={bandPath(b.top, b.base, curve)} />
              <path className="eu-ac-line" d={linePath(b.top, curve)} />
            </g>
          ))}
          {hover != null && (
            <g className="eu-ac-cursor">
              <line x1={hx} x2={hx} y1={geo.padT} y2={geo.padT + geo.ih} />
              {geo.bands.map((b, k) => (
                <circle key={k} cx={hx} cy={b.top[hover][1]} r={3.5} data-tone={series[k].tone ?? (["amber", "blue", "red", "mint"] as AreaTone[])[k % 4]} />
              ))}
            </g>
          )}
        </svg>
        {hover != null && (
          <div
            className="eu-ac-tip"
            style={tipLeft ? { right: geo.W - hx + 12 } : { left: hx + 12 }}
          >
            <div className="eu-ac-tip-x">{formatX(rows[hover][xKey])}</div>
            {series.map((s, k) => (
              <div key={s.key} className="eu-ac-tip-row" data-tone={s.tone ?? (["amber", "blue", "red", "mint"] as AreaTone[])[k % 4]}>
                <i />
                <span>{s.label}</span>
                <b>{expanded ? `${Math.round((geo.vals[hover][k] / (geo.tot[hover] || 1)) * 100)}%` : formatY(geo.vals[hover][k])}</b>
              </div>
            ))}
          </div>
        )}
      </div>
      {legend && (
        <div className="eu-ac-legend">
          {series.map((s, k) => (
            <span key={s.key} data-tone={s.tone ?? (["amber", "blue", "red", "mint"] as AreaTone[])[k % 4]}>
              <i />
              {s.label}
            </span>
          ))}
        </div>
      )}
      {(footer || footerNote) && (
        <div className="eu-ac-foot">
          {footer && <div className="eu-ac-foot-main">{footer}</div>}
          {footerNote && <div className="eu-ac-foot-note">{footerNote}</div>}
        </div>
      )}
    </div>
  );
}

/* ---------------------------------------------------------------------------
   Sample data: unit telemetry, deterministic so stills match run to run.
   --------------------------------------------------------------------------- */
export const AREA_MONTHS: AreaDatum[] = [
  { month: "JAN", sync: 186, field: 80, load: 42 },
  { month: "FEB", sync: 305, field: 200, load: 66 },
  { month: "MAR", sync: 237, field: 120, load: 51 },
  { month: "APR", sync: 73, field: 190, load: 88 },
  { month: "MAY", sync: 209, field: 130, load: 57 },
  { month: "JUN", sync: 214, field: 140, load: 73 },
];

export function areaDays(n = 90, seed = 7): AreaDatum[] {
  let a = seed >>> 0;
  const rnd = () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
  const out: AreaDatum[] = [];
  let i1 = 220, e1 = 160;
  for (let d = 0; d < n; d++) {
    i1 = Math.max(60, i1 + (rnd() - 0.48) * 90 + Math.sin(d / 6) * 25);
    e1 = Math.max(40, e1 + (rnd() - 0.5) * 70 + Math.cos(d / 9) * 18);
    out.push({ day: `D-${String(n - d).padStart(2, "0")}`, internal: Math.round(i1), external: Math.round(e1) });
  }
  return out;
}
