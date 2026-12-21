"use client";

import { useEffect, useRef, type CSSProperties, type ReactNode } from "react";
import { markBloomCanvasDirty, registerBloomCanvas } from "./post-sync";
import { HARMONICS_SKIN, useEvaTheme, type HarmonicsSkin } from "./theme";
import "./styles/evangelion-waveform.css";

/** Colour overrides. Each one also reads from a CSS custom property on the root
 *  (shown in brackets), so a stylesheet can restyle the canvas without props.
 *  Precedence: this prop, then the CSS variable, then the theme's skin. */
export interface EvaWaveformColors {
  /** canvas fill, or "transparent" (--wf-bg) */
  background?: string;
  /** the crosshair marks (--wf-grid) */
  grid?: string;
  /** the dim carrier tube behind the signal (--wf-back) */
  carrier?: string;
  /** the signal tube: one colour, or three bands front to back (--wf-main-1/2/3) */
  signal?: string | [string, string, string];
  /** the offset tube, in and out of tolerance (--wf-offset, --wf-offset-alert) */
  offset?: string | [string, string];
  /** the reference tube shown when `reference` is on (--wf-ref-1/2) */
  reference?: string | [string, string];
  /** the top and bottom rails (--wf-rail) */
  rail?: string;
  /** tick marks and tick numbers (--wf-scale) */
  scale?: string;
}

export type EvaWaveformTone = "signal" | "offset" | "carrier" | "reference";

export interface EvaWaveformLegendItem {
  label: ReactNode;
  /** which tube the swatch borrows its colour from; default "signal" */
  tone?: EvaWaveformTone;
  /** an explicit swatch colour, overriding `tone` */
  color?: string;
}

export interface EvaWaveformTicks {
  /** default -5 */
  min?: number;
  /** default 5 */
  max?: number;
  /** default 1 */
  step?: number;
  /** default signed integers: "-5", "0", "+5" */
  format?: (n: number) => string;
}

export interface EvaWaveformReadout {
  label?: ReactNode;
  /** defaults to the signed `phase` */
  value?: ReactNode;
  unit?: ReactNode;
}

export interface EvaWaveformProps {
  /** separation of the offset tube from the signal, -50 to +50; default 12 */
  phase?: number;
  /** |phase| above this paints the offset tube in its alert colour; default 22 */
  tolerance?: number;
  /** replace signal + offset with a single steady reference tube; default false */
  reference?: boolean;
  /** wave height as a share of the plot, 0 to 0.5; default 0.36 */
  amplitude?: number;
  /** animation speed multiplier; 0 freezes the wave; default 1 */
  speed?: number;
  /** wave periods across the width; default 1.25 */
  cycles?: number;
  /** stop animating (the last frame stays); default false */
  paused?: boolean;
  /** tick marks and numbers along the bottom; default true */
  axis?: boolean;
  /** range, step and label format of the axis */
  ticks?: EvaWaveformTicks;
  /** crosshair marks over the plot; default true */
  grid?: boolean;
  /** the top and bottom rails; default true */
  rails?: boolean;
  title?: ReactNode;
  subtitle?: ReactNode;
  /** a value box in the header; `true` shows the signed phase */
  readout?: boolean | EvaWaveformReadout;
  /** items under the plot; `true` lists the visible tubes; default none */
  legend?: boolean | EvaWaveformLegendItem[];
  /** set false to drop the title/readout box even when text is given; default true */
  header?: boolean;
  colors?: EvaWaveformColors;
  /** plot height when the component sits in a free-height parent */
  height?: number | string;
  ariaLabel?: string;
  className?: string;
  style?: CSSProperties;
}

type Resolved = Pick<HarmonicsSkin, "bg" | "cross" | "crossWidth" | "back" | "strand" | "rail" | "railHeight" | "scale" | "font"> & {
  signal: [string, string, string];
  ref: [string, string];
  offset: [string, string];
};

const pair = (v: string | [string, string] | undefined): [string?, string?] =>
  v === undefined ? [] : typeof v === "string" ? [v, v] : v;
const triple = (v: string | [string, string, string] | undefined): [string?, string?, string?] =>
  v === undefined ? [] : typeof v === "string" ? [v, v, v] : v;

