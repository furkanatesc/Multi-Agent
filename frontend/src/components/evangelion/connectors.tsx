"use client";

import "./styles/evangelion-connectors.css";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { playSfx } from "./sfx";

/**
 * EvaConnectors: the nerve-connector wall.
 *
 * A dense wall of chevron columns. Every bar is a skewed slab with flat
 * vertical ends and a small tab on its upper left corner; a bar is one
 * connector, seated (mint) or severed (red). Thin traces run between the
 * columns with right-angle routing, and the labels sit at the bars.
 *
 * The wall never moves by itself. It is 1060 units wide in a 1000 unit
 * viewport, and wider still when its container is narrow, so it scrolls
 * sideways inside its wrapper.
 *
 * Whenever `sweepKey` changes (and on mount with `sweepOnMount`), the wall
 * replays the sweep: every bar starts severed and the columns seat one after
 * another from left to right, ending in `value`. `useConnectorsAutoplay`
 * drives the wall hands-free: it severs the connectors one by one in order,
 * then seats them again in the same order, and loops.
 *
 * Geometry is in wall units. The viewport is 1000 x 520 units and
 * 1 unit = 0.1cqw of the viewport. One drawing for every theme: the themes
 * restyle it in CSS only.
 */

/* ---- geometry ------------------------------------------------------------ */
const VIEW_H = 520;
const WALL_W = 1060;
const L = 78; // bar length
const T = 26; // bar thickness
const R = 25; // how far a bar climbs over its length
const P = 44; // row pitch
const SKEW = (Math.atan(R / L) * 180) / Math.PI;

/** per column in the sweep, and per row inside a column (ms) */
const COL_STEP = 230;
const ROW_STEP = 16;

type Slope = "/" | "\\" | "-";

type Column = {
  id: string;
  x: number;
  y0: number;
  n: number;
  slope: Slope;
  /** order in the sweep (left to right) */
  step: number;
  pitch?: number;
  code: (i: number) => string;
  /** row slot taken by the BORDER-LINE plate */
  plateAt?: number;
};

const pad = (n: number, w: number) => String(n).padStart(w, "0");

const COLUMNS: Column[] = [
  { id: "a", x: -6, y0: -34, n: 13, slope: "\\", step: 0, code: (i) => `R-${pad(301 + i, 4)}` },
  { id: "b", x: 124, y0: 4, n: 10, slope: "/", step: 1, code: (i) => `E${13 + i}` },
  { id: "c", x: 240, y0: -18, n: 12, slope: "/", step: 2, code: (i) => `F${21 + i}`, plateAt: 6 },
  { id: "d", x: 356, y0: -4, n: 8, slope: "\\", step: 3, code: (i) => `C${40 + i}` },
  { id: "e", x: 446, y0: -4, n: 8, slope: "/", step: 4, code: (i) => `C${48 + i}` },
  { id: "f", x: 362, y0: 394, n: 2, slope: "-", step: 5, pitch: 36, code: (i) => `MTA-${pad(31 + i, 3)}` },
  { id: "g", x: 452, y0: 394, n: 2, slope: "-", step: 5, pitch: 36, code: (i) => `MTA-${pad(41 + i, 3)}` },
  { id: "h", x: 640, y0: 6, n: 10, slope: "/", step: 6, code: (i) => `KS-${pad(2351 + i, 5)}` },
  { id: "i", x: 782, y0: 6, n: 8, slope: "\\", step: 7, code: (i) => `KS-${pad(2451 + i, 5)}` },
  { id: "j", x: 892, y0: -26, n: 12, slope: "\\", step: 8, code: (i) => `G${22 + i}` },
  { id: "k", x: 980, y0: -26, n: 12, slope: "/", step: 9, code: (i) => `G${40 + i}` },
];

type Bar = {
  id: string;
  col: Column;
  index: number;
  code: string;
  /** top-left of the element before the skew */
  x: number;
  y: number;
  /** top of the row band: the bar's highest point */
  band: number;
  skew: number;
  delay: number;
};

