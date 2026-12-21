"use client";

/**
 * EvaFlow · the program-logic screen, as a real React Flow graph.
 *
 * A thin themed layer over `@xyflow/react`: two custom node types (a tall
 * "register stack" and a "listing" box of dense pseudo-assembly), one custom
 * edge type (a straight line, optionally doubled, that turns red and heavy
 * when either end is breached) and a declarative graph model that maps onto
 * them. Everything React Flow does still works: pan, zoom, drag, fitView,
 * the instance from `onInit`, and every other `<ReactFlow>` prop.
 *
 * Breach state is kept outside React Flow's node data and handed to the
 * custom nodes and edges through context, so a flip re-renders cells and
 * lines without touching node positions the user has dragged.
 *
 * React Flow measures the DOM to place handles, so the graph renders on the
 * client only: the server (and the first client pass) render an empty frame
 * of the same size, which keeps hydration clean.
 */

import "@xyflow/react/dist/base.css";
import "./styles/evangelion-flow.css";

import {
  BaseEdge,
  Controls,
  Handle,
  Position,
  ReactFlow,
  useNodesState,
  type Edge,
  type EdgeProps,
  type Node,
  type NodeProps,
  type ReactFlowInstance,
  type ReactFlowProps,
} from "@xyflow/react";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type CSSProperties,
  type KeyboardEvent,
  type MouseEvent,
} from "react";

// ---------------------------------------------------------------------------
// Data model
// ---------------------------------------------------------------------------

export type EvaFlowCellState = "ok" | "breach";

export interface EvaFlowCell {
  /** Unique across the whole graph: it names the cell's handles and its breach state. */
  id: string;
  /** Mnemonic printed beside the cell. Edges leaving the right side start at the label's end. */
  label?: string;
  /** Fixed state. A cell is also breached when its id is in `breached`. */
  state?: EvaFlowCellState;
}

export interface EvaFlowTag {
  /** Cell index the boxed tag sits against. */
  at: number;
  label: string;
}

export interface EvaFlowStackNode {
  id: string;
  type: "stack";
  position: { x: number; y: number };
  /** Slab name under the stack ("SYNCsys"). */
  name?: string;
  namePosition?: "top" | "bottom";
  /** "lg" is the big main stack: taller cells and a wider column. */
  size?: "md" | "lg";
  /** Boxed address tags in the gutter (A-4, B-4 …). */
  tags?: EvaFlowTag[];
  cells: EvaFlowCell[];
  /** A huge vertical word under the stack (MAIN) with a few lines of tiny text. */
  banner?: { text: string; sub?: string[] };
  gutterWidth?: number;
  cellWidth?: number;
}

export interface EvaFlowListingSection {
  /** Line index the section label sits on. */
  at: number;
  label: string;
  /** Short mnemonic rows under the label, one per line. */
  rows?: string[];
}

export interface EvaFlowListingNode {
  id: string;
  type: "listing";
  position: { x: number; y: number };
  title?: string;
  /** Number of listing lines. Default 64. */
  lines?: number;
  /** Seed for the generated listing. */
  seed?: number;
  /** Width of the box. Default 220. */
  width?: number;
  /** Underlined section labels and their rows, to the left of the box. */
  sections?: EvaFlowListingSection[];
  /** Width of the column to the left of the box. 0 hides it. Default 96. */
  sideWidth?: number;
  /** Connection points on the box's left edge, at a line index. Ids share the cell namespace. */
  ports?: { id: string; at: number }[];
  /** "breach" pins the whole listing red, like the second panel on the show's screen. */
  state?: EvaFlowCellState;
}

export type EvaFlowNodeSpec = EvaFlowStackNode | EvaFlowListingNode;

export interface EvaFlowLink {
  id: string;
  /** "nodeId.cellId" */
  from: string;
  /** "nodeId.cellId" (or "nodeId.portId" for a listing) */
  to: string;
  /** Which side of the source cell the line leaves from. Default "right". */
  fromSide?: "left" | "right";
  /** Which side of the target cell it lands on. Default "left". */
  toSide?: "left" | "right";
  /** Two parallel lines. */
  double?: boolean;
  /** 1 hairline, 2 trace, 3 trunk. Default 1. */
  weight?: 1 | 2 | 3;
}

export interface EvaFlowGraph {
  nodes: EvaFlowNodeSpec[];
  links: EvaFlowLink[];
}

// ---------------------------------------------------------------------------
// Geometry (identical in every theme)
// ---------------------------------------------------------------------------

const GEOMETRY = {
  md: { pitch: 16, gap: 3, gutter: 34, cell: 70 },
  lg: { pitch: 19, gap: 3.5, gutter: 36, cell: 82 },
} as const;

