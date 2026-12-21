"use client";

import { useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { linePath, niceMax, type AreaCurve, type AreaDatum, type AreaSeries, type AreaTone } from "./area-chart";
import type { BarStatus } from "./bar-chart";
import "./styles/evangelion-charts.css";

/**
 * EvaLineChart: a line chart card from EvaAreaChart's family.
 *
 * One markup, two readings, chosen by the theme's CSS
 * (app/ui/evangelion/evangelion-charts.css):
 *
 * - Original draws the monitor display: an amber ruler of signed ticks down
 *   the left, mint column rules with a field of + marks, an amber floor, the
 *   trace drawn in with a glow, and red outlined alarm boxes when a value
 *   reaches the limit.
 * - Modern and Mono draw a shadcn-style line chart card: horizontal grid,
 *   y and x labels, plain 2px lines, the alarm as a small destructive badge.
 */

export interface EvaLineChartProps {
  data: AreaDatum[];
  xKey: string;
  series: AreaSeries[];
  curve?: AreaCurve;
  /** a value line; reaching it raises the alarm boxes */
  limit?: number;
  /** alarm box words, shown while any value is at or past the limit */
  alarm?: string[];
  /** status lines in the header */
  status?: BarStatus[];
  /** y ticks (the ruler's labelled marks) */
  ticks?: number;
  /** fixed y maximum; defaults to a nice round number over the data */
  max?: number;
  /** dots on every point */
  dots?: boolean;
  legend?: boolean;
  height?: number;
  title?: string;
  titleJp?: string;
  description?: string;
  footer?: ReactNode;
  footerNote?: ReactNode;
  formatX?: (v: number | string) => string;
  formatY?: (v: number) => string;
  className?: string;
}

const TONES: AreaTone[] = ["amber", "mint", "blue", "red"];
const toneOf = (s: AreaSeries, k: number) => s.tone ?? TONES[k % TONES.length];

export function EvaLineChart({
  data,
  xKey,
  series,
  curve = "natural",
  limit,
  alarm = ["NEAR LIMIT", "DANGER"],
  status,
  ticks = 6,
  max,
  dots = false,
  legend = false,
  height = 260,
  title,
  titleJp,
  description,
  footer,
  footerNote,
  formatX = (v) => String(v),
  formatY = (v) =>
    Math.abs(v) >= 1000 ? `${(v / 1000).toFixed(1)}k` : Number.isInteger(v) ? String(v) : v.toFixed(1),
  className,
}: EvaLineChartProps) {
  const plotRef = useRef<HTMLDivElement | null>(null);
  const [width, setWidth] = useState(560);
  const [hover, setHover] = useState<number | null>(null);

  useEffect(() => {
    const el = plotRef.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setWidth(Math.max(240, Math.round(e.contentRect.width))));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const geo = useMemo(() => {
    const padL = 46, padR = 10, padT = 10, padB = 26;
    const W = width, H = height;
    const iw = W - padL - padR, ih = H - padT - padB;
    const base = padT + ih;
    const n = data.length;
    const xs = data.map((_, i) => padL + (n > 1 ? (i * iw) / (n - 1) : iw / 2));
    const vals = data.map((r) => series.map((s) => Number(r[s.key]) || 0));
    const top = max ?? niceMax(Math.max(1, limit ?? 0, ...vals.flat()) * 1.05);
    const y = (v: number) => base - (Math.min(v, top) / top) * ih;
    const lines = series.map((_, k) => vals.map((v, i) => [xs[i], y(v[k])] as [number, number]));
    const yTicks = Array.from({ length: ticks + 1 }, (_, i) => (top * i) / ticks);
    const minor = Array.from({ length: ticks * 4 + 1 }, (_, i) => base - (i * ih) / (ticks * 4));
    // column rules every quarter, + marks on the eighths
    const cols = Array.from({ length: 5 }, (_, i) => padL + (i * iw) / 4);
    const crossX = Array.from({ length: 8 }, (_, i) => padL + ((i + 0.5) * iw) / 8);
    const every = Math.max(1, Math.ceil(n / Math.max(2, Math.floor(iw / 64))));
    const tripped = limit != null && vals.some((v) => v.some((q) => q >= limit));
    return { W, H, padL, padT, iw, ih, base, xs, y, lines, yTicks, minor, cols, crossX, every, vals, tripped };
  }, [data, series, width, height, limit, ticks, max]);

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
    <div className={["eu-ac eu-lc", className].filter(Boolean).join(" ")}>
      {(title || status) && (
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
          {status && status.length > 0 && (
            <ul className="eu-chart-status" aria-label="Status">
              {status.map((s, i) => (
                <li key={s.label} data-tone={s.tone ?? "amber"} style={{ "--i": i } as CSSProperties}>
                  <span>{s.label}</span>
                  <b>{s.value}</b>
                </li>
              ))}
            </ul>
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
          aria-label={title ?? "Line chart"}
        >
          {/* horizontal grid (Modern, Mono) */}
          {geo.yTicks.map((t, i) => (
            <line key={i} className="eu-ac-grid eu-lc-row" x1={geo.padL} x2={geo.W - 10} y1={geo.y(t)} y2={geo.y(t)} />
          ))}
          {/* column rules and + field (Original) */}
          <g className="eu-lc-cols">
            {geo.cols.map((cx) => (
              <line key={cx} x1={cx} x2={cx} y1={geo.padT - 6} y2={geo.base} />
            ))}
          </g>
          <g className="eu-lc-cross">
            {geo.crossX.map((cx) =>
              geo.yTicks.slice(1).map((t) => {
                const cy = geo.y(t);
                return <path key={`${cx}-${t}`} d={`M${cx - 4},${cy}H${cx + 4}M${cx},${cy - 4}V${cy + 4}`} />;
              }),
            )}
          </g>
          {/* the ruler: signed ticks down the left */}
          <g className="eu-lc-ruler">
            <line className="eu-lc-ruler-spine" x1={geo.padL - 8} x2={geo.padL - 8} y1={geo.padT - 6} y2={geo.base} />
            {geo.minor.map((my, i) => (
              <line key={i} className="eu-lc-ruler-tick" x1={geo.padL - 12} x2={geo.padL - 8} y1={my} y2={my} />
            ))}
          </g>
          {geo.yTicks.map((t, i) => (
            <text key={i} className="eu-ac-tick eu-lc-ylabel" x={geo.padL - 14} y={geo.y(t)} textAnchor="end" dominantBaseline="central">
              {formatY(t)}
            </text>
          ))}
          <line className="eu-lc-floor" x1={geo.padL - 8} x2={geo.W - 10} y1={geo.base} y2={geo.base} />
          {data.map((r, i) =>
            i % geo.every === 0 ? (
              <text key={i} className="eu-ac-tick eu-lc-xlabel" x={geo.xs[i]} y={geo.H - 6} textAnchor={i === 0 ? "start" : "middle"}>
                {formatX(r[xKey])}
              </text>
            ) : null,
          )}

          {limit != null && (
            <line className="eu-lc-limit" x1={geo.padL} x2={geo.W - 10} y1={geo.y(limit)} y2={geo.y(limit)} />
          )}

          {geo.lines.map((pts, k) => (
            <g key={series[k].key} className="eu-ac-series" data-tone={toneOf(series[k], k)}>
              <path className="eu-lc-line" d={linePath(pts, curve)} pathLength={1} style={{ "--k": k } as CSSProperties} />
              {dots && pts.map(([px, py], i) => <circle key={i} className="eu-lc-dot" cx={px} cy={py} r={3} />)}
            </g>
          ))}

          {hover != null && (
            <g className="eu-ac-cursor">
              <line x1={hx} x2={hx} y1={geo.padT} y2={geo.base} />
              {geo.lines.map((pts, k) => (
                <circle key={k} cx={hx} cy={pts[hover][1]} r={3.5} data-tone={toneOf(series[k], k)} />
              ))}
            </g>
          )}
        </svg>
        <div className="eu-lc-alarm" aria-live="polite">
          {geo.tripped && alarm.map((a) => <span key={a}>{a}</span>)}
        </div>
        {hover != null && (
          <div className="eu-ac-tip" style={tipLeft ? { right: geo.W - hx + 12 } : { left: hx + 12 }}>
            <div className="eu-ac-tip-x">{formatX(data[hover][xKey])}</div>
            {series.map((s, k) => (
              <div key={s.key} className="eu-ac-tip-row" data-tone={toneOf(s, k)}>
                <i />
                <span>{s.label}</span>
                <b>{formatY(geo.vals[hover][k])}</b>
              </div>
            ))}
          </div>
        )}
      </div>
      {legend && (
        <div className="eu-ac-legend">
          {series.map((s, k) => (
            <span key={s.key} data-tone={toneOf(s, k)}>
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

/**
 * Sample: a link trace that climbs, holds high and unsteady, then falls away
 * in steps (Original's monitor reading), sampled on a 0 to 12 scale.
 */
export function lineTrace(n = 64, seed = 4): AreaDatum[] {
  let a = seed >>> 0;
  const rnd = () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
  const out: AreaDatum[] = [];
  for (let i = 0; i < n; i++) {
    const u = i / (n - 1);
    let v: number;
    if (u < 0.28) v = 0.3 + 10.5 * Math.pow(u / 0.28, 2.2);
    else if (u < 0.5) v = 9.2 + rnd() * 2.6;
    else if (u < 0.62) v = 10.6;
    else if (u < 0.72) v = 6.4;
    else if (u < 0.78) v = 6.1;
    else v = 0.6 + rnd() * 1.8 * (u < 0.92 ? 1 : 0.4);
    const ref = 4 + Math.sin(u * 9) * 1.4 + u * 1.5;
    out.push({ t: `T+${String(i).padStart(2, "0")}`, link: +v.toFixed(2), ref: +ref.toFixed(2) });
  }
  return out;
}

export const LINE_MONTHS: AreaDatum[] = [
  { month: "JAN", sync: 41, field: 28 },
  { month: "FEB", sync: 52, field: 34 },
  { month: "MAR", sync: 47, field: 39 },
  { month: "APR", sync: 63, field: 36 },
  { month: "MAY", sync: 58, field: 44 },
  { month: "JUN", sync: 71, field: 49 },
];