function barsOf(col: Column): Bar[] {
  const out: Bar[] = [];
  const pitch = col.pitch ?? P;
  for (let i = 0; i < col.n; i++) {
    // the plate takes its slot and leaves the next one open for its caption
    if (col.plateAt !== undefined && (i === col.plateAt || i === col.plateAt + 1)) continue;
    const band = col.y0 + i * pitch;
    // skewY keeps the left edge where it is, so a rising bar starts low
    const y = col.slope === "/" ? band + R : band;
    out.push({
      id: `${col.id}${i}`,
      col,
      index: i,
      code: col.code(i),
      x: col.x,
      y,
      band,
      skew: col.slope === "/" ? -SKEW : col.slope === "\\" ? SKEW : 0,
      delay: col.step * COL_STEP + i * ROW_STEP,
    });
  }
  return out;
}

const BARS: Bar[] = COLUMNS.flatMap(barsOf);
const ALL_IDS = BARS.map((b) => b.id);
const LAST_STEP = Math.max(...COLUMNS.map((c) => c.step));
/** the whole sweep (ms) */
export const CONNECTORS_SWEEP_MS = (LAST_STEP + 1) * COL_STEP + 12 * ROW_STEP + 160;

export const CONNECTORS_TOTAL = BARS.length;

/** Every connector id in wall order: column by column from the left, top to bottom inside a column. */
export const CONNECTORS_ORDER: readonly string[] = [...BARS]
  .sort((p, q) => p.col.step - q.col.step || p.col.x - q.col.x || p.index - q.index)
  .map((b) => b.id);
const ORDER_INDEX = new Map(CONNECTORS_ORDER.map((id, n) => [id, n]));

export type ConnectorsLevel = "standby" | "contact" | "critical" | "berserk";

const where = (test: (col: string, i: number) => boolean) =>
  ALL_IDS.filter((id) => test(id[0], Number(id.slice(1))));

/** Which connectors are seated at each alert level. The right-hand bank is the hostile one. */
export function connectorsPreset(level: ConnectorsLevel): string[] {
  if (level === "standby") return [...ALL_IDS];
  if (level === "contact")
    return where((c, i) => !(c === "j" && i >= 8) && !(c === "k" && i >= 9) && !(c === "i" && i === 7) && !(c === "c" && i >= 9));
  if (level === "critical")
    return where((c, i) => c !== "j" && c !== "k" && !(c === "i" && i >= 4) && !(c === "c" && i > 6) && !(c === "g" && i === 1));
  return where((c, i) => c === "a" || c === "b" || (c === "c" && i < 6) || (c === "d" && i < 3));
}

/* ---- autoplay ---------------------------------------------------------------- */
export interface ConnectorsAutoplayOptions {
  /** stop the loop and show `target` as it is */
  running?: boolean;
  /** time between two connectors (ms) */
  stepMs?: number;
  /** how long the wall rests fully seated before it starts severing (ms) */
  holdMs?: number;
  /** how long it rests fully severed before it starts seating (ms) */
  severedHoldMs?: number;
}

/**
 * Plays the wall by itself. Starting from `target` (the ids that are seated at
 * rest), it severs them one by one in wall order, rests, seats them again in
 * the same order, rests, and loops. Returns the ids seated right now: pass
 * them to `EvaConnectors` as `value`.
 *
 * The loop waits while the tab is hidden and does not run under
 * prefers-reduced-motion.
 */
export function useConnectorsAutoplay(
  target: readonly string[],
  { running = true, stepMs = 60, holdMs = 2600, severedHoldMs = 900 }: ConnectorsAutoplayOptions = {},
): string[] {
  const [tick, setTick] = useState(0);

  useEffect(() => {
    if (!running) return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const id = window.setInterval(() => {
      if (!document.hidden) setTick((t) => t + 1);
    }, stepMs);
    return () => window.clearInterval(id);
  }, [running, stepMs]);

  return useMemo(() => {
    const seq = [...target].sort((p, q) => (ORDER_INDEX.get(p) ?? 0) - (ORDER_INDEX.get(q) ?? 0));
    if (!running || tick === 0) return seq;
    const n = seq.length;
    const rest = Math.max(1, Math.round(holdMs / stepMs));
    const dark = Math.max(1, Math.round(severedHoldMs / stepMs));
    const at = tick % (rest + n + dark + n);
    if (at < rest) return seq; // resting, seated
    if (at < rest + n) return seq.slice(at - rest + 1); // severing from the left
    if (at < rest + n + dark) return []; // resting, severed
    return seq.slice(0, at - rest - n - dark + 1); // seating from the left
  }, [target, running, tick, stepMs, holdMs, severedHoldMs]);
}