/** the colour props become CSS variables on the root, so they win over a stylesheet's */
function colorVars(c: EvaWaveformColors | undefined): Record<string, string> {
  if (!c) return {};
  const out: Record<string, string | undefined> = {
    "--wf-bg": c.background,
    "--wf-grid": c.grid,
    "--wf-back": c.carrier,
    "--wf-rail": c.rail,
    "--wf-scale": c.scale,
  };
  const [m1, m2, m3] = triple(c.signal);
  const [o1, o2] = pair(c.offset);
  const [r1, r2] = pair(c.reference);
  Object.assign(out, {
    "--wf-main-1": m1, "--wf-main-2": m2, "--wf-main-3": m3,
    "--wf-offset": o1, "--wf-offset-alert": o2,
    "--wf-ref-1": r1, "--wf-ref-2": r2,
  });
  return Object.fromEntries(Object.entries(out).filter((e): e is [string, string] => !!e[1]));
}

function resolveSkin(el: HTMLElement, skin: HarmonicsSkin): Resolved {
  const cs = getComputedStyle(el);
  const v = (name: string, fallback: string) => cs.getPropertyValue(name).trim() || fallback;
  const wide = cs.getPropertyValue("--eva-wide").trim() || "sans-serif";
  return {
    crossWidth: skin.crossWidth,
    strand: skin.strand,
    railHeight: skin.railHeight,
    bg: v("--wf-bg", skin.bg),
    cross: v("--wf-grid", skin.cross),
    back: v("--wf-back", skin.back),
    signal: [v("--wf-main-1", skin.main[0]), v("--wf-main-2", skin.main[1]), v("--wf-main-3", skin.main[2])],
    ref: [v("--wf-ref-1", skin.dummy[0]), v("--wf-ref-2", skin.dummy[1])],
    offset: [v("--wf-offset", skin.trim[0]), v("--wf-offset-alert", skin.trim[1])],
    rail: v("--wf-rail", skin.rail),
    scale: v("--wf-scale", skin.scale),
    font: v("--wf-font", skin.font).replace("{wide}", wide),
  };
}

const signed = (n: number) => (n > 0 ? `+${n}` : `${n}`);

/** the CSS variable a legend swatch reads, with the theme colour behind it */
function toneVar(tone: EvaWaveformTone, skin: HarmonicsSkin, alert: boolean): string {
  switch (tone) {
    case "offset": return alert ? `var(--wf-offset-alert, ${skin.trim[1]})` : `var(--wf-offset, ${skin.trim[0]})`;
    case "carrier": return `var(--wf-back, ${skin.back})`;
    case "reference": return `var(--wf-ref-1, ${skin.dummy[0]})`;
    default: return `var(--wf-main-2, ${skin.main[1]})`;
  }
}

/**
 * Live dual-phase waveform ribbon on a canvas. With no text props it is the bare
 * plot (fills its parent); title, subtitle, readout and legend each add a piece
 * of chrome. Animation pauses offscreen, in hidden tabs and under reduced motion.
 */
