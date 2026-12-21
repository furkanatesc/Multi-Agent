"use client";

import { useEffect, useId, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { niceMax, type AreaDatum, type AreaSeries, type AreaTone } from "./area-chart";
import "./styles/evangelion-charts.css";

/**
 * EvaBarChart: a bar chart card from EvaAreaChart's family.
 *
 * One markup, two readings, chosen by the theme's CSS
 * (app/ui/evangelion/evangelion-charts.css):
 *
 * - Original draws the energy plate: the bars merge into one stepped green
 *   silhouette, square to the axes, highlighted columns become stacks of amber
 *   capsules, an amber tick ruler runs along the top, dotted vertical guides
 *   stand behind, a mint tick ruler sits underneath, and the title and status
 *   lines sit in thick rounded outline boxes.
 * - Modern and Mono draw a shadcn-style bar chart card: separate rounded bars,
 *   a quiet grid, x labels, and the status lines as small badges.
 *
 * Series colours come from tones, never from props. With warn and alert set,
 * a column past a threshold turns amber, then red (in Mono: brighter); with
 * spike, every column surges to a multiple of its value and the bars animate
 * there in under a second.
 */

export interface BarStatus {
  label: string;
  value: string;
  tone?: "amber" | "red" | "mint";
}

export interface EvaBarChartProps {
  data: AreaDatum[];
  xKey: string;
  /** stacked bottom to top in order */
  series: AreaSeries[];
  /** column indices drawn as amber capsule stacks (Original) or accent bars (Modern, Mono) */
  highlight?: number[];
  /** a column total at or past this turns amber */
  warn?: number;
  /** a column total at or past this turns red */
  alert?: number;
  /** Spike: the columns slam up left to right in about 300 ms, each striking
   *  white as it lands at 94% to 106% of the plot (past the ceiling is
   *  clipped), then keep jittering like live data while the alert columns
   *  flash, until it is reset.
   *  Pass false (rather than leaving it out) to draw the calm scale the spike
   *  needs before it happens. */
  spike?: boolean;
  /** headroom for the spike: the tallest resting column sits at 1/spikeScale
   *  of the plot (default 2.8, about a third) */
  spikeScale?: number;
  /** status lines in the header, e.g. { label: "RADIATION", value: "NEGATIVE" } */
  status?: BarStatus[];
  /** outlined tags under the plot */
  tags?: string[];
  /** y axis with ticks */
  axes?: boolean;
  legend?: boolean;
  height?: number;
  title?: string;
  titleJp?: string;
  description?: string;
  footer?: ReactNode;
  footerNote?: ReactNode;
  ranges?: { label: string; points: number }[];
  formatX?: (v: number | string) => string;
  formatY?: (v: number) => string;
  className?: string;
}

const TONES: AreaTone[] = ["mint", "blue", "amber", "red"];

/** spike timing, ms: each column's straight rise, the spread of the
 *  left-to-right cascade across the chart, the white strike on impact, and
 *  how often a landed column moves */
const SPIKE_RISE = 150;
const SPIKE_SPREAD = 150;
const SPIKE_STRIKE = 40;
const SPIKE_JITTER_MS = 83;
const REST = { phase: "rest", t: 0, tick: 0 } as const;
/** a repeatable 0..1 per column per tick; tick 0 is the landing itself */
const jitter = (i: number, tick: number) => {
  if (!tick) return 0.5;
  const x = Math.sin(i * 12.9898 + tick * 78.233) * 43758.5453;
  return x - Math.floor(x);
};
const GRADIENTS: AreaTone[] = ["mint", "blue", "amber", "red", "grey"];
const toneOf = (s: AreaSeries, k: number) => s.tone ?? TONES[k % TONES.length];

export function EvaBarChart({
  data,
  xKey,
  series,
  highlight = [],
  warn,
  alert,
  spike,
  spikeScale = 2.8,
  status,
  tags,
  axes = false,
  legend = false,
  height = 240,
  title,
  titleJp,
  description,
  footer,
  footerNote,
  ranges,
  formatX = (v) => String(v),
  formatY = (v) => (Math.abs(v) >= 1000 ? `${(v / 1000).toFixed(1)}k` : String(Math.round(v))),
  className,
}: EvaBarChartProps) {
  const uid = useId().replace(/:/g, "");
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

  // The spike's clock. "rise": the columns go up one after another, left to
  // right, each in a straight line, and its top strikes white for a frame as it hits;
  // "live": once landed they keep moving a few percent every 2 to 3 frames,
  // like live data. JavaScript drives the heights through all of it so the
  // readouts count up with the columns; CSS only eases them back down.
  const cols = rows.length;
  const stagger = Math.min(26, SPIKE_SPREAD / Math.max(1, cols - 1));
  const [clock, setClock] = useState<{ phase: "rest" | "rise" | "live"; t: number; tick: number }>(REST);
  useEffect(() => {
    let raf = 0;
    let iv = 0;
    if (!spike) {
      raf = requestAnimationFrame(() => setClock(REST));
      return () => cancelAnimationFrame(raf);
    }
    const live = () => {
      setClock({ phase: "live", t: Infinity, tick: 0 });
      let tick = 0;
      iv = window.setInterval(() => setClock({ phase: "live", t: Infinity, tick: ++tick }), SPIKE_JITTER_MS);
    };
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      raf = requestAnimationFrame(() => setClock({ phase: "live", t: Infinity, tick: 0 }));
      return () => cancelAnimationFrame(raf);
    }
    const t0 = performance.now();
    const end = (cols - 1) * stagger + SPIKE_RISE + SPIKE_STRIKE;
    const frame = () => {
      const t = performance.now() - t0;
      if (t >= end) return live();
      setClock({ phase: "rise", t, tick: 0 });
      raf = requestAnimationFrame(frame);
    };
    raf = requestAnimationFrame(frame);
    return () => {
      cancelAnimationFrame(raf);
      window.clearInterval(iv);
    };
  }, [spike, cols, stagger]);
  const offset = data.length - rows.length;
  const hi = useMemo(() => new Set(highlight.map((i) => i - offset)), [highlight, offset]);

  const geo = useMemo(() => {
    const padL = axes ? 40 : 6, padR = 6, padT = 6, padB = 40;
    const W = width, H = height;
    const iw = W - padL - padR, ih = H - padT - padB;
    const base = padT + ih;
    const n = rows.length;
    const band = iw / Math.max(1, n);
    const base0 = rows.map((r) => series.map((s) => Number(r[s.key]) || 0));
    // spike mode (spike is set, true or false): a calm scale where the tallest
    // resting column sits at 1/spikeScale of the plot; the spike slams every
    // column to 92% to 100% of it, and the tallest past the ceiling, clipped
    const sum = (v: number[]) => v.reduce((a, b) => a + b, 0);
    const baseTot = base0.map(sum);
    const spiking = spike !== undefined;
    const ymax = spiking ? Math.max(1, ...baseTot) * Math.max(1.2, spikeScale) : niceMax(Math.max(1, ...baseTot) * 1.08);
    // where each column lands: 94% to 106% of the plot, so some punch
    // through the ceiling (clipped) and some stop just under it
    const reach = (i: number) => 0.94 + ((i * 37) % 11) / 80;
    const goal = baseTot.map((_, i) => reach(i) * ymax);
    const progress = (i: number) =>
      clock.phase === "live" ? 1 : clock.phase === "rise" ? Math.min(1, Math.max(0, (clock.t - i * stagger) / SPIKE_RISE)) : 0;
    const now = baseTot.map((b, i) => {
      if (!spike || clock.phase === "rest") return b;
      if (clock.phase === "rise") return b + (goal[i] - b) * progress(i);
      return goal[i] * (1 + (jitter(i, clock.tick) - 0.5) * 0.07);
    });
    const vals = base0.map((v, i) =>
      now[i] === baseTot[i] ? v : v.map((q) => (baseTot[i] ? (q * now[i]) / baseTot[i] : now[i] / v.length)),
    );
    const tot = vals.map(sum);
    // live columns keep their landed level, so the jitter never restarts the flash
    const shown = spike && clock.phase === "live" ? goal : tot;
    const level = (i: number): "warn" | "alert" | undefined =>
      alert != null && shown[i] >= alert ? "alert" : warn != null && shown[i] >= warn ? "warn" : undefined;
    const strike = (i: number) => {
      const since = clock.t - (i * stagger + SPIKE_RISE);
      return !!spike && clock.phase === "rise" && since >= 0 && since < SPIKE_STRIKE;
    };
    const y = (v: number) => base - (v / ymax) * ih;
    const x0 = (i: number) => padL + i * band;

    // shadcn bars: one rect per series per column, stacked
    const bars = vals.map((v, i) => {
      let acc = 0;
      return v.map((val) => {
        const r = { x: x0(i) + band * 0.16, w: band * 0.68, y: y(acc + val), h: y(acc) - y(acc + val) };
        acc += val;
        return r;
      });
    });

    // the energy plate: columns that touch, so the tops read as one stepped
    // silhouette; highlighted columns are left empty for the capsules
    const plate = vals.flatMap((v, i) => {
      if (hi.has(i)) return [];
      let acc = 0;
      return v.map((val, k) => {
        const r = { i, k, x: x0(i) - 0.3, w: band + 0.6, y: y(acc + val), h: y(acc) - y(acc + val) };
        acc += val;
        return r;
      });
    });

    const CAP = 15;
    const caps = [...hi]
      .filter((i) => i >= 0 && i < n)
      .map((i) => {
        const count = Math.max(1, Math.round((tot[i] / ymax) * (ih / CAP)));
        return {
          i,
          pills: Array.from({ length: count }, (_, j) => ({
            x: x0(i) + band * 0.06,
            w: band * 0.88,
            y: base - (j + 1) * CAP + 2,
            h: CAP - 4,
          })),
        };
      });

    // the rulers
    const topTicks = Array.from({ length: Math.floor(iw / 9) }, (_, j) => ({
      x: padL + 4 + j * 9,
      major: j % 6 === 0,
      skip: j % 12 === 11,
    }));
    const axisTicks = Array.from({ length: Math.floor(iw / 6) + 1 }, (_, j) => ({
      x: padL + j * 6,
      major: j % 5 === 0,
    }));
    const guides = Array.from({ length: Math.ceil(iw / 36) + 2 }, (_, j) => padL + j * 36);

    const yTicks = Array.from({ length: 5 }, (_, i) => (ymax * i) / 4);
    const every = Math.max(1, Math.ceil(n / Math.max(2, Math.floor(iw / 56))));
    // the columns hitting the ceiling this frame: a white cap where each one lands
    const impacts = tot.map((_, i) => i).filter(strike);
    const ceilingHit = impacts.length > 0;
    return { W, H, padL, padT, iw, ih, base, band, x0, y, bars, plate, level, impacts, ceilingHit, caps, topTicks, axisTicks, guides, yTicks, every, vals, n };
  }, [rows, series, width, height, axes, hi, warn, alert, spike, spikeScale, clock, stagger]);

  const onMove = (e: React.PointerEvent<SVGSVGElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    const i = Math.floor((e.clientX - r.left - geo.padL) / geo.band);
    setHover(i >= 0 && i < geo.n ? i : null);
  };

  const hx = hover != null ? geo.x0(hover) + geo.band / 2 : 0;
  const tipLeft = hover != null && hx > geo.W * 0.62;

  return (
    <div className={["eu-ac eu-bc", className].filter(Boolean).join(" ")} data-spike={spike ? "" : undefined}>
      {(title || ranges || status) && (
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
          key={range}
          width={geo.W}
          height={geo.H}
          viewBox={`0 0 ${geo.W} ${geo.H}`}
          data-bloom
          onPointerMove={onMove}
          onPointerLeave={() => setHover(null)}
          role="img"
          aria-label={title ?? "Bar chart"}
        >
          <defs>
            <clipPath id={`${uid}-clip`}>
              <rect x={geo.padL} y={0} width={geo.iw} height={geo.base} />
            </clipPath>
            {GRADIENTS.map((tone) => (
              <linearGradient key={tone} id={`${uid}-${tone}`} x1="0" y1="0" x2="0" y2="1">
                <stop offset="0" className="eu-bc-stop-top" data-tone={tone} />
                <stop offset="1" className="eu-bc-stop-low" data-tone={tone} />
              </linearGradient>
            ))}
          </defs>

          {geo.yTicks.map((t, i) => (
            <line key={i} className="eu-ac-grid" x1={geo.padL} x2={geo.W - 6} y1={geo.y(t)} y2={geo.y(t)} />
          ))}
          {axes &&
            geo.yTicks.map((t, i) => (
              <text key={i} className="eu-ac-tick" x={geo.padL - 8} y={geo.y(t)} textAnchor="end" dominantBaseline="central">
                {formatY(t)}
              </text>
            ))}

          {hover != null && (
            <rect className="eu-bc-hover" x={geo.x0(hover)} y={geo.padT} width={geo.band} height={geo.ih} />
          )}

          {/* shadcn bars (Modern, Mono) */}
          <g className="eu-bc-bars">
            {geo.bars.map((col, i) =>
              col.map((b, k) => (
                <rect
                  key={`${i}-${k}`}
                  className="eu-bc-bar"
                  data-tone={hi.has(i) ? "amber" : toneOf(series[k], k)}
                  data-level={geo.level(i)}
                  data-top={k === col.length - 1 ? "" : undefined}
                  x={b.x}
                  width={b.w}
                  rx={k === col.length - 1 ? 4 : 0}
                  style={{ y: b.y, height: Math.max(0, b.h), "--i": i } as CSSProperties}
                />
              )),
            )}
            {geo.impacts.map((i) => (
              <rect key={`hit-${i}`} className="eu-bc-impact" x={geo.bars[i][0].x} width={geo.bars[i][0].w} y={0} height={geo.padT + geo.ih * 0.08} />
            ))}
          </g>

          {/* the energy plate (Original) */}
          <g className="eu-bc-plate" clipPath={`url(#${uid}-clip)`}>
            <g>
              <g className="eu-bc-guides">
                {geo.guides.map((gx) => (
                  <line key={gx} x1={gx} x2={gx} y1={geo.padT + 16} y2={geo.base} />
                ))}
              </g>
              <g className="eu-bc-ruler">
                {geo.topTicks.map((t) =>
                  t.skip ? null : (
                    <line key={t.x} data-major={t.major ? "" : undefined} x1={t.x} x2={t.x} y1={geo.padT} y2={geo.padT + (t.major ? 11 : 8)} />
                  ),
                )}
              </g>
              <g className="eu-bc-rise">
                {geo.plate.map((c) => {
                  const lv = geo.level(c.i);
                  const tone = lv === "alert" ? "red" : lv === "warn" ? "amber" : toneOf(series[c.k], c.k);
                  return (
                    <rect
                      key={`${c.i}-${c.k}`}
                      className="eu-bc-step"
                      data-level={lv}
                      x={c.x}
                      width={c.w}
                      fill={`url(#${uid}-${tone})`}
                      style={{ y: c.y, height: Math.max(0, c.h), "--i": c.i } as CSSProperties}
                    />
                  );
                })}
              </g>
              {geo.impacts.map((i) => (
                <rect key={`hit-${i}`} className="eu-bc-impact" x={geo.x0(i) - 0.3} width={geo.band + 0.6} y={0} height={geo.padT + geo.ih * 0.08} />
              ))}
              <g className="eu-bc-caps">
                {geo.caps.map((c) =>
                  c.pills.map((p, j) => (
                    <rect
                      key={`${c.i}-${j}`}
                      className="eu-bc-cap"
                      x={p.x}
                      y={p.y}
                      width={p.w}
                      height={p.h}
                      rx={p.h / 2}
                      style={{ "--j": j } as CSSProperties}
                    />
                  )),
                )}
              </g>
            </g>
          </g>

          {/* the ceiling the spike punches through: it shows with spike set and flashes as the columns hit */}
          {spike !== undefined && (
            <line
              className="eu-bc-ceiling"
              data-hit={geo.ceilingHit ? "" : undefined}
              x1={geo.padL}
              x2={geo.padL + geo.iw}
              y1={geo.padT}
              y2={geo.padT}
            />
          )}

          {/* the floor: a mint tick ruler (Original), a hairline (Modern, Mono) */}
          <g className="eu-bc-axis">
            <line className="eu-bc-axis-line" x1={geo.padL} x2={geo.padL + geo.iw} y1={geo.base + 1} y2={geo.base + 1} />
            <line className="eu-bc-axis-line2" x1={geo.padL} x2={geo.padL + geo.iw} y1={geo.base + 12} y2={geo.base + 12} />
            {geo.axisTicks.map((t) => (
              <line
                key={t.x}
                className="eu-bc-axis-tick"
                data-major={t.major ? "" : undefined}
                x1={t.x}
                x2={t.x}
                y1={geo.base + (t.major ? 2 : 5)}
                y2={geo.base + (t.major ? 12 : 9)}
              />
            ))}
          </g>
          {rows.map((r, i) =>
            i % geo.every === 0 ? (
              <text key={i} className="eu-ac-tick eu-bc-xlabel" x={geo.x0(i) + geo.band / 2} y={geo.H - 8} textAnchor="middle">
                {formatX(r[xKey])}
              </text>
            ) : null,
          )}
        </svg>
        {hover != null && (
          <div className="eu-ac-tip" style={tipLeft ? { right: geo.W - hx + 12 } : { left: hx + 12 }}>
            <div className="eu-ac-tip-x">{formatX(rows[hover][xKey])}</div>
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
      {tags && tags.length > 0 && (
        <ul className="eu-chart-tags">
          {tags.map((t) => (
            <li key={t}>{t}</li>
          ))}
        </ul>
      )}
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

/** Sample: hourly output across a shift, two stacked sources. */
export const BAR_SHIFT: AreaDatum[] = [
  { hour: "00", core: 62, aux: 18 },
  { hour: "01", core: 70, aux: 22 },
  { hour: "02", core: 58, aux: 30 },
  { hour: "03", core: 84, aux: 24 },
  { hour: "04", core: 96, aux: 20 },
  { hour: "05", core: 74, aux: 26 },
  { hour: "06", core: 66, aux: 34 },
  { hour: "07", core: 104, aux: 28 },
  { hour: "08", core: 88, aux: 30 },
  { hour: "09", core: 78, aux: 22 },
  { hour: "10", core: 112, aux: 26 },
  { hour: "11", core: 98, aux: 34 },
  { hour: "12", core: 82, aux: 28 },
  { hour: "13", core: 120, aux: 24 },
];