/* ---- wiring: traces, nodes and labels, in wall units ---------------------- */
type Trace = { d: string; tone?: "red" };
type Label = {
  x: number;
  y: number;
  text: string;
  kind: "code" | "num" | "note" | "cap" | "vert";
  align?: "r" | "c";
  /** captions that belong to the red absolute lines */
  absolute?: true;
};

const colOf = (id: string) => COLUMNS.find((c) => c.id === id)!;
const band = (c: Column, i: number) => c.y0 + i * (c.pitch ?? P);

function buildWiring() {
  const traces: Trace[] = [];
  const nodes: [number, number][] = [];
  const labels: Label[] = [];
  const b = colOf("b");
  const c = colOf("c");
  const d = colOf("d");
  const e = colOf("e");
  const h = colOf("h");
  const i_ = colOf("i");
  const j = colOf("j");
  const k = colOf("k");

  // a vertical run behind each tall column, seen in the gaps between bars
  for (const col of [b, c, h, j]) {
    traces.push({ d: `M${col.x + L * 0.82} -10 V${VIEW_H + 10}` });
  }

  // column b: big row numbers on a rule, a code over each tab
  for (let i = 0; i < b.n; i++) {
    const low = band(b, i) + R + T; // bottom of the left end
    traces.push({ d: `M${b.x - 58} ${low - 1} H${b.x}` });
    labels.push({ x: b.x - 6, y: low - 14, text: String(61 + i), kind: "num", align: "r" });
    labels.push({ x: b.x - 3, y: band(b, i) + R - 4, text: b.code(i), kind: "code", align: "r" });
  }

  // b to c: a bus with a diagonal crossover
  traces.push({ d: `M${b.x + L} ${band(b, 1) + 8} L${c.x - 4} ${band(c, 0) + R + 4}` });
  traces.push({ d: `M${b.x + L} ${band(b, 2) + 8} L${c.x - 4} ${band(c, 1) + R + 4}` });
  labels.push({ x: 214, y: band(b, 1) + 30, text: "KGTC01001", kind: "note", align: "c" });

  // column c: codes left of each tab
  for (let i = 0; i < c.n; i++) {
    if (i === c.plateAt || i === c.plateAt! + 1) continue;
    labels.push({ x: c.x - 4, y: band(c, i) + R + 6, text: c.code(i), kind: "code", align: "r" });
  }
  // the border line's red feeder: out of the plate's low end, left and down
  const pl = band(c, c.plateAt!);
  traces.push({ d: `M${c.x - 16} ${pl + R + 14} H${c.x - 42} V${pl + R + 26} H${c.x - 30} V${VIEW_H + 10}`, tone: "red" });
  traces.push({ d: `M${c.x - 30} ${pl + R + 14} V${pl + R + 4}`, tone: "red" });
  labels.push({ x: c.x + 4, y: pl + P + R + 10, text: "ABSOLUTE-L", kind: "cap", absolute: true });
  // two red leads from the plate's high end up to the top edge
  traces.push({ d: `M${c.x + L + 6} ${pl + 12} H${c.x + L + 16} V-10`, tone: "red" });
  traces.push({ d: `M${c.x + L + 6} ${pl + 20} H${c.x + L + 30} V-10`, tone: "red" });
  labels.push({ x: c.x + L + 9, y: pl - 74, text: "ABSOLUTE-LINE", kind: "vert", absolute: true });
  labels.push({ x: c.x + L + 23, y: pl - 74, text: "ABSOLUTE-LINE", kind: "vert", absolute: true });

  // the C bus between c and the d/e chevrons, with a tick to every row
  const cBus = 344;
  traces.push({ d: `M${cBus} ${band(d, 0) + 6} V${band(d, d.n - 1) + 40}` });
  for (let i = 0; i < d.n; i++) {
    const y = band(d, i) + 8;
    traces.push({ d: `M${cBus} ${y} H${d.x}` });
    nodes.push([cBus, y]);
  }
  labels.push({ x: cBus + 4, y: band(d, d.n - 1) + 58, text: "ATCK01100", kind: "note" });

  // flat bank at the foot of the d/e chevrons, wired in from both sides
  const f = colOf("f");
  const g = colOf("g");
  for (let r = 0; r < 2; r++) {
    const y = band(f, r) + T / 2;
    traces.push({ d: `M${cBus} ${y} H${f.x}` });
    traces.push({ d: `M${f.x + L} ${y} H${g.x}` });
    traces.push({ d: `M${g.x + L} ${y} H${g.x + L + 18} V${y + 30 - r * 15} H${h.x - 60}` });
    nodes.push([g.x + L + 18, y]);
  }
  traces.push({ d: `M${cBus} ${band(d, d.n - 1) + 40} V${band(f, 1) + T / 2}` });
  labels.push({ x: f.x + 6, y: band(f, 1) + T + 22, text: "GTGA0110101", kind: "note" });

  // address column with its bus and binary readout, ticking into h
  const aBus = 590;
  traces.push({ d: `M${aBus} ${band(h, 0) + R + 6} V${VIEW_H + 10}` });
  for (let i = 0; i < 8; i++) {
    const y = band(h, i) + R + 8;
    traces.push({ d: `M${aBus} ${y} H${h.x}` });
    labels.push({ x: aBus - 6, y, text: `K${pad(131 + i, 4)}`, kind: "code", align: "r" });
    labels.push({ x: aBus + 6, y: y - 10, text: (9 + i).toString(2).padStart(5, "0"), kind: "note" });
  }
  // e's right ends into the address bus, with a bracket over three rows
  for (let i = 0; i < e.n; i += 2) {
    const y = band(e, i) + 8;
    traces.push({ d: `M${e.x + L} ${y} H${e.x + L + 18} V${y + 10} H${aBus - 46}` });
  }
  const br = band(h, 8) + R + 8;
  traces.push({ d: `M${aBus} ${br} H${aBus + 22} M${aBus + 22} ${br - 20} V${br + 40} M${aBus + 22} ${br - 20} H${h.x} M${aBus + 22} ${br + 40} H${h.x}` });
  nodes.push([aBus, br], [aBus, band(h, 0) + R + 8]);

  // vertex codes between h and i
  for (let i = 0; i < i_.n; i++) {
    labels.push({ x: (h.x + L + i_.x) / 2, y: band(h, i) + 8, text: h.code(i), kind: "code", align: "c" });
  }
  labels.push({ x: i_.x + 10, y: band(i_, i_.n - 1) + 72, text: "GTGC0100 1010", kind: "note" });
  traces.push({ d: `M${h.x + L} ${band(h, 8) + 10} H${i_.x + L + 6} V${band(i_, i_.n - 1) + 56}` });
  labels.push({ x: i_.x + 30, y: band(i_, i_.n - 1) + 100, text: "KTA", kind: "code" });
  labels.push({ x: i_.x + 30, y: band(i_, i_.n - 1) + 116, text: "01011", kind: "code" });
  traces.push({ d: `M${i_.x + 22} ${band(i_, i_.n - 1) + 92} V${band(i_, i_.n - 1) + 126} H${i_.x + 4}` });

  // G codes on their own bus beside the hostile bank
  const gBus = 878;
  traces.push({ d: `M${gBus} -10 V${VIEW_H + 10}` });
  for (let i = 0; i < j.n; i++) {
    const y = band(j, i) + 9;
    traces.push({ d: `M${gBus} ${y} H${j.x}` });
    if (i > 0 && i < j.n - 1) labels.push({ x: gBus - 5, y, text: j.code(i), kind: "code", align: "r" });
  }
  // i's right ends step down into the G bus
  for (let r = 0; r < i_.n; r += 3) {
    const y = band(i_, r) + R + 10;
    traces.push({ d: `M${i_.x + L} ${y} H${i_.x + L + 8} V${y + 14} H${gBus}` });
    nodes.push([gBus, y + 14]);
  }
  // the far edge: a return bus off the hostile bank
  traces.push({ d: `M${k.x + L + 2} ${band(k, 1)} V${band(k, 10)} H${k.x + L - 40}` });

  return { traces, nodes, labels };
}