export function EvaWaveform({
  phase = 12,
  tolerance = 22,
  reference = false,
  amplitude = 0.36,
  speed = 1,
  cycles = 1.25,
  paused = false,
  axis = true,
  ticks,
  grid = true,
  rails = true,
  title,
  subtitle,
  readout,
  legend,
  header = true,
  colors,
  height,
  ariaLabel,
  className,
  style,
}: EvaWaveformProps) {
  const rootRef = useRef<HTMLDivElement | null>(null);
  const boxRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const theme = useEvaTheme();
  const skin = HARMONICS_SKIN[theme];

  const draw = {
    phase, tolerance, reference, amplitude, speed, cycles, paused, axis, grid, rails,
    tickMin: ticks?.min ?? -5,
    tickMax: ticks?.max ?? 5,
    tickStep: ticks?.step ?? 1,
    tickFormat: ticks?.format ?? signed,
    theme,
    colorKey: JSON.stringify(colors ?? null),
  };
  const propsRef = useRef(draw);
  const restyleRef = useRef<() => void>(() => {});
  useEffect(() => {
    propsRef.current = draw;
  });

  useEffect(() => {
    const root = rootRef.current;
    const box = boxRef.current;
    const canvas = canvasRef.current;
    if (!root || !box || !canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    let reduced = mq.matches;

    let w = 600;
    let h = 240;
    let dpr = 1;
    let res: Resolved | null = null;
    let styledAt = 0;
    const restyle = () => {
      res = resolveSkin(root, HARMONICS_SKIN[propsRef.current.theme]);
      styledAt = performance.now();
    };

    let inView = true;
    let visible = !document.hidden;
    let raf = 0;
    let elapsed = 0;
    let last = 0;

    const paint = (t: number) => {
      const p = propsRef.current;
      // CSS variables can change from a stylesheet; re-read them about once a second
      if (!res || performance.now() - styledAt > 1000) restyle();
      const s = res!;
      ctx.save();
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);
      if (s.bg !== "transparent") {
        ctx.fillStyle = s.bg;
        ctx.fillRect(0, 0, w, h);
      }

      const topY = p.rails ? 24 : 12;
      const botY = h - (p.axis ? 30 : p.rails ? 14 : 12);
      const midY = (topY + botY) * 0.5;
      const amp = (botY - topY) * Math.max(0, Math.min(0.5, p.amplitude));
      const drift = p.reference ? 0 : (p.phase / 50) * 1.15;
      const span = Math.PI * 2 * p.cycles;

      if (p.grid) {
        ctx.strokeStyle = s.cross;
        ctx.lineWidth = s.crossWidth;
        for (let c = 1; c <= 4; c++) {
          const cx = (w * c) / 5;
          for (const cy of [topY + 20, midY, botY - 20]) {
            ctx.beginPath();
            ctx.moveTo(cx - 6, cy); ctx.lineTo(cx + 6, cy);
            ctx.moveTo(cx, cy - 6); ctx.lineTo(cx, cy + 6);
            ctx.stroke();
          }
        }
      }

      const tube = (off: number, colorFn: (f: number) => string, lw: number, strands: number, rings: number) => {
        const steps = 96;
        for (let k = 0; k < strands; k++) {
          const f = k / Math.max(1, strands - 1);
          ctx.beginPath();
          for (let i = 0; i <= steps; i++) {
            const u = i / steps;
            const y = midY + Math.sin(u * span - t * 1.55 + off + f * 1.25) * amp;
            if (i === 0) ctx.moveTo(u * w, y);
            else ctx.lineTo(u * w, y);
          }
          ctx.strokeStyle = colorFn(f);
          ctx.lineWidth = lw * s.strand;
          ctx.stroke();
        }
        if (rings > 0) {
          ctx.lineWidth = 1;
          for (let i = 0; i <= steps; i += rings) {
            const u = i / steps;
            const th0 = u * span - t * 1.55 + off;
            const y0 = midY + Math.sin(th0) * amp;
            const y1 = midY + Math.sin(th0 + 1.25) * amp;
            ctx.strokeStyle = colorFn(0.5);
            ctx.beginPath();
            ctx.ellipse(u * w, (y0 + y1) * 0.5, 6, Math.max(3, Math.abs(y1 - y0) * 0.5), 0, 0, Math.PI * 2);
            ctx.stroke();
          }
        }
      };

      tube(1.9 + drift * 0.7, () => s.back, 1.6, 5, 0);
      if (p.reference) {
        tube(0, (f) => (f < 0.5 ? s.ref[0] : s.ref[1]), 1.5, 10, 6);
      } else {
        tube(0, (f) => (f < 0.35 ? s.signal[0] : f < 0.7 ? s.signal[1] : s.signal[2]), 1.5, 11, 5);
        tube(drift + 0.35, () => (Math.abs(p.phase) > p.tolerance ? s.offset[1] : s.offset[0]), 1.3, 6, 0);
      }

      if (p.rails) {
        ctx.fillStyle = s.rail;
        ctx.fillRect(0, topY - 2, w, s.railHeight);
        ctx.fillRect(0, botY - 1, w, s.railHeight);
      }

      if (p.axis && p.tickStep > 0 && p.tickMax > p.tickMin) {
        ctx.fillStyle = s.scale;
        ctx.strokeStyle = s.scale;
        ctx.font = s.font;
        ctx.textAlign = "center";
        ctx.textBaseline = "top";
        const count = Math.min(200, Math.floor((p.tickMax - p.tickMin) / p.tickStep + 1e-9));
        for (let k = 0; k <= count; k++) {
          const n = +(p.tickMin + k * p.tickStep).toFixed(6);
          const rx = w * (0.06 + ((n - p.tickMin) / (p.tickMax - p.tickMin)) * 0.88);
          const zero = n === 0;
          ctx.lineWidth = zero ? 2 : 1.2;
          ctx.beginPath();
          ctx.moveTo(rx, botY + 2);
          ctx.lineTo(rx, botY + (zero ? 10 : 6));
          ctx.stroke();
          ctx.fillText(p.tickFormat(n), rx, botY + 11);
        }
      }
      ctx.restore();
      markBloomCanvasDirty(canvas);
    };

    const moving = () => !reduced && !propsRef.current.paused && propsRef.current.speed !== 0;

    const tick = (now: number) => {
      raf = 0;
      if (!inView || !visible) return;
      const dt = last === 0 ? 0.016 : Math.min(0.08, (now - last) / 1000);
      last = now;
      if (moving()) elapsed += dt * propsRef.current.speed;
      paint(elapsed);
      if (moving()) raf = requestAnimationFrame(tick);
    };
    const start = () => {
      if (!inView || !visible) return;
      last = 0;
      if (!moving()) paint(elapsed);
      else if (!raf) raf = requestAnimationFrame(tick);
    };
    const stop = () => {
      if (raf) {
        cancelAnimationFrame(raf);
        raf = 0;
      }
    };

    const sync = () => {
      w = Math.max(80, box.clientWidth);
      h = Math.max(60, box.clientHeight);
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
      if (inView && visible) paint(elapsed);
    };
    sync();
    const ro = new ResizeObserver(sync);
    ro.observe(box);

    // a prop change restyles and, if the loop is idle, repaints the still frame
    restyleRef.current = () => {
      restyle();
      if (!raf) start();
    };

    const onMq = (e: MediaQueryListEvent) => {
      reduced = e.matches;
      stop();
      start();
    };
    mq.addEventListener("change", onMq);

    const io = new IntersectionObserver(
      (entries) => {
        inView = entries[0]?.isIntersecting ?? true;
        if (inView) start();
        else stop();
      },
      { threshold: 0.02 },
    );
    io.observe(box);

    const onVis = () => {
      visible = !document.hidden;
      if (visible) start();
      else stop();
    };
    document.addEventListener("visibilitychange", onVis);

    const unregBloom = registerBloomCanvas(canvas, () => paint(elapsed));

    start();
    return () => {
      stop();
      unregBloom();
      restyleRef.current = () => {};
      io.disconnect();
      ro.disconnect();
      document.removeEventListener("visibilitychange", onVis);
      mq.removeEventListener("change", onMq);
    };
  }, []);

  // any prop that changes the picture wakes a paused or reduced-motion canvas
  useEffect(() => {
    restyleRef.current();
  }, [phase, tolerance, reference, amplitude, speed, cycles, paused, axis, grid, rails, draw.tickMin, draw.tickMax, draw.tickStep, theme, draw.colorKey]);

  const readoutBox =
    readout === true ? { label: "PHASE", value: signed(phase) } : readout ? { label: readout.label, value: readout.value ?? signed(phase), unit: readout.unit } : null;
  const showHeader = header && (title != null || subtitle != null || readoutBox != null);
  const legendItems: EvaWaveformLegendItem[] =
    legend === true
      ? reference
        ? [{ label: "REFERENCE", tone: "reference" }, { label: "CARRIER", tone: "carrier" }]
        : [{ label: "SIGNAL", tone: "signal" }, { label: "OFFSET", tone: "offset" }, { label: "CARRIER", tone: "carrier" }]
      : Array.isArray(legend)
        ? legend
        : [];
  const chrome = showHeader || legendItems.length > 0;
  const alert = !reference && Math.abs(phase) > tolerance;
  const label = ariaLabel ?? (typeof title === "string" ? `${title}: live waveform` : "Live dual-phase waveform");

  return (
    <div
      ref={rootRef}
      className={["eu-wf", className].filter(Boolean).join(" ")}
      data-chrome={chrome || undefined}
      data-alert={alert || undefined}
      style={{ ...colorVars(colors), ...style } as CSSProperties}
    >
      {showHeader && (
        <div className="eu-wf-head">
          {(title != null || subtitle != null) && (
            <div className="eu-wf-titles">
              {title != null && <div className="eu-wf-title">{title}</div>}
              {subtitle != null && <div className="eu-wf-sub">{subtitle}</div>}
            </div>
          )}
          {readoutBox && (
            <div className="eu-wf-readout" aria-live="polite">
              {readoutBox.label != null && <span className="eu-wf-readout-lbl">{readoutBox.label}</span>}
              <span className="eu-wf-readout-val">
                {readoutBox.value}
                {readoutBox.unit != null && <small>{readoutBox.unit}</small>}
              </span>
            </div>
          )}
        </div>
      )}
      <div ref={boxRef} className="eu-wf-plot" style={height != null ? { height, flex: "none" } : undefined}>
        <canvas ref={canvasRef} className="eu-wf-canvas" data-bloom role="img" aria-label={label} />
      </div>
      {legendItems.length > 0 && (
        <div className="eu-wf-legend">
          {legendItems.map((item, i) => (
            <span key={i}>
              <i style={{ background: item.color ?? toneVar(item.tone ?? "signal", skin, alert) }} aria-hidden />
              {item.label}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