const LISTING_LINE = 10;
const LISTING_ROLL = 12; // keep in step with the steps(12) roll in evangelion-flow.css

// ---------------------------------------------------------------------------
// Seeded PRNG + the generated listing
// ---------------------------------------------------------------------------

/** mulberry32: small, fast, deterministic. */
export function evaFlowRng(seed: number) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const OPS = [
  "mov.l", "mov.w", "ldq", "stq", "add", "sub", "cmp/eq", "cmp/hs", "bf", "bt", "jsr", "rts", "lds",
  "sts.l", "shll2", "and", "or", "xor", "tst", "nop", "bra", "mova", "extu.b", "dt", "trapa",
];
const REGS = ["r0", "r1", "r2", "r3", "r4", "r5", "r6", "r7", "r8", "r12", "r14", "r15", "pr", "gbr", "mach"];
const SYMS = [
  "kq_vect", "dmactl", "sync_tab", "rdbuf", "irq_mask", "kst_hdr", "lp_cnt", "vbr_base", "frm_ofs",
  "kio_req", "sem_wait", "blk_tbl", "trc_ptr", "cfg_word", "page_lo",
];

function listingLine(rng: () => number): string {
  const r = rng();
  const pick = <T,>(xs: readonly T[]) => xs[Math.floor(rng() * xs.length)];
  if (r < 0.08) return "";
  if (r < 0.16) return `${pick(SYMS)}:`;
  if (r < 0.26) return `  .data.l ${pick(SYMS)}, ${Math.floor(rng() * 0xffff).toString(16).padStart(4, "0")}`;
  if (r < 0.34) return `  ; ${pick(SYMS)} ${pick(["chk", "save", "init", "wait", "flush"])} ${Math.floor(rng() * 99)}`;
  const op = pick(OPS);
  const a = rng() < 0.3 ? `#${Math.floor(rng() * 64)}` : rng() < 0.5 ? `@(${Math.floor(rng() * 32) * 4},${pick(REGS)})` : pick(REGS);
  const b = rng() < 0.15 ? `${pick(SYMS)}` : pick(REGS);
  const tail = rng() < 0.22 ? `   ${pick(SYMS)}` : "";
  return `  ${op.padEnd(7, " ")}${a},${b}${tail}`;
}

function makeListing(seed: number, count: number): string[] {
  const rng = evaFlowRng(seed);
  return Array.from({ length: count }, () => listingLine(rng));
}

// ---------------------------------------------------------------------------
// Breach context
// ---------------------------------------------------------------------------

interface FlowState {
  breached: ReadonlySet<string>;
  edgeBreach?: "both" | "either" | "source";
  toggle?: (cellId: string) => void;
}

const FlowStateContext = createContext<FlowState>({ breached: new Set() });

function useCellBreached(cell: { id: string; state?: EvaFlowCellState }) {
  const { breached } = useContext(FlowStateContext);
  return cell.state === "breach" || breached.has(cell.id);
}

// ---------------------------------------------------------------------------
// Nodes
// ---------------------------------------------------------------------------

type StackRF = Node<{ spec: EvaFlowStackNode }, "evaStack">;
type ListingRF = Node<{ spec: EvaFlowListingNode }, "evaListing">;
type LinkRF = Edge<{ cells: [string, string]; double: boolean; weight: 1 | 2 | 3 }, "evaLink">;

function CellHandles({ id, side }: { id: string; side: "l" | "r" }) {
  const position = side === "l" ? Position.Left : Position.Right;
  return (
    <>
      <Handle type="source" id={`${id}:${side}`} position={position} className="eu-flow-handle" isConnectable={false} />
      <Handle type="target" id={`${id}:${side}`} position={position} className="eu-flow-handle" isConnectable={false} />
    </>
  );
}

function StackRow({ cell, index }: { cell: EvaFlowCell; index: number }) {
  const breach = useCellBreached(cell);
  const { toggle } = useContext(FlowStateContext);
  const onClick = toggle
    ? (e: MouseEvent) => {
        e.stopPropagation();
        toggle(cell.id);
      }
    : undefined;
  return (
    <div className="eu-flow-row" data-state={breach ? "breach" : "ok"} data-index={index}>
      <CellHandles id={cell.id} side="l" />
      <span className="eu-flow-row-gutter" aria-hidden />
      <span
        className="eu-flow-cell"
        data-bloom
        onClick={onClick}
        {...(toggle && {
          role: "switch",
          tabIndex: 0,
          "aria-checked": breach,
          "aria-label": `${cell.label ?? cell.id}: ${breach ? "breach" : "ok"}`,
          onKeyDown: (e: KeyboardEvent) => {
            if (e.key !== "Enter" && e.key !== " ") return;
            e.preventDefault();
            e.stopPropagation();
            toggle(cell.id);
          },
        })}
      />
      {cell.label ? (
        <span className="eu-flow-label">
          {cell.label}
          <CellHandles id={cell.id} side="r" />
        </span>
      ) : (
        <span className="eu-flow-label-anchor">
          <CellHandles id={cell.id} side="r" />
        </span>
      )}
    </div>
  );
}