const WIRING = buildWiring();

const u = (v: number) => `${(v / 10).toFixed(2)}cqw`;

/* ---- component ------------------------------------------------------------ */
export interface EvaConnectorsProps {
  /** ids of seated connectors; uncontrolled when omitted */
  value?: string[];
  /** seated ids when uncontrolled */
  defaultValue?: string[];
  onValueChange?: (ids: string[]) => void;
  /** change it to replay the sweep */
  sweepKey?: string | number;
  /** also play the sweep once on mount */
  sweepOnMount?: boolean;
  /** let a click seat or sever a single connector */
  interactive?: boolean;
  /**
   * How a connector is drawn. "slab" (the default) is one bar that changes
   * colour. "coupling" splits it into a plug and a socket: severed, the two
   * halves stand apart; seating slides them together and latches them.
   */
  variant?: "slab" | "coupling";
  /** the amber wiring behind the wall: buses, crossovers and their nodes */
  traces?: boolean;
  /** the BORDER-LINE plate across column c */
  borderLine?: boolean;
  /** the red ABSOLUTE-LINE leads and feeder, with their captions */
  absoluteLines?: boolean;
  /** which text to print: everything, only the row numbers and codes, or none */
  labels?: "all" | "codes" | "none";
  className?: string;
}

export function EvaConnectors({
  value,
  defaultValue,
  onValueChange,
  sweepKey = 0,
  sweepOnMount = false,
  interactive = true,
  variant = "slab",
  traces = true,
  borderLine = true,
  absoluteLines = true,
  labels = "all",
  className,
}: EvaConnectorsProps) {
  const shownTraces = WIRING.traces.filter((t) => (t.tone === "red" ? absoluteLines : traces));
  const shownLabels = WIRING.labels.filter((l) => {
    if (labels === "none") return false;
    if (l.absolute) return absoluteLines && labels === "all";
    return labels === "all" || l.kind === "code" || l.kind === "num";
  });
  const [internal, setInternal] = useState<string[]>(() => defaultValue ?? connectorsPreset("critical"));
  const seated = value ?? internal;
  const seatedSet = useMemo(() => new Set(seated), [seated]);

  // "sweep" while the replay runs (server and first client render agree on
  // it, so there is no mismatch), then "done". A connector that changes after
  // the sweep, by a click or from outside, is "touched" and flips with a short
  // stepped flicker.
  const [phase, setPhase] = useState<"sweep" | "done">(sweepOnMount ? "sweep" : "done");
  const [touched, setTouched] = useState<ReadonlySet<string>>(() => new Set());
  const [lastKey, setLastKey] = useState(sweepKey);
  const [lastSeated, setLastSeated] = useState(seatedSet);
  if (lastKey !== sweepKey) {
    setLastKey(sweepKey);
    setLastSeated(seatedSet);
    setPhase("sweep");
    setTouched(new Set());
  } else if (lastSeated !== seatedSet) {
    setLastSeated(seatedSet);
    const changed = ALL_IDS.filter((id) => seatedSet.has(id) !== lastSeated.has(id) && !touched.has(id));
    if (changed.length) setTouched(new Set([...touched, ...changed]));
  }
  useEffect(() => {
    if (phase !== "sweep") return;
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const id = window.setTimeout(() => setPhase("done"), reduce ? 0 : CONNECTORS_SWEEP_MS);
    return () => window.clearTimeout(id);
  }, [phase, sweepKey]);

  const toggle = useCallback(
    (id: string) => {
      if (!interactive) return;
      const on = seatedSet.has(id);
      playSfx(on ? "cut" : "click");
      const next = on ? seated.filter((x) => x !== id) : [...seated, id];
      if (value === undefined) setInternal(next);
      onValueChange?.(next);
    },
    [interactive, seated, seatedSet, value, onValueChange],
  );

  // drag sideways with a mouse to scroll the wall; a drag never counts as a click
  const drag = useRef<{ x: number; left: number; moved: boolean } | null>(null);
  const swallowClick = useRef(false);
  const onPointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (e.pointerType !== "mouse" || e.button !== 0) return;
    swallowClick.current = false;
    drag.current = { x: e.clientX, left: e.currentTarget.scrollLeft, moved: false };
  };
  const onPointerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (!d) return;
    const dx = e.clientX - d.x;
    if (!d.moved && Math.abs(dx) < 5) return;
    d.moved = true;
    e.currentTarget.setAttribute("data-dragging", "");
    e.currentTarget.scrollLeft = d.left - dx;
  };
  const endDrag = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (drag.current?.moved) swallowClick.current = true;
    drag.current = null;
    e.currentTarget.removeAttribute("data-dragging");
  };

  const c = colOf("c");
  const plateBand = band(c, c.plateAt!);

  return (
    <div
      className={className ? `eu-cb-wrap ${className}` : "eu-cb-wrap"}
      role="group"
      aria-label="Connector wall"
      tabIndex={0}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={endDrag}
      onPointerLeave={endDrag}
      onClickCapture={(e) => {
        if (!swallowClick.current) return;
        swallowClick.current = false;
        e.preventDefault();
        e.stopPropagation();
      }}
    >
      <div className="eu-cb-track">
        <div
          className="eu-cb"
          data-phase={phase}
          data-variant={variant}
          data-seated={`${seated.length}/${ALL_IDS.length}`}
          style={{ ["--cb-sweep" as string]: `${CONNECTORS_SWEEP_MS}ms` }}
        >
          <div className="eu-cb-wall" key={String(sweepKey)}>
            <svg className="eu-cb-wiring" viewBox={`0 0 ${WALL_W} ${VIEW_H}`} aria-hidden data-bloom>
              {shownTraces.map((t, n) => (
                <path key={n} d={t.d} className="eu-cb-trace" data-tone={t.tone} />
              ))}
              {(traces ? WIRING.nodes : []).map(([x, y], n) => (
                <rect key={n} x={x - 2.5} y={y - 2.5} width={5} height={5} className="eu-cb-node" />
              ))}
            </svg>

            {shownLabels.map((l, n) => (
              <span
                key={n}
                className="eu-cb-tx"
                data-kind={l.kind}
                data-align={l.align}
                style={{ left: u(l.x), top: u(l.y) }}
                aria-hidden
              >
                {l.text}
              </span>
            ))}

            {BARS.map((bar) => {
              const on = seatedSet.has(bar.id);
              const style = {
                left: u(bar.x),
                top: u(bar.y),
                transform: `skewY(${bar.skew.toFixed(2)}deg)`,
                ["--cb-delay" as string]: `${bar.delay}ms`,
              } as CSSProperties;
              return (
                <button
                  key={bar.id}
                  type="button"
                  className="eu-cb-bar"
                  data-slope={bar.col.slope === "-" ? "flat" : bar.col.slope === "/" ? "rise" : "fall"}
                  data-engaged={on ? "true" : "false"}
                  data-flip={touched.has(bar.id) ? "" : undefined}
                  aria-pressed={on}
                  data-bloom={variant === "slab" ? "::before" : undefined}
                  aria-label={`${bar.code} ${on ? "seated" : "severed"}`}
                  disabled={!interactive}
                  onClick={() => toggle(bar.id)}
                  style={style}
                >
                  {variant === "coupling" ? (
                    <>
                      <i className="eu-cb-half" data-side="plug" data-bloom="">
                        <i className="eu-cb-tab" />
                      </i>
                      <i className="eu-cb-half" data-side="socket" data-bloom="" />
                      <i className="eu-cb-latch" />
                    </>
                  ) : (
                    <i className="eu-cb-tab" />
                  )}
                </button>
              );
            })}

            {borderLine && <div
              className="eu-cb-plate"
              style={{
                left: u(c.x - 18),
                top: u(plateBand + R + 2 + 18 * Math.tan((SKEW * Math.PI) / 180)),
                transform: `skewY(${(-SKEW).toFixed(2)}deg)`,
              }}
              aria-hidden
            >
              <i className="eu-cb-hz" />
              <span>BORDER-LINE</span>
              <i className="eu-cb-hz" />
            </div>}
          </div>
        </div>
      </div>
    </div>
  );
}