function StackNode({ data }: NodeProps<StackRF>) {
  const spec = data.spec;
  const size = spec.size ?? "md";
  const g = GEOMETRY[size];
  const gutter = spec.gutterWidth ?? g.gutter;
  const cellW = spec.cellWidth ?? g.cell;
  const { breached } = useContext(FlowStateContext);
  const hot = spec.cells.filter((c) => c.state === "breach" || breached.has(c.id)).length;
  const style = {
    "--eu-flow-pitch": `${g.pitch}px`,
    "--eu-flow-gap": `${g.gap}px`,
    "--eu-flow-gutter": `${gutter}px`,
    "--eu-flow-cellw": `${cellW}px`,
  } as CSSProperties;
  const name = spec.name ? <div className="eu-flow-name">{spec.name}</div> : null;
  return (
    <div
      className="eu-flow-stack"
      data-size={size}
      data-hot={hot === 0 ? "none" : hot === spec.cells.length ? "all" : "some"}
      style={style}
    >
      {spec.namePosition === "top" ? name : null}
      <div className="eu-flow-body">
        <div className="eu-flow-gutter" aria-hidden>
          {spec.tags?.map((t) => (
            <span key={`${t.at}-${t.label}`} className="eu-flow-tag" style={{ top: t.at * g.pitch }}>
              {t.label}
            </span>
          ))}
        </div>
        <div className="eu-flow-column" aria-hidden />
        <div className="eu-flow-rows">
          {spec.cells.map((c, i) => (
            <StackRow key={c.id} cell={c} index={i} />
          ))}
        </div>
      </div>
      {spec.namePosition === "top" ? null : name}
      {spec.banner ? (
        <div className="eu-flow-banner">
          <div className="eu-flow-banner-word">
            {Array.from(spec.banner.text).map((ch, i) => (
              <span key={i}>{ch}</span>
            ))}
          </div>
          {spec.banner.sub?.length ? (
            <div className="eu-flow-banner-sub">
              {spec.banner.sub.map((s, i) => (
                <span key={i}>{s}</span>
              ))}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function ListingPort({ id, at }: { id: string; at: number }) {
  const breach = useCellBreached({ id });
  return (
    <span className="eu-flow-port" data-state={breach ? "breach" : "ok"} style={{ top: at * LISTING_LINE }}>
      <CellHandles id={id} side="l" />
      <CellHandles id={id} side="r" />
    </span>
  );
}

function ListingNode({ data }: NodeProps<ListingRF>) {
  const spec = data.spec;
  const count = spec.lines ?? 64;
  // LISTING_ROLL extra lines below the fold: the listing scrolls them in as it falls
  const lines = useMemo(() => makeListing(spec.seed ?? 11, count + LISTING_ROLL), [spec.seed, count]);
  const { breached } = useContext(FlowStateContext);
  const breach = spec.state === "breach" || (spec.ports ?? []).some((p) => breached.has(p.id));
  const side = spec.sideWidth ?? 96;
  return (
    <div
      className="eu-flow-listing"
      data-state={breach ? "breach" : "ok"}
      style={{ "--eu-flow-line": `${LISTING_LINE}px`, "--eu-flow-side": `${side}px` } as CSSProperties}
    >
      {spec.title ? <div className="eu-flow-listing-title">{spec.title}</div> : null}
      <div className="eu-flow-listing-main">
        {side > 0 ? (
          <div className="eu-flow-listing-side" style={{ width: side, height: count * LISTING_LINE }}>
            {spec.sections?.map((s) => (
              <div key={`${s.at}-${s.label}`} className="eu-flow-section" style={{ top: s.at * LISTING_LINE }}>
                <span className="eu-flow-section-label">{s.label}</span>
                {s.rows?.map((r, i) => (
                  <span key={i} className="eu-flow-section-row">
                    {r}
                  </span>
                ))}
              </div>
            ))}
          </div>
        ) : null}
        <div className="eu-flow-listing-box" style={{ width: spec.width ?? 220 }}>
          <div className="eu-flow-lines" style={{ height: count * LISTING_LINE, "--eu-flow-count": count } as CSSProperties}>
            <div className="eu-flow-lines-roll">
              {lines.map((l, i) => (
                <div key={i} className="eu-flow-line" style={{ "--l": Math.min(i, count) } as CSSProperties}>
                  {l || " "}
                </div>
              ))}
            </div>
          </div>
          {spec.ports?.map((p) => (
            <ListingPort key={p.id} id={p.id} at={p.at} />
          ))}
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Edge
// ---------------------------------------------------------------------------

function LinkEdge({ sourceX, sourceY, targetX, targetY, data, selected }: EdgeProps<LinkRF>) {
  const { breached, edgeBreach = "both" } = useContext(FlowStateContext);
  const [a, b] = data?.cells ?? ["", ""];
  const breach =
    edgeBreach === "source"
      ? breached.has(a)
      : edgeBreach === "either"
        ? breached.has(a) || breached.has(b)
        : breached.has(a) && breached.has(b);
  const weight = data?.weight ?? 1;
  const path = `M ${sourceX} ${sourceY} L ${targetX} ${targetY}`;
  const common = {
    "data-state": breach ? "breach" : "ok",
    "data-weight": weight,
    "data-selected": selected ? "" : undefined,
  };
  // a packet races down the link from the end that just fell; it lands as
  // the far cell falls (both use evaFlowLinkTravel), and it runs once
  const hitA = breached.has(a);
  const hitB = breached.has(b);
  const packet =
    hitA !== hitB ? (
      <path
        key={hitA ? "fwd" : "rev"}
        d={path}
        pathLength={1}
        className="eu-flow-packet"
        data-dir={hitA ? "fwd" : "rev"}
        data-weight={weight}
        fill="none"
        style={{ "--eu-flow-travel": `${evaFlowLinkTravel(a, b)}ms` } as CSSProperties}
      />
    ) : null;
  if (!data?.double) {
    return (
      <>
        <BaseEdge path={path} className="eu-flow-edge" interactionWidth={12} {...common} />
        {packet}
      </>
    );
  }
  const dx = targetX - sourceX;
  const dy = targetY - sourceY;
  const len = Math.hypot(dx, dy) || 1;
  const off = 3.2;
  const nx = (-dy / len) * off;
  const ny = (dx / len) * off;
  return (
    <>
      <BaseEdge
        path={`M ${sourceX + nx} ${sourceY + ny} L ${targetX + nx} ${targetY + ny}`}
        className="eu-flow-edge"
        interactionWidth={12}
        {...common}
      />
      <path
        d={`M ${sourceX - nx} ${sourceY - ny} L ${targetX - nx} ${targetY - ny}`}
        className="react-flow__edge-path eu-flow-edge"
        fill="none"
        {...common}
      />
      {packet}
    </>
  );
}

/** Node and edge types, for use with a bare `<ReactFlow>`. Stable references. */
export const evaFlowNodeTypes = { evaStack: StackNode, evaListing: ListingNode };
export const evaFlowEdgeTypes = { evaLink: LinkEdge };

// ---------------------------------------------------------------------------
// Graph -> React Flow
// ---------------------------------------------------------------------------

function splitRef(ref: string): [string, string] {
  const i = ref.indexOf(".");
  return i < 0 ? [ref, ref] : [ref.slice(0, i), ref.slice(i + 1)];
}

/** Map an EvaFlowGraph onto React Flow nodes and edges of the EVA types. */
export function toReactFlow(graph: EvaFlowGraph): { nodes: (StackRF | ListingRF)[]; edges: LinkRF[] } {
  const nodes = graph.nodes.map((n) =>
    n.type === "stack"
      ? ({ id: n.id, type: "evaStack", position: n.position, data: { spec: n } } as StackRF)
      : ({ id: n.id, type: "evaListing", position: n.position, data: { spec: n } } as ListingRF),
  );
  const edges = graph.links.map((l) => {
    const [s, sc] = splitRef(l.from);
    const [t, tc] = splitRef(l.to);
    return {
      id: l.id,
      type: "evaLink",
      source: s,
      target: t,
      sourceHandle: `${sc}:${(l.fromSide ?? "right") === "right" ? "r" : "l"}`,
      targetHandle: `${tc}:${(l.toSide ?? "left") === "left" ? "l" : "r"}`,
      data: { cells: [sc, tc], double: !!l.double, weight: l.weight ?? 1 },
    } as LinkRF;
  });
  return { nodes, edges };
}

// ---------------------------------------------------------------------------
// Intrusion: a deterministic, stepped spread
// ---------------------------------------------------------------------------

export interface EvaFlowIntrusionOptions {
  /** Seed for the spread. Same seed + graph = same sequence. Default 4. */
  seed?: number;
  /** Where it starts: a node id (the whole stack floods first) or a cell id. */
  origin?: string;
  /** Node ids the spread never enters (the main stack holds in the clip). */
  protect?: string[];
  /** Milliseconds between flips inside an infected node (a cascade outward
   *  from each entry point). Default 66, two frames at 30 fps. */
  interval?: number;
  /** Fraction of reachable cells that fall before it stops. Default 0.9. */
  extent?: number;
}

/** How long a packet takes to cross a link, 150 to 250 ms, fixed per link.
 *  The plan and the edge both use it, so a cell flips as its packet lands. */
export function evaFlowLinkTravel(from: string, to: string) {
  let h = 2166136261;
  for (const ch of `${from}>${to}`) h = Math.imul(h ^ ch.charCodeAt(0), 16777619);
  return 150 + ((h >>> 0) % 101);
}

/** The plan: an ordered list of flips (several cells may flip on one tick),
 *  the wait before each, and each tick's time from the start. A node falls
 *  in a cascade outward from wherever it was hit; a fallen cell launches a
 *  packet down each of its links, and the cell at the other end falls when
 *  the packet lands. */
export function planEvaFlowIntrusion(graph: EvaFlowGraph, opts: EvaFlowIntrusionOptions = {}) {
  const rng = evaFlowRng(opts.seed ?? 4);
  const interval = opts.interval ?? 66;
  const protect = new Set(opts.protect ?? []);
  const owner = new Map<string, string>();
  const order = new Map<string, string[]>(); // node -> its cells, top to bottom
  for (const n of graph.nodes) {
    if (protect.has(n.id)) continue;
    const ids =
      n.type === "stack" ? n.cells.map((c) => c.id) : [...(n.ports ?? [])].sort((p, q) => p.at - q.at).map((p) => p.id);
    ids.forEach((c) => owner.set(c, n.id));
    order.set(n.id, ids);
  }
  const links = new Map<string, { to: string; travel: number }[]>();
  for (const l of graph.links) {
    const a = splitRef(l.from)[1];
    const b = splitRef(l.to)[1];
    const travel = evaFlowLinkTravel(a, b);
    links.set(a, [...(links.get(a) ?? []), { to: b, travel }]);
    links.set(b, [...(links.get(b) ?? []), { to: a, travel }]);
  }
  const all = [...owner.keys()];
  const originNode = opts.origin && !owner.has(opts.origin) ? opts.origin : undefined;
  const start =
    opts.origin && owner.has(opts.origin)
      ? opts.origin
      : (() => {
          const cells = all.filter((c) => owner.get(c) === (originNode ?? owner.get(all[0])));
          return cells[Math.floor(rng() * cells.length)] ?? all[0];
        })();
  const target = Math.max(1, Math.round(all.length * (opts.extent ?? 0.9)));

  // a small event queue: [time, cell]
  const due = new Map<string, number>();
  const hitAt = new Map<string, number>();
  const cascading = new Set<string>();
  const queue: [number, string][] = [];
  const push = (t: number, c: string) => {
    if (!owner.has(c) || hitAt.has(c)) return;
    if ((due.get(c) ?? Infinity) <= t) return;
    due.set(c, t);
    queue.push([t, c]);
  };
  const lead = Math.round(interval * 0.5);
  push(lead, start);
  while (queue.length && hitAt.size < target) {
    queue.sort((p, q) => p[0] - q[0] || (p[1] < q[1] ? -1 : 1));
    const [t, c] = queue.shift()!;
    if (hitAt.has(c) || due.get(c) !== t) continue;
    hitAt.set(c, t);
    for (const l of links.get(c) ?? []) push(t + l.travel, l.to);
    // the cascade: each tick the node's fallen run grows by two or three cells at each end
    const node = owner.get(c)!;
    if (!cascading.has(node)) {
      cascading.add(node);
      const ids = order.get(node)!;
      let tick = t;
      let lo = ids.indexOf(c);
      let hi = lo;
      while (lo > 0 || hi < ids.length - 1) {
        tick += Math.round(interval * (0.85 + rng() * 0.4));
        const nlo = Math.max(0, lo - 2 - (rng() < 0.5 ? 1 : 0));
        const nhi = Math.min(ids.length - 1, hi + 2 + (rng() < 0.5 ? 1 : 0));
        for (let j = nlo; j < lo; j++) push(tick, ids[j]);
        for (let j = hi + 1; j <= nhi; j++) push(tick, ids[j]);
        lo = nlo;
        hi = nhi;
      }
    }
  }
  // group flips that land within the same 16 ms into one tick
  const flips = [...hitAt].sort((p, q) => p[1] - q[1]);
  const steps: string[][] = [];
  const times: number[] = [];
  for (const [c, t] of flips) {
    if (times.length && t - times[times.length - 1] < 16) steps[steps.length - 1].push(c);
    else {
      steps.push([c]);
      times.push(t);
    }
  }
  const delays = times.map((t, i) => t - (i ? times[i - 1] : 0));
  return { steps, delays, times };
}

const subscribeNothing = () => () => {};

/**
 * Drives the spread. `start()` runs it against the clock (or jumps to the
 * end under prefers-reduced-motion), `purge()` resets to all mint.
 */
export function useEvaFlowIntrusion(graph: EvaFlowGraph, opts: EvaFlowIntrusionOptions = {}) {
  const { seed, origin, interval, extent } = opts;
  const protectKey = (opts.protect ?? []).join("|");
  const plan = useMemo(
    () => planEvaFlowIntrusion(graph, { seed, origin, interval, extent, protect: protectKey ? protectKey.split("|") : [] }),
    [graph, seed, origin, interval, extent, protectKey],
  );
  const [step, setStep] = useState(0);
  const [running, setRunning] = useState(false);
  const t0 = useRef(0);
  const total = plan.steps.length;
  const active = running && step < total;

  // scheduled against the start time, so timer lateness never adds up and
  // the flips stay in step with the packets drawn on the links
  useEffect(() => {
    if (!active) return;
    const wait = Math.max(0, t0.current + plan.times[step] - performance.now());
    const t = window.setTimeout(() => {
      const now = performance.now() - t0.current;
      let next = step + 1;
      while (next < total && plan.times[next] <= now) next++;
      setStep(next);
    }, wait);
    return () => window.clearTimeout(t);
  }, [active, step, total, plan]);

  const breached = useMemo(() => plan.steps.slice(0, step).flat(), [plan, step]);

  const start = useCallback(() => {
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (reduce) {
      setStep(total);
      setRunning(false);
      return;
    }
    t0.current = performance.now();
    setStep(0);
    setRunning(true);
  }, [total]);
  const stop = useCallback(() => setRunning(false), []);
  const purge = useCallback(() => {
    setRunning(false);
    setStep(0);
  }, []);
  const complete = useCallback(() => {
    setRunning(false);
    setStep(total);
  }, [total]);

  return { breached, running: active, step, total, done: step >= total, start, stop, purge, complete };
}

// ---------------------------------------------------------------------------
// EvaFlow
// ---------------------------------------------------------------------------

export interface EvaFlowProps
  extends Omit<ReactFlowProps<StackRF | ListingRF, LinkRF>, "nodes" | "edges" | "nodeTypes" | "edgeTypes" | "defaultNodes" | "defaultEdges" | "height"> {
  graph: EvaFlowGraph;
  /** Breached cell/port ids (controlled). Cells with `state: "breach"` are breached regardless. */
  breached?: string[];
  /** Initial breached ids when uncontrolled. */
  defaultBreached?: string[];
  /** Called when a cell is clicked (interactive only): the new breached list. */
  onBreachedChange?: (ids: string[]) => void;
  /** Pan, zoom, drag and click-to-flip. false renders a still picture. Default true. */
  interactive?: boolean;
  /** Show the restyled zoom/fit controls. Default true when interactive. */
  controls?: boolean;
  /**
   * When a line turns red. "both" (default): once both of its ends have
   * fallen, as on the show's screen, where lines from the untouched main
   * stack stay mint. "either": as soon as one end falls. "source": when the
   * cell it leaves from falls.
   */
  edgeBreach?: "both" | "either" | "source";
  /** Frame height. Default 560. */
  height?: number | string;
  /**
   * On screens 600 px wide or less, frame only the leftmost stack (of the
   * fitViewOptions nodes, if given) so the type stays readable; the rest is a
   * pan away. Default true.
   */
  phoneFit?: boolean;
}

const DEFAULT_FIT = { padding: 0.06 };

/* phones: fitting a whole wall into 340 px shrinks its type to about 3 px, so
   on a narrow screen the first view frames the leftmost stack at a size
   that reads, and the rest is a pan away */
const NARROW_QUERY = "(max-width: 600px)";
function subscribeNarrow(cb: () => void) {
  const mq = window.matchMedia(NARROW_QUERY);
  mq.addEventListener("change", cb);
  return () => mq.removeEventListener("change", cb);
}
const isNarrow = () => window.matchMedia(NARROW_QUERY).matches;
const notNarrow = () => false;

export function EvaFlow({
  graph,
  breached,
  defaultBreached,
  onBreachedChange,
  interactive = true,
  edgeBreach = "both",
  controls,
  height = 560,
  phoneFit = true,
  className,
  style,
  fitView = true,
  fitViewOptions,
  children,
  ...rest
}: EvaFlowProps) {
  const mounted = useSyncExternalStore(subscribeNothing, () => true, () => false);
  const narrow = useSyncExternalStore(subscribeNarrow, isNarrow, notNarrow);
  const initial = useMemo(() => toReactFlow(graph), [graph]);
  const fit = useMemo(() => {
    const base: NonNullable<EvaFlowProps["fitViewOptions"]> = fitViewOptions ?? DEFAULT_FIT;
    if (!narrow || !phoneFit) return base;
    const pool = base.nodes?.length ? new Set(base.nodes.map((n) => n.id)) : null;
    const candidates = graph.nodes.filter((n) => !pool || pool.has(n.id));
    if (candidates.length < 3) return base;
    const byX = [...candidates].sort((a, b) => a.position.x - b.position.x);
    const first = byX.find((n) => n.type === "stack") ?? byX[0];
    return { ...base, padding: 0.1, nodes: [{ id: first.id }] };
  }, [fitViewOptions, narrow, phoneFit, graph]);
  const [nodes, setNodes, onNodesChange] = useNodesState(initial.nodes);
  const [seenGraph, setSeenGraph] = useState(graph);
  if (seenGraph !== graph) {
    setSeenGraph(graph);
    setNodes(initial.nodes);
  }

  const [inner, setInner] = useState<string[]>(defaultBreached ?? []);
  const list = breached ?? inner;
  const set = useMemo(() => new Set(list), [list]);
  const toggle = useCallback(
    (id: string) => {
      const next = set.has(id) ? list.filter((x) => x !== id) : [...list, id];
      if (breached === undefined) setInner(next);
      onBreachedChange?.(next);
    },
    [set, list, breached, onBreachedChange],
  );
  const ctx = useMemo<FlowState>(
    () => ({ breached: set, edgeBreach, toggle: interactive && onBreachedChange ? toggle : undefined }),
    [set, edgeBreach, interactive, onBreachedChange, toggle],
  );

  const frameStyle = { height, ...style } as CSSProperties;
  const cls = ["eu-flow", className].filter(Boolean).join(" ");
  const anyHot = list.length > 0 || graph.nodes.some((n) => n.type === "stack" && n.cells.some((c) => c.state === "breach"));

  if (!mounted) return <div className={cls} style={frameStyle} data-intrusion={anyHot ? "" : undefined} aria-hidden />;

  return (
    <FlowStateContext.Provider value={ctx}>
      <div className={cls} style={frameStyle} data-intrusion={anyHot ? "" : undefined}>
      <ReactFlow<StackRF | ListingRF, LinkRF>
        key={narrow ? "narrow" : "wide"}
        nodes={nodes}
        edges={initial.edges}
        onNodesChange={onNodesChange}
        nodeTypes={evaFlowNodeTypes}
        edgeTypes={evaFlowEdgeTypes}
        fitView={fitView}
        fitViewOptions={fit}
        minZoom={0.2}
        maxZoom={4}
        nodesConnectable={false}
        edgesFocusable={false}
        nodesDraggable={interactive}
        elementsSelectable={interactive}
        panOnDrag={interactive}
        zoomOnScroll={interactive}
        zoomOnPinch={interactive}
        zoomOnDoubleClick={interactive}
        /* A plain wheel scrolls the page; Ctrl/Cmd + wheel or a pinch zooms. */
        preventScrolling={false}
        {...rest}
      >
        {(controls ?? interactive) ? (
          <Controls className="eu-flow-controls" position="top-right" showInteractive={false} fitViewOptions={fit} />
        ) : null}
        {children}
      </ReactFlow>
      </div>
    </FlowStateContext.Provider>
  );
}

export type EvaFlowInstance = ReactFlowInstance<StackRF | ListingRF, LinkRF>;

// ---------------------------------------------------------------------------
// Sample: the screen from the show, re-labelled
// ---------------------------------------------------------------------------

function column(prefix: string, labels: string[]): EvaFlowCell[] {
  return labels.map((label, i) => ({ id: `${prefix}${i}`, label: label || undefined }));
}

export const EVA_FLOW_SAMPLE: EvaFlowGraph = {
  nodes: [
    {
      id: "main",
      type: "stack",
      size: "lg",
      position: { x: -60, y: -40 },
      tags: [
        { at: 0, label: "A-4" },
        { at: 6, label: "B-4" },
        { at: 15, label: "C-4" },
        { at: 17, label: "D-4" },
        { at: 19, label: "E-4" },
      ],
      cells: column("m", [
        "pushq", "pushq 2", "", "clrw 0", "rdblk", "", "", "", "",
        "fetch 1", "pushq", "mskint", "lpcnt 3", "", "", "",
        "shfl", "trap 2", "", "", "ptr, q", "movq", "kbrk",
      ]),
      banner: { text: "MAIN", sub: ["kmain", "rv 4", "op 1.3", "k4 sys"] },
    },
    {
      id: "dma",
      type: "stack",
      position: { x: 236, y: -34 },
      name: "DMAsys",
      namePosition: "top",
      tags: [
        { at: 0, label: "A-2" },
        { at: 3, label: "B-2" },
        { at: 13, label: "D-2" },
        { at: 15, label: "E-2" },
      ],
      cells: column("d", [
        "ldwrd", "bkslot", "", "rdwr word", "bkslot", "dmaxfr", "hndler", "data", "close", "",
        "", "stbyte", "header", "", "xchg word", "dmapr",
      ]),
    },
    {
      id: "sync",
      type: "stack",
      position: { x: 172, y: 300 },
      name: "SYNCsys",
      gutterWidth: 40,
      cellWidth: 60,
      tags: [
        { at: 0, label: "A-3" },
        { at: 6, label: "B-3" },
        { at: 9, label: "C-3" },
      ],
      cells: column("s", [
        "popq", "popl", "popdq", "", "wrblk", "flags", "wrt-xchg", "ofs write", "wrtfl", "",
        "", "flags", "end of blk", "", "", "pushq", "write", "jcnt_2", "popcs", "",
        "", "jzerr09", "rts", "wrt close", "flags", "close", "",
      ]),
    },
    {
      id: "kr",
      type: "stack",
      position: { x: 448, y: 150 },
      name: "KRsys",
      tags: [
        { at: 0, label: "A-1" },
        { at: 6, label: "B-1" },
        { at: 7, label: "C-1" },
        { at: 10, label: "D-1" },
        { at: 12, label: "E-1" },
      ],
      cells: column("k", [
        "cmpwrd", "", "", "movl ofs", "fetch time", "", "", "", "", "loadq",
        "movxa", "ldxw", "movkey", "movbmp", "int2b", "close 1", "close 2", "movkey", "movb 1",
        "int2b", "close 1", "cmpwrd", "restore", "divq 2",
      ]),
    },
    {
      id: "qprog",
      type: "listing",
      position: { x: 650, y: 40 },
      title: "Q-prog",
      lines: 70,
      seed: 23,
      width: 222,
      sideWidth: 120,
      sections: [
        { at: 0, label: "regbl_0a", rows: ["jzpara_k_c", "rmbal. 'c'", "jzpara_wsp", "", "jzerr_11", "lochl. 1:", "rmbal. 'q'"] },
        { at: 10, label: "intsrv_ii", rows: ["rmbal. 'p'", "jzpara_rs", "lochl", "rmbal. 'f'", "", "", "lochl", "rmbal. 's'"] },
        { at: 20, label: "dmatx_pts", rows: ["lochl", "lochl", "rmbal. 'k'", "jzpara_rs", "lochl", "", "", "jzpara_rs", "rmbal. 't'", "jzpara_1", "'n'", "w_s"] },
        { at: 39, label: "vectr_1", rows: ["rmbal. 'r'", "jzpara_i", "", "jzpara_tag", "", "", "jzerr_01", "callrd_spare", "callget_ntw"] },
      ],
      ports: [
        { id: "q0", at: 9 },
        { id: "q1", at: 10 },
        { id: "q2", at: 37 },
      ],
    },
    {
      id: "trace",
      type: "listing",
      position: { x: 990, y: -60 },
      lines: 96,
      seed: 91,
      width: 250,
      sideWidth: 0,
      state: "breach",
    },
  ],
  links: [
    { id: "main-dma-a", from: "main.m2", to: "dma.d1", weight: 1 },
    { id: "main-dma-b", from: "main.m1", to: "dma.d14", weight: 1 },
    { id: "main-sync", from: "main.m20", to: "sync.s0", weight: 1 },
    { id: "dma-kr", from: "dma.d8", to: "kr.k1", weight: 1 },
    { id: "sync-kr", from: "sync.s2", to: "kr.k10", weight: 1 },
    { id: "kr-q-a", from: "kr.k0", to: "qprog.q0", double: true, weight: 2 },
    { id: "kr-q-b", from: "kr.k4", to: "qprog.q2", weight: 3 },
  ],
};

/** Frames the sample like the camera: MAIN and the trace panel are cropped at the edges. */
export const EVA_FLOW_SAMPLE_FIT = {
  padding: 0.03,
  nodes: [{ id: "dma" }, { id: "sync" }, { id: "kr" }, { id: "qprog" }],
};
