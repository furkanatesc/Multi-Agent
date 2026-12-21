"use client";

import "./styles/evangelion-system-map.css";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
  type RefObject,
} from "react";
import { playSfx } from "./sfx";

/**
 * EvaSystemMap: an extendable system diagram after the show's three-computer
 * decision screen.
 *
 * Nodes are flat cut-corner slabs, each labelled name·number and filled by its
 * status; links are thick bars. A failed node turns red and every bar that
 * touches it snaps: two stubs with slanted ends and a gap between them. The
 * centre node (optional) is drawn as the long plate the bars run into, and a
 * file block in the corner reads out the plate lines or the selected node.
 *
 * Layouts:
 * - "triad": exactly three slabs around the centre plate, the reference
 *   composition. Slots go counter-clockwise from the lower right: the first
 *   node sits lower right, the second on top, the third lower left. Each
 *   slab carries a vertical verdict plate.
 * - "clusters": every group is a cluster round its own hub (the node with
 *   `hub: true`, else the group's first node); the groups sit round the centre.
 *   Kubernetes nodes and their pods, regions and their vehicles.
 * - "ring": every node on one ring round the centre.
 * - "auto" (default): triad for three ungrouped nodes, clusters when any node
 *   has a group, ring otherwise.
 *
 * One drawing for every theme: SVG, restyled in CSS only
 * (app/ui/evangelion/evangelion-system-map.css). Motion is stepped, never eased:
 * packets step along the live bars and a slab whose status changes flickers
 * between its old and new fill. Time comes from requestAnimationFrame and
 * performance.now(); nothing runs offscreen, in a hidden tab, or under
 * prefers-reduced-motion.
 */

/* ---- public types --------------------------------------------------------- */
export type SystemMapStatus = "ok" | "warn" | "fail" | "offline" | "idle";
export type SystemMapVerdict = "approve" | "reject" | "pending";
export type SystemMapLayout = "auto" | "triad" | "clusters" | "ring";
export type SystemMapAlert = "standby" | "contact" | "critical" | "berserk";

export interface SystemMapNode {
  id: string;
  label: string;
  /** printed after the label: CORTEX·2, API·7F9C */
  code?: string;
  /** free text: "chamber", "node", "pod", "vehicle" … Read out on select, exposed as data-kind. */
  kind?: string;
  status?: SystemMapStatus;
  verdict?: SystemMapVerdict;
  group?: string;
  /** the group's hub in the clusters layout (default: the group's first node) */
  hub?: boolean;
  /** short live value printed in the slab: "62%", "CPU 41%" */
  value?: string;
  /** extra lines for the file block when the node is selected */
  meta?: string[];
}

export interface SystemMapLink {
  from: string;
  to: string;
  /** "fail" severs the bar; a failed endpoint severs it too. "offline" draws no bar, only a dashed trace. */
  status?: SystemMapStatus;
  label?: string;
  weight?: 1 | 2 | 3;
}

export interface SystemMapGroup {
  id: string;
  label: string;
  code?: string;
}

export interface SystemMapPlate {
  /** CODE : 204 */
  code?: string;
  /** the file block under the code line */
  lines?: string[];
  /** the large kanji title in the opposite corner, e.g. 決議 */
  title?: string;
  /** the boxed result beside the title */
  result?: { label: string; tone?: SystemMapStatus };
}

export interface EvaSystemMapData {
  nodes: SystemMapNode[];
  links?: SystemMapLink[];
  groups?: SystemMapGroup[];
  /** id of the node drawn as the centre plate */
  center?: string;
  plate?: SystemMapPlate;
  layout?: SystemMapLayout;
}

export interface EvaSystemMapProps extends EvaSystemMapData {
  /** controlled selected node id */
  selected?: string | null;
  defaultSelected?: string | null;
  onSelect?: (node: SystemMapNode | null) => void;
  /** shorter frame and file block, for a dashboard card */
  compact?: boolean;
  /** packets on the live bars and the status flicker (default true) */
  animate?: boolean;
  /** below this many CSS px per drawing unit the map scrolls sideways instead of shrinking (default 0.62) */
  minScale?: number;
  className?: string;
  style?: CSSProperties;
  "aria-label"?: string;
}

/* ---- geometry ------------------------------------------------------------- */
type Corner = "tl" | "tr" | "br" | "bl";
type Pt = { x: number; y: number };

type Placed = {
  node: SystemMapNode;
  status: SystemMapStatus;
  x: number;
  y: number;
  w: number;
  h: number;
  cuts: Corner[];
  cut: number;
  core: boolean;
  fs: number;
  /** triad: which side the vertical verdict plate goes */
  verdictSide?: "left" | "right";
};

/** `right`: the label sits at the frame's right end, away from the bar that comes in from the centre */
type Frame = { id: string; label: string; x: number; y: number; w: number; h: number; right: boolean };

type Layout = {
  kind: Exclude<SystemMapLayout, "auto">;
  vb: { x: number; y: number; w: number; h: number };
  placed: Placed[];
  frames: Frame[];
  /** bar half-width per weight unit */
  bar: number;
  file: { x: number; y: number; fs: number; max: number; width: number };
  title?: { x: number; y: number; fs: number };
};

const f1 = (n: number) => Math.round(n * 10) / 10;

function slabPoints(p: Pick<Placed, "x" | "y" | "w" | "h" | "cuts" | "cut">): string {
  const { x, y, w, h, cuts, cut: c } = p;
  const l = x - w / 2;
  const r = x + w / 2;
  const t = y - h / 2;
  const b = y + h / 2;
  const pts: [number, number][] = [];
  if (cuts.includes("tl")) pts.push([l, t + c], [l + c, t]);
  else pts.push([l, t]);
  if (cuts.includes("tr")) pts.push([r - c, t], [r, t + c]);
  else pts.push([r, t]);
  if (cuts.includes("br")) pts.push([r, b - c], [r - c, b]);
  else pts.push([r, b]);
  if (cuts.includes("bl")) pts.push([l + c, b], [l, b - c]);
  else pts.push([l, b]);
  return pts.map(([a, d]) => `${f1(a)},${f1(d)}`).join(" ");
}

/** the corners a slab cuts so it faces (dx, dy) */
function facing(dx: number, dy: number): Corner[] {
  const ax = Math.abs(dx);
  const ay = Math.abs(dy);
  if (ax < 1e-6 && ay < 1e-6) return ["br"];
  if (ay > ax * 2.2) return dy > 0 ? ["bl", "br"] : ["tl", "tr"];
  if (ax > ay * 2.2) return dx > 0 ? ["tr", "br"] : ["tl", "bl"];
  if (dx > 0) return dy > 0 ? ["br"] : ["tr"];
  return dy > 0 ? ["bl"] : ["tl"];
}

/** where the ray from the centre of a box towards `to` leaves the box */
function exitPoint(p: Placed, to: Pt): Pt {
  const dx = to.x - p.x;
  const dy = to.y - p.y;
  const tx = Math.abs(dx) > 1e-6 ? p.w / 2 / Math.abs(dx) : Infinity;
  const ty = Math.abs(dy) > 1e-6 ? p.h / 2 / Math.abs(dy) : Infinity;
  const t = Math.min(tx, ty, 1);
  return { x: p.x + dx * t, y: p.y + dy * t };
}

type Box = { l: number; t: number; r: number; b: number };
const boxOf = (p: { x: number; y: number; w: number; h: number }, pad = 0): Box => ({
  l: p.x - p.w / 2 - pad,
  t: p.y - p.h / 2 - pad,
  r: p.x + p.w / 2 + pad,
  b: p.y + p.h / 2 + pad,
});
const overlaps = (a: Box, b: Box) => a.l < b.r && b.l < a.r && a.t < b.b && b.t < a.b;
const unionBox = (bs: Box[]): Box =>
  bs.reduce(
    (u, b) => ({ l: Math.min(u.l, b.l), t: Math.min(u.t, b.t), r: Math.max(u.r, b.r), b: Math.max(u.b, b.b) }),
    { l: Infinity, t: Infinity, r: -Infinity, b: -Infinity },
  );

/* ---- layouts -------------------------------------------------------------- */
function resolveLayout(data: EvaSystemMapData): Exclude<SystemMapLayout, "auto"> {
  if (data.layout && data.layout !== "auto") return data.layout;
  const outer = data.nodes.filter((n) => n.id !== data.center);
  if (outer.length === 3 && outer.every((n) => !n.group)) return "triad";
  if (outer.some((n) => n.group)) return "clusters";
  return "ring";
}

function layoutTriad(data: EvaSystemMapData, compact: boolean): Layout {
  const W = 720;
  const H = compact ? 244 : 400;
  const outer = data.nodes.filter((n) => n.id !== data.center).slice(0, 3);
  const core = data.nodes.find((n) => n.id === data.center);
  const cx = W / 2;
  const coreY = H * (compact ? 0.585 : 0.565);
  const lowY = H * (compact ? 0.775 : 0.76);
  const lowH = H * (compact ? 0.38 : 0.34);
  const topH = H * (compact ? 0.41 : 0.37);
  const topY = H * (compact ? 0.235 : 0.245);
  const slabW = W * 0.28;
  const lowX = W * 0.205;
  const fs = compact ? 20 : 24;
  const slots: { x: number; y: number; w: number; h: number; cuts: Corner[]; side: "left" | "right" }[] = [
    { x: W - lowX, y: lowY, w: slabW, h: lowH, cuts: ["tl"], side: "right" },
    { x: cx, y: topY, w: W * 0.33, h: topH, cuts: ["bl", "br"], side: "right" },
    { x: lowX, y: lowY, w: slabW, h: lowH, cuts: ["tr"], side: "left" },
  ];
  const placed: Placed[] = outer.map((node, i) => {
    const s = slots[i];
    return {
      node,
      status: node.status ?? "ok",
      x: s.x,
      y: s.y,
      w: s.w,
      h: s.h,
      cuts: s.cuts,
      cut: Math.min(s.w, s.h) * 0.42,
      core: false,
      fs,
      verdictSide: s.side,
    };
  });
  if (core) {
    placed.push({
      node: core,
      status: core.status ?? "ok",
      x: cx,
      y: coreY,
      w: W * 0.17,
      h: compact ? 30 : 38,
      cuts: [],
      cut: 0,
      core: true,
      fs: compact ? 17 : 21,
    });
  }
  return {
    kind: "triad",
    vb: { x: 0, y: 0, w: W, h: H },
    placed,
    frames: [],
    bar: compact ? 3.6 : 4.2,
    file: { x: 14, y: compact ? 20 : 24, fs: compact ? 10.5 : 11.5, max: compact ? 4 : 6, width: W * 0.32 },
    title: { x: W - 14, y: compact ? 36 : 50, fs: compact ? 30 : 42 },
  };
}

function slabSize(count: number) {
  if (count <= 12) return { w: 96, h: 40, fs: 13 };
  if (count <= 24) return { w: 84, h: 34, fs: 12 };
  return { w: 74, h: 30, fs: 11 };
}

/** place members round a hub on an ellipse, on an arc that opens away from `away` (radians) */
function ring(
  hub: Pt & { w: number; h: number },
  count: number,
  size: { w: number; h: number },
  around: number,
  span: number,
): Pt[] {
  if (count === 0) return [];
  const angles = (r: number) =>
    Array.from({ length: count }, (_, i) =>
      count === 1 ? around : around - span / 2 + (span * i) / (span >= Math.PI * 1.99 ? count : count - 1),
    ).map((a) => ({ x: hub.x + Math.cos(a) * r * 1.35, y: hub.y + Math.sin(a) * r * 0.78 }));
  const hubBox = boxOf(hub, 10);
  for (let r = Math.max(hub.h, size.h) + 20; r < 900; r += 4) {
    const pts = angles(r);
    const boxes = pts.map((p) => boxOf({ ...p, ...size }, 6));
    let ok = boxes.every((b) => !overlaps(b, hubBox));
    for (let i = 0; ok && i < boxes.length; i++)
      for (let j = i + 1; ok && j < boxes.length; j++) if (overlaps(boxes[i], boxes[j])) ok = false;
    if (ok) return pts;
  }
  return angles(900);
}

function layoutClusters(data: EvaSystemMapData, compact: boolean, mode: "clusters" | "ring"): Layout {
  const core = data.nodes.find((n) => n.id === data.center);
  const outer = data.nodes.filter((n) => n.id !== data.center);
  const size = slabSize(outer.length);
  const hubSize = { w: Math.round(size.w * 1.22), h: Math.round(size.h * 1.22) };
  const coreBox = core ? { x: 0, y: 0, w: Math.max(150, core.label.length * 13 + 40), h: 44 } : null;
  const placed: Placed[] = [];
  const frames: Frame[] = [];

  const mk = (node: SystemMapNode, p: Pt, s: { w: number; h: number }, fs: number, toward: Pt): Placed => ({
    node,
    status: node.status ?? "ok",
    x: p.x,
    y: p.y,
    w: s.w,
    h: s.h,
    cuts: facing(toward.x - p.x, toward.y - p.y),
    cut: Math.min(s.w, s.h) * 0.4,
    core: false,
    fs,
  });

  if (mode === "ring") {
    const centre = { x: 0, y: 0, w: coreBox?.w ?? 20, h: coreBox?.h ?? 20 };
    const pts = ring(centre, outer.length, size, -Math.PI / 2, Math.PI * 2);
    outer.forEach((n, i) => placed.push(mk(n, pts[i], size, size.fs, { x: 0, y: 0 })));
  } else {
    // groups in declared order, then any undeclared, then the ungrouped as one
    const ids: string[] = [];
    for (const g of data.groups ?? []) ids.push(g.id);
    for (const n of outer) if (n.group && !ids.includes(n.group)) ids.push(n.group);
    const UNGROUPED = "\u0000";
    if (outer.some((n) => !n.group)) ids.push(UNGROUPED);
    const G = ids.length;
    const start = -Math.PI / 2 + (G % 2 === 0 ? Math.PI / G : 0);

    type Built = { id: string; dir: number; items: { node: SystemMapNode; p: Pt; hub: boolean }[]; box: Box };
    const built: Built[] = ids.map((gid, gi) => {
      const members = outer.filter((n) => (gid === UNGROUPED ? !n.group : n.group === gid));
      const hubNode = gid === UNGROUPED ? undefined : (members.find((n) => n.hub) ?? members[0]);
      const rest = members.filter((n) => n !== hubNode);
      const dir = G === 1 && !core ? -Math.PI / 2 : start + (gi * Math.PI * 2) / G;
      const hubP = { x: 0, y: 0, w: hubNode ? hubSize.w : 8, h: hubNode ? hubSize.h : 8 };
      const span = G === 1 && !core ? Math.PI * 2 : Math.min(Math.PI * 1.6, Math.max(0, rest.length - 1) * 0.62);
      const pts = ring(hubP, rest.length, size, dir, span);
      const items = [
        ...(hubNode ? [{ node: hubNode, p: { x: 0, y: 0 }, hub: true }] : []),
        ...rest.map((node, i) => ({ node, p: pts[i], hub: false })),
      ];
      const box = unionBox(items.map((it) => boxOf({ ...it.p, ...(it.hub ? hubSize : size) }, 10)));
      return { id: gid, dir, items, box };
    });

    // push the groups out from the centre until nothing overlaps
    const shifted = (b: Built, d: number) => {
      const ox = Math.cos(b.dir) * d * 1.45;
      const oy = Math.sin(b.dir) * d;
      return { ox, oy, box: { l: b.box.l + ox, r: b.box.r + ox, t: b.box.t + oy, b: b.box.b + oy } };
    };
    const coreHit = coreBox ? boxOf(coreBox, 26) : null;
    let d = G === 1 && !core ? 0 : 40;
    for (; d < 2000; d += 6) {
      const bs = built.map((b) => shifted(b, d).box);
      const pad = (x: Box): Box => ({ l: x.l - 14, t: x.t - 22, r: x.r + 14, b: x.b + 14 });
      let ok = !coreHit || bs.every((b) => !overlaps(pad(b), coreHit));
      for (let i = 0; ok && i < bs.length; i++)
        for (let j = i + 1; ok && j < bs.length; j++) if (overlaps(pad(bs[i]), pad(bs[j]))) ok = false;
      if (ok) break;
    }
    for (const b of built) {
      const { ox, oy, box } = shifted(b, d);
      const hubAt = { x: ox, y: oy };
      for (const it of b.items) {
        const p = { x: it.p.x + ox, y: it.p.y + oy };
        placed.push(
          it.hub
            ? mk(it.node, p, hubSize, size.fs + 1, coreBox ? { x: 0, y: 0 } : { x: p.x, y: p.y + 1 })
            : mk(it.node, p, size, size.fs, hubAt),
        );
      }
      const g = data.groups?.find((x) => x.id === b.id);
      if (b.id !== UNGROUPED)
        frames.push({
          id: b.id,
          label: g ? (g.code ? `${g.label} · ${g.code}` : g.label) : b.id.toUpperCase(),
          x: box.l,
          y: box.t,
          w: box.r - box.l,
          h: box.b - box.t,
          right: (box.l + box.r) / 2 > 1,
        });
    }
  }

  if (core && coreBox) {
    placed.push({
      node: core,
      status: core.status ?? "ok",
      ...coreBox,
      cuts: [],
      cut: 0,
      core: true,
      fs: 20,
    });
  }

  // frame the drawing; a header band above it holds the file block and title
  const all = unionBox([...placed.map((p) => boxOf(p, 4)), ...frames.map((f) => ({ l: f.x, t: f.y - 16, r: f.x + f.w, b: f.y + f.h }))]);
  // the file block: a code line and up to `max` lines under it
  const fileMax = compact ? 3 : 5;
  const header = Math.round(11.5 * 1.45 + fileMax * 11.5 * 1.22 + 18);
  const pad = 18;
  const vb = { x: all.l - pad, y: all.t - pad - header, w: all.r - all.l + pad * 2, h: all.b - all.t + pad * 2 + header };
  if (vb.w < 640) {
    vb.x -= (640 - vb.w) / 2;
    vb.w = 640;
  }
  return {
    kind: mode,
    vb,
    placed,
    frames,
    bar: 2.2,
    file: { x: vb.x + 14, y: vb.y + 22, fs: 11.5, max: fileMax, width: vb.w * 0.5 },
    title: { x: vb.x + vb.w - 14, y: vb.y + (compact ? 44 : 52), fs: compact ? 30 : 38 },
  };
}

/* ---- sever / packet geometry --------------------------------------------- */
type Seg = { a: Pt; b: Pt };

/** a bar as a polygon; `slantA` / `slantB` cut that end at an angle */
function barPoints(a: Pt, b: Pt, hw: number, slantA = 0, slantB = 0): string {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const len = Math.hypot(dx, dy) || 1;
  const ux = dx / len;
  const uy = dy / len;
  const nx = -uy * hw;
  const ny = ux * hw;
  const pts: [number, number][] = [
    [a.x + nx + ux * slantA, a.y + ny + uy * slantA],
    [b.x + nx - ux * slantB, b.y + ny - uy * slantB],
    [b.x - nx, b.y - ny],
    [a.x - nx, a.y - ny],
  ];
  return pts.map(([x, y]) => `${f1(x)},${f1(y)}`).join(" ");
}

const lerp = (s: Seg, t: number): Pt => ({ x: s.a.x + (s.b.x - s.a.x) * t, y: s.a.y + (s.b.y - s.a.y) * t });

function hash(s: string) {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619);
  return h >>> 0;
}

const STATUS_WORD: Record<SystemMapStatus, string> = {
  ok: "NOMINAL",
  warn: "DEGRADED",
  fail: "FAILED",
  offline: "OFFLINE",
  idle: "STANDBY",
};
const VERDICT_JP: Record<SystemMapVerdict, string> = { approve: "可決", reject: "否決", pending: "審議" };
const VERDICT_EN: Record<SystemMapVerdict, string> = { approve: "APPROVE", reject: "REJECT", pending: "PENDING" };

const nameOf = (n: SystemMapNode) => (n.code ? `${n.label}·${n.code}` : n.label);
const fit = (s: string, width: number, fs: number, k = 0.5) => {
  const max = Math.max(3, Math.floor(width / (fs * k)));
  return s.length > max ? `${s.slice(0, max - 1)}…` : s;
};

/* ---- clock ---------------------------------------------------------------- */
/** one step of the show's stepped motion, ms */
export const SYSTEM_MAP_STEP_MS = 70;
const PACKET_STEPS = 9;
const FLICKER_STEPS = 6;

const REDUCE_QUERY = "(prefers-reduced-motion: reduce)";
function subscribeReduce(cb: () => void) {
  const mq = window.matchMedia(REDUCE_QUERY);
  mq.addEventListener("change", cb);
  return () => mq.removeEventListener("change", cb);
}
/** true on the server and under prefers-reduced-motion: then nothing moves */
function useReducedMotion() {
  return useSyncExternalStore(
    subscribeReduce,
    () => window.matchMedia(REDUCE_QUERY).matches,
    () => true,
  );
}

/** quantised performance.now() / SYSTEM_MAP_STEP_MS while running and visible, else frozen */
function useSteppedClock(run: boolean, target: RefObject<Element | null>) {
  const [clock, setClock] = useState(0);
  useEffect(() => {
    if (!run) return;
    const el = target.current;
    if (!el) return;
    let raf = 0;
    let onScreen = false;
    let last = -1;
    const tick = () => {
      raf = 0;
      const step = Math.floor(performance.now() / SYSTEM_MAP_STEP_MS);
      if (step !== last) {
        last = step;
        setClock(step);
      }
      schedule();
    };
    const schedule = () => {
      if (!raf && onScreen && document.visibilityState === "visible") raf = requestAnimationFrame(tick);
    };
    const stop = () => {
      if (raf) cancelAnimationFrame(raf);
      raf = 0;
    };
    const io = new IntersectionObserver((entries) => {
      onScreen = entries.some((e) => e.isIntersecting);
      if (onScreen) schedule();
      else stop();
    });
    io.observe(el);
    const onVis = () => (document.visibilityState === "visible" ? schedule() : stop());
    document.addEventListener("visibilitychange", onVis);
    return () => {
      stop();
      io.disconnect();
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [run, target]);
  return clock;
}

/* ---- component ------------------------------------------------------------ */
export function EvaSystemMap({
  nodes,
  links = [],
  groups,
  center,
  plate,
  layout = "auto",
  selected,
  defaultSelected = null,
  onSelect,
  compact = false,
  animate = true,
  minScale = 0.62,
  className,
  style,
  "aria-label": ariaLabel,
}: EvaSystemMapProps) {
  const kind = resolveLayout({ nodes, center, layout });
  const L = useMemo(() => {
    const data = { nodes, links, groups, center, layout };
    return kind === "triad" ? layoutTriad(data, compact) : layoutClusters(data, compact, kind);
  }, [nodes, links, groups, center, layout, kind, compact]);

  const [internalSel, setInternalSel] = useState<string | null>(defaultSelected);
  const sel = selected !== undefined ? selected : internalSel;
  const choose = (n: SystemMapNode) => {
    const next = sel === n.id ? null : n.id;
    playSfx("click");
    if (selected === undefined) setInternalSel(next);
    onSelect?.(next ? n : null);
  };
  const onKey = (e: ReactKeyboardEvent, n: SystemMapNode) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      choose(n);
    }
  };

  const wrapRef = useRef<HTMLDivElement>(null);
  const reduced = useReducedMotion();
  const live = animate && !reduced;
  const clock = useSteppedClock(live, wrapRef);

  // status changes flicker between the old and the new fill for a few steps
  const statusKey = nodes.map((n) => `${n.id}:${n.status ?? "ok"}`).join("|");
  const [prevKey, setPrevKey] = useState(statusKey);
  const [prevStatus, setPrevStatus] = useState<Record<string, SystemMapStatus>>(() =>
    Object.fromEntries(nodes.map((n) => [n.id, n.status ?? "ok"])),
  );
  const [flicker, setFlicker] = useState<Record<string, { from: SystemMapStatus; at: number }>>({});
  if (prevKey !== statusKey) {
    const next: Record<string, SystemMapStatus> = {};
    const fl = { ...flicker };
    for (const n of nodes) {
      const s = n.status ?? "ok";
      next[n.id] = s;
      const was = prevStatus[n.id];
      if (was && was !== s) fl[n.id] = { from: was, at: clock };
    }
    setPrevKey(statusKey);
    setPrevStatus(next);
    setFlicker(fl);
  }

  const byId = useMemo(() => new Map(L.placed.map((p) => [p.node.id, p])), [L]);

  type Bar = {
    key: string;
    link: SystemMapLink;
    state: "ok" | "warn" | "severed" | "offline";
    hw: number;
    full: Seg;
    vis: Seg;
    phase: number;
  };
  const bars = useMemo<Bar[]>(() => {
    const out: Bar[] = [];
    links.forEach((link, i) => {
      const A = byId.get(link.from);
      const B = byId.get(link.to);
      if (!A || !B) return;
      const ends = [A.status, B.status];
      const state: Bar["state"] =
        link.status === "fail" || ends.includes("fail")
          ? "severed"
          : link.status === "offline" || ends.includes("offline")
            ? "offline"
            : link.status === "warn"
              ? "warn"
              : "ok";
      const hw = L.bar * (link.weight ?? (A.core || B.core ? 3 : 2));
      out.push({
        key: `${link.from}>${link.to}#${i}`,
        link,
        state,
        hw,
        full: { a: { x: A.x, y: A.y }, b: { x: B.x, y: B.y } },
        vis: { a: exitPoint(A, B), b: exitPoint(B, A) },
        phase: hash(`${link.from}>${link.to}`) % (PACKET_STEPS + 4),
      });
    });
    return out;
  }, [links, byId, L.bar]);

  const selNode = sel ? nodes.find((n) => n.id === sel) : undefined;
  const fileLines: { k: string; text: string; strong?: boolean }[] = [];
  if (selNode) {
    fileLines.push({ k: "n", text: `NODE : ${nameOf(selNode)}`, strong: true });
    if (selNode.kind) fileLines.push({ k: "k", text: `KIND : ${selNode.kind.toUpperCase()}` });
    fileLines.push({ k: "s", text: `STATUS : ${STATUS_WORD[selNode.status ?? "ok"]}` });
    if (selNode.verdict) fileLines.push({ k: "v", text: `VERDICT : ${VERDICT_EN[selNode.verdict]}` });
    if (selNode.value) fileLines.push({ k: "val", text: `VALUE : ${selNode.value}` });
    (selNode.meta ?? []).forEach((m, i) => fileLines.push({ k: `m${i}`, text: m }));
  } else {
    if (plate?.code) fileLines.push({ k: "c", text: `CODE : ${plate.code}`, strong: true });
    (plate?.lines ?? []).forEach((m, i) => fileLines.push({ k: `l${i}`, text: m }));
  }
  const shownLines = fileLines.slice(0, L.file.max + 1);

  const vb = L.vb;
  const label =
    ariaLabel ?? (plate?.title ? `System map ${plate.title}` : `System map, ${nodes.length} nodes`);

  return (
    <div
      ref={wrapRef}
      className={["eu-sysmap", className].filter(Boolean).join(" ")}
      data-layout={L.kind}
      data-compact={compact ? "" : undefined}
      style={style}
    >
      <svg
        className="eu-sysmap-svg"
        viewBox={`${f1(vb.x)} ${f1(vb.y)} ${f1(vb.w)} ${f1(vb.h)}`}
        role="group"
        aria-label={label}
        style={{ minWidth: `${Math.round(vb.w * minScale)}px` }}
      >
        {/* group frames */}
        {L.frames.map((f) => {
          const c = 10;
          const pts = [
            [f.x, f.y],
            [f.x + f.w - c, f.y],
            [f.x + f.w, f.y + c],
            [f.x + f.w, f.y + f.h],
            [f.x + c, f.y + f.h],
            [f.x, f.y + f.h - c],
          ]
            .map(([x, y]) => `${f1(x)},${f1(y)}`)
            .join(" ");
          return (
            <g key={f.id} className="eu-sm-group">
              <polygon className="eu-sm-group-frame" points={pts} />
              <text
                className="eu-sm-group-label"
                x={f1(f.right ? f.x + f.w - 2 : f.x + 2)}
                y={f1(f.y - 5)}
                textAnchor={f.right ? "end" : "start"}
              >
                {f.label}
              </text>
            </g>
          );
        })}

        {/* bars */}
        {bars.map((bar) => {
          if (bar.state === "offline")
            return (
              <line
                key={bar.key}
                className="eu-sm-trace"
                x1={f1(bar.vis.a.x)}
                y1={f1(bar.vis.a.y)}
                x2={f1(bar.vis.b.x)}
                y2={f1(bar.vis.b.y)}
              />
            );
          if (bar.state === "severed") {
            const len = Math.hypot(bar.vis.b.x - bar.vis.a.x, bar.vis.b.y - bar.vis.a.y);
            const gap = Math.min(Math.max(18, len * (L.kind === "triad" ? 0.46 : 0.3)), Math.max(6, len - 10)) / Math.max(len, 1);
            const g0 = lerp(bar.vis, 0.5 - gap / 2);
            const g1 = lerp(bar.vis, 0.5 + gap / 2);
            // the far stub drops off its line a little: snapped, not just recoloured
            const dx = bar.vis.b.x - bar.vis.a.x;
            const dy = bar.vis.b.y - bar.vis.a.y;
            const off = Math.min(3, bar.hw * 0.5) / Math.max(len, 1);
            const shift = { x: -dy * off, y: dx * off };
            const s = bar.hw * 1.4;
            return (
              <g key={bar.key} className="eu-sm-bar" data-state="severed">
                <polygon points={barPoints(bar.full.a, g0, bar.hw, 0, s)} />
                <polygon
                  points={barPoints(
                    { x: g1.x + shift.x, y: g1.y + shift.y },
                    { x: bar.full.b.x + shift.x, y: bar.full.b.y + shift.y },
                    bar.hw,
                    s,
                    0,
                  )}
                />
              </g>
            );
          }
          return (
            <polygon
              key={bar.key}
              className="eu-sm-bar"
              data-state={bar.state}
              points={barPoints(bar.full.a, bar.full.b, bar.hw)}
            />
          );
        })}

        {/* packets: a stepped scan along each live bar, from → to */}
        {live &&
          bars.map((bar) => {
            if (bar.state !== "ok" && bar.state !== "warn") return null;
            const cycle = PACKET_STEPS + 4;
            const step = Math.floor(clock / 2) + bar.phase;
            const pos = step % cycle;
            if (pos >= PACKET_STEPS) return null;
            if (bar.state === "warn" && Math.floor(step / cycle) % 2 === 1) return null;
            const p = lerp(bar.vis, (pos + 1) / (PACKET_STEPS + 1));
            const s = bar.hw * 1.1;
            return (
              <rect
                key={`p-${bar.key}`}
                className="eu-sm-packet"
                data-state={bar.state}
                x={f1(p.x - s / 2)}
                y={f1(p.y - s / 2)}
                width={f1(s)}
                height={f1(s)}
              />
            );
          })}

        {/* link labels */}
        {bars.map((bar) => {
          if (!bar.link.label) return null;
          const m = lerp(bar.vis, 0.5);
          const fs = 9;
          const w = bar.link.label.length * fs * 0.62 + 8;
          return (
            <g key={`l-${bar.key}`} className="eu-sm-link-label" data-state={bar.state}>
              <rect x={f1(m.x - w / 2)} y={f1(m.y - 7)} width={f1(w)} height={14} />
              <text x={f1(m.x)} y={f1(m.y + 3.2)} textAnchor="middle" style={{ "--fs": fs } as CSSProperties}>
                {bar.link.label}
              </text>
            </g>
          );
        })}

        {/* slabs */}
        {L.placed.map((p) => {
          const n = p.node;
          const isSel = sel === n.id;
          const fl = flicker[n.id];
          const age = fl ? clock - fl.at : Infinity;
          const flickering = live && fl && age >= 0 && age < FLICKER_STEPS && age % 2 === 0;
          const shown: SystemMapStatus = flickering ? fl.from : p.status;
          const name = nameOf(n);
          const aria = `${name}, ${STATUS_WORD[p.status].toLowerCase()}${n.verdict ? `, ${VERDICT_EN[n.verdict].toLowerCase()}` : ""}${n.value ? `, ${n.value}` : ""}`;
          if (p.core) {
            return (
              <g
                key={n.id}
                className="eu-sm-core"
                data-status={shown}
                data-selected={isSel ? "" : undefined}
                role="button"
                tabIndex={0}
                aria-pressed={isSel}
                aria-label={aria}
                onClick={() => choose(n)}
                onKeyDown={(e) => onKey(e, n)}
              >
                <rect
                  className="eu-sm-core-shape"
                  x={f1(p.x - p.w / 2)}
                  y={f1(p.y - p.h / 2)}
                  width={f1(p.w)}
                  height={f1(p.h)}
                />
                <text
                  className="eu-sm-core-label"
                  x={f1(p.x)}
                  y={f1(p.y + p.fs * 0.36)}
                  textAnchor="middle"
                  style={{ "--fs": p.fs } as CSSProperties}
                >
                  {fit(name, p.w - 14, p.fs, 0.56)}
                </text>
              </g>
            );
          }
          const big = L.kind === "triad";
          const hasValue = !!n.value && p.h >= p.fs * 2.3;
          const ly = hasValue ? p.y - p.fs * 0.12 : p.y + p.fs * 0.36;
          const vfs = big ? 12 : Math.max(8.5, p.fs * 0.74);
          // the label sits off any cut corner so it reads centred in the solid part
          const lift = big && p.cuts.length === 1 ? (p.cuts[0].startsWith("t") ? p.h * 0.1 : -p.h * 0.1) : 0;
          const blocks =
            p.status === "fail" && big
              ? Array.from({ length: 9 }, (_, i) => {
                  const h = hash(`${n.id}/${i}`);
                  const bw = 9 + (h % 4) * 6;
                  const bh = 7;
                  return {
                    x: p.x - p.w / 2 + ((h >>> 3) % 1000) / 1000 * (p.w - bw),
                    // in the bands above and below the label, never across it
                    y:
                      i % 2 === 0
                        ? p.y - p.h / 2 + 6 + ((h >>> 13) % 1000) / 1000 * (p.h * 0.22)
                        : p.y + p.h * 0.24 + ((h >>> 13) % 1000) / 1000 * (p.h * 0.2),
                    w: bw,
                    h: bh,
                  };
                })
              : [];
          return (
            <g
              key={n.id}
              className="eu-sm-slab"
              data-status={shown}
              data-kind={n.kind}
              data-selected={isSel ? "" : undefined}
              role="button"
              tabIndex={0}
              aria-pressed={isSel}
              aria-label={aria}
              onClick={() => choose(n)}
              onKeyDown={(e) => onKey(e, n)}
            >
              <polygon className="eu-sm-slab-shape" points={slabPoints(p)} />
              {blocks.length > 0 && (
                <g className="eu-sm-breach" aria-hidden>
                  {blocks.map((b, i) => (
                    <rect key={i} x={f1(b.x)} y={f1(b.y)} width={f1(b.w)} height={f1(b.h)} />
                  ))}
                </g>
              )}
              <text
                className="eu-sm-slab-label"
                x={f1(p.x)}
                y={f1(ly + lift)}
                textAnchor="middle"
                style={{ "--fs": p.fs } as CSSProperties}
              >
                {fit(name, p.w - 12, p.fs)}
              </text>
              {hasValue && (
                <text
                  className="eu-sm-slab-value"
                  x={f1(p.x)}
                  y={f1(ly + lift + vfs * 1.35)}
                  textAnchor="middle"
                  style={{ "--fs": vfs } as CSSProperties}
                >
                  {fit(n.value ?? "", p.w - 12, vfs, 0.55)}
                </text>
              )}
              {n.verdict && big && p.verdictSide && (
                <VerdictPlate p={p} verdict={n.verdict} compact={compact} />
              )}
              {n.verdict && !big && (
                <text
                  className="eu-sm-verdict-mark"
                  data-verdict={n.verdict}
                  x={f1(p.x + p.w / 2 - 3)}
                  y={f1(p.y - p.h / 2 - 3)}
                  textAnchor="end"
                  style={{ "--fs": 10 } as CSSProperties}
                >
                  {VERDICT_JP[n.verdict]}
                </text>
              )}
            </g>
          );
        })}

        {/* file block */}
        <g className="eu-sm-file" data-selected={selNode ? "" : undefined}>
          {shownLines.map((l, i) => (
            <text
              key={l.k}
              x={f1(L.file.x)}
              y={f1(L.file.y + (i === 0 ? 0 : L.file.fs * 0.5 + i * L.file.fs * 1.22))}
              data-strong={l.strong ? "" : undefined}
              style={{ "--fs": i === 0 ? L.file.fs * 1.45 : L.file.fs } as CSSProperties}
            >
              {fit(l.text, L.file.width, i === 0 ? L.file.fs * 1.45 : L.file.fs, 0.55)}
            </text>
          ))}
        </g>

        {/* title and result */}
        {plate?.title && L.title && (
          <g className="eu-sm-title">
            <text
              className="eu-sm-title-jp"
              x={f1(L.title.x)}
              y={f1(L.title.y)}
              textAnchor="end"
              style={{ "--fs": L.title.fs } as CSSProperties}
            >
              {plate.title}
            </text>
            {plate.result && (
              <ResultChip
                x={L.title.x}
                y={L.title.y + (compact ? 12 : 16)}
                label={plate.result.label}
                tone={plate.result.tone ?? "ok"}
                fs={compact ? 12 : 13}
              />
            )}
          </g>
        )}
      </svg>
    </div>
  );
}

function VerdictPlate({ p, verdict, compact }: { p: Placed; verdict: SystemMapVerdict; compact: boolean }) {
  const w = compact ? 26 : 30;
  const h = compact ? 50 : 66;
  const gap = 8;
  const x = p.verdictSide === "right" ? p.x + p.w / 2 + gap : p.x - p.w / 2 - gap - w;
  const y = p.y - p.h / 2;
  const fs = compact ? 16 : 20;
  const [a, b] = Array.from(VERDICT_JP[verdict]);
  return (
    <g className="eu-sm-verdict" data-verdict={verdict} aria-hidden>
      <rect x={f1(x)} y={f1(y)} width={w} height={h} />
      <text x={f1(x + w / 2)} y={f1(y + h * 0.42)} textAnchor="middle" style={{ "--fs": fs } as CSSProperties}>
        {a}
      </text>
      <text x={f1(x + w / 2)} y={f1(y + h * 0.42 + fs * 1.08)} textAnchor="middle" style={{ "--fs": fs } as CSSProperties}>
        {b}
      </text>
    </g>
  );
}

function ResultChip({ x, y, label, tone, fs }: { x: number; y: number; label: string; tone: SystemMapStatus; fs: number }) {
  const w = Math.max(56, label.length * fs * 0.78 + 16);
  const h = fs * 1.9;
  return (
    <g className="eu-sm-result" data-tone={tone}>
      <rect x={f1(x - w)} y={f1(y)} width={f1(w)} height={f1(h)} />
      <text x={f1(x - w / 2)} y={f1(y + h * 0.68)} textAnchor="middle" style={{ "--fs": fs } as CSSProperties}>
        {label}
      </text>
    </g>
  );
}

/* ---- helpers -------------------------------------------------------------- */
/**
 * Fail nodes: each turns "fail" (a verdict turns "reject"), and when it is a
 * group's hub the rest of that group goes "offline". Links that touch a
 * failed node sever on their own.
 */
export function systemMapFail(data: EvaSystemMapData, ids: readonly string[]): EvaSystemMapData {
  if (!ids.length) return data;
  const failed = new Set(ids);
  const hubOf = new Map<string, string>();
  for (const n of data.nodes) {
    if (!n.group) continue;
    const members = data.nodes.filter((m) => m.group === n.group);
    const hub = members.find((m) => m.hub) ?? members[0];
    hubOf.set(n.id, hub.id);
  }
  const darkGroups = new Set(
    data.nodes.filter((n) => failed.has(n.id) && n.group && hubOf.get(n.id) === n.id).map((n) => n.group),
  );
  return {
    ...data,
    nodes: data.nodes.map((n) => {
      if (failed.has(n.id))
        return { ...n, status: "fail" as const, verdict: n.verdict ? ("reject" as const) : undefined };
      if (n.group && darkGroups.has(n.group)) return { ...n, status: "offline" as const };
      return n;
    }),
  };
}

const TRIAD_LOAD: Record<SystemMapAlert, [number, number, number]> = {
  standby: [22, 18, 26],
  contact: [48, 41, 57],
  critical: [71, 88, 79],
  berserk: [94, 97, 0],
};

/**
 * The three-chamber decision screen for an alert level. Berserk: the third
 * chamber fails and rejects. `failed` fails more chambers by id
 * ("thalamus", "cortex", "medulla"); the result plate counts the votes.
 */
export function systemMapTriad(
  alert: SystemMapAlert = "standby",
  failed: readonly string[] = [],
): EvaSystemMapData {
  const load = TRIAD_LOAD[alert];
  const rejectThird = alert === "berserk";
  const base: SystemMapNode[] = [
    {
      id: "thalamus",
      label: "THALAMUS",
      code: "1",
      kind: "chamber",
      status: "ok",
      verdict: "approve",
      value: `LOAD ${load[0]}%`,
      meta: ["ROLE : SENSORY RELAY", "CYCLE : 4.1 MS"],
    },
    {
      id: "cortex",
      label: "CORTEX",
      code: "2",
      kind: "chamber",
      status: alert === "critical" ? "warn" : "ok",
      verdict: "approve",
      value: `LOAD ${load[1]}%`,
      meta: ["ROLE : REASONING", "CYCLE : 3.8 MS"],
    },
    {
      id: "medulla",
      label: "MEDULLA",
      code: "3",
      kind: "chamber",
      status: rejectThird ? "fail" : "ok",
      verdict: rejectThird ? "reject" : "approve",
      value: rejectThird ? "NO CARRIER" : `LOAD ${load[2]}%`,
      meta: ["ROLE : AUTONOMIC", "CYCLE : 4.4 MS"],
    },
  ];
  const chambers = systemMapFail({ nodes: base }, failed).nodes.map((c) =>
    failed.includes(c.id) ? { ...c, value: "NO CARRIER" } : c,
  );
  const approvals = chambers.filter((c) => c.verdict === "approve").length;
  return {
    layout: "triad",
    center: "triad",
    nodes: [
      ...chambers,
      { id: "triad", label: "TRIAD", kind: "core", meta: ["ARBITER : 2 OF 3", "UNIT : KESTREL-04"] },
    ],
    links: chambers.map((c) => ({ from: c.id, to: "triad", weight: 3 as const })),
    plate: {
      code: "204",
      lines: ["FILE : TRIAD_SYS", "EXTENSION : 4004", `EX_MODE : ${alert === "berserk" ? "ON" : "OFF"}`, "PRIORITY : AAA"],
      title: "決議",
      result:
        approvals === 3
          ? { label: "可決 3/3", tone: "ok" }
          : { label: `否決 ${3 - approvals}/3`, tone: "fail" },
    },
  };
}

/**
 * A Kubernetes cluster: the control plane in the centre, four worker nodes as
 * the group hubs, their pods round them. `failed` defaults to one worker
 * down: its bars sever and its pods go offline.
 */
export function systemMapKubernetes(failed: readonly string[] = ["node-c"]): EvaSystemMapData {
  const pods: Record<string, [string, string, SystemMapStatus?, string?][]> = {
    "node-a": [
      ["api", "7F9C", "ok", "CPU 41%"],
      ["api", "2B1D", "ok", "CPU 38%"],
      ["web", "C4E0", "ok", "CPU 12%"],
      ["auth", "91AA", "ok", "CPU 9%"],
      ["dns", "0D3E", "ok", "CPU 3%"],
    ],
    "node-b": [
      ["api", "5E72", "ok", "CPU 44%"],
      ["worker", "A13F", "warn", "RESTART 6"],
      ["worker", "D920", "ok", "CPU 61%"],
      ["queue", "88B1", "ok", "LAG 40MS"],
    ],
    "node-c": [
      ["pg", "0", "ok", "PRIMARY"],
      ["cache", "4C2A", "ok", "HIT 97%"],
      ["web", "1F7B", "ok", "CPU 15%"],
      ["ingest", "E05C", "ok", "120/S"],
    ],
    "node-d": [
      ["pg", "1", "ok", "REPLICA"],
      ["cache", "B7D3", "ok", "HIT 95%"],
      ["metrics", "3A90", "ok", "CPU 22%"],
      ["batch", "6612", "idle", "PENDING"],
    ],
  };
  const workers = Object.keys(pods);
  const nodes: SystemMapNode[] = [
    {
      id: "cp",
      label: "CONTROL PLANE",
      kind: "control-plane",
      meta: ["API : 1.31", "ETCD : 3 MEMBERS", "REGION : K4-WEST"],
    },
  ];
  const links: SystemMapLink[] = [];
  workers.forEach((w, wi) => {
    nodes.push({
      id: w,
      label: w.toUpperCase(),
      kind: "node",
      group: w,
      hub: true,
      value: `${pods[w].length} PODS`,
      meta: [`ZONE : K4-${String.fromCharCode(97 + wi).toUpperCase()}`, "KUBELET : 1.31", "CPU : 8 CORES"],
    });
    links.push({ from: "cp", to: w, weight: 3 });
    pods[w].forEach(([app, code, status, value]) => {
      const id = `${w}/${app}-${code}`;
      nodes.push({
        id,
        label: app.toUpperCase(),
        code,
        kind: "pod",
        group: w,
        status: status ?? "ok",
        value,
        meta: [`NAMESPACE : ${app === "dns" ? "KUBE-SYSTEM" : "PROD"}`, `NODE : ${w.toUpperCase()}`],
      });
      links.push({ from: w, to: id, weight: 1 });
    });
  });
  links.push({ from: "node-c/pg-0", to: "node-d/pg-1", weight: 1, label: "REPL" });
  return systemMapFail(
    {
      layout: "clusters",
      center: "cp",
      nodes,
      links,
      groups: workers.map((w, i) => ({ id: w, label: w.toUpperCase(), code: `ZONE ${String.fromCharCode(65 + i)}` })),
      plate: {
        code: "K8S-31",
        lines: ["CLUSTER : KESTREL-PROD", "NODES : 4 · PODS : 17", "SCHED : SPREAD"],
        title: "系統図",
      },
    },
    failed,
  );
}

/**
 * A vehicle fleet: a ground hub in the centre, one relay per region, vehicles
 * round their relay. Connectivity reads from the links: degraded links are
 * amber, lost ones drop to a dashed trace. `failed` defaults to none.
 */
export function systemMapFleet(failed: readonly string[] = [], size?: { regions?: number; units?: number }): EvaSystemMapData {
  const regions: [string, string, [string, SystemMapStatus, string, SystemMapStatus?][]][] = size
    ? fleetRegions(size.regions ?? 6, size.units ?? 40)
    : [
    ["north", "NORTH", [
      ["K4-11", "ok", "92 KM/H"],
      ["K4-12", "ok", "88 KM/H"],
      ["K4-13", "warn", "LOW FUEL"],
      ["K4-14", "ok", "PARKED"],
      ["K4-15", "ok", "64 KM/H", "warn"],
    ]],
    ["east", "EAST", [
      ["K4-21", "ok", "71 KM/H"],
      ["K4-22", "ok", "PARKED"],
      ["K4-23", "offline", "NO SIGNAL", "offline"],
      ["K4-24", "ok", "58 KM/H"],
      ["K4-25", "ok", "80 KM/H"],
      ["K4-26", "ok", "44 KM/H"],
    ]],
    ["south", "SOUTH", [
      ["K4-31", "ok", "77 KM/H"],
      ["K4-32", "ok", "93 KM/H"],
      ["K4-33", "ok", "PARKED"],
      ["K4-34", "idle", "DOCKED"],
    ]],
    ["west", "WEST", [
      ["K4-41", "ok", "66 KM/H"],
      ["K4-42", "ok", "70 KM/H", "warn"],
      ["K4-43", "ok", "52 KM/H"],
      ["K4-44", "ok", "PARKED"],
      ["K4-45", "ok", "81 KM/H"],
    ]],
  ];
  const nodes: SystemMapNode[] = [
    { id: "hub", label: "GROUND HUB", kind: "hub", meta: ["SITE : K4 DEPOT", "UPLINK : 2 × 10 GBIT"] },
  ];
  const links: SystemMapLink[] = [];
  regions.forEach(([rid, name, vehicles], ri) => {
    const relay = `relay-${rid}`;
    nodes.push({
      id: relay,
      label: `RELAY ${name.slice(0, 1)}`,
      code: String(ri + 1),
      kind: "relay",
      group: rid,
      hub: true,
      value: `${vehicles.length} UNITS`,
      meta: [`REGION : ${name}`, "BACKHAUL : FIBRE"],
    });
    links.push({ from: "hub", to: relay, weight: 3, label: ri === 1 ? "38 MS" : undefined });
    vehicles.forEach(([vid, status, value, link]) => {
      nodes.push({
        id: vid,
        label: vid,
        kind: "vehicle",
        group: rid,
        status,
        value,
        meta: [`REGION : ${name}`, `LINK : ${link === "warn" ? "DEGRADED" : link === "offline" ? "LOST" : "LTE"}`],
      });
      links.push({ from: relay, to: vid, weight: 1, status: link });
    });
  });
  return systemMapFail(
    {
      layout: "clusters",
      center: "hub",
      nodes,
      links,
      groups: regions.map(([rid, name], i) => ({ id: rid, label: name, code: `R${i + 1}` })),
      plate: {
        code: `FLT-${nodes.length - 1 - regions.length}`,
        lines: [
          "FLEET : KESTREL GROUND",
          `UNITS : ${nodes.length - 1 - regions.length} · RELAYS : ${regions.length}`,
          "POLL : 1 S",
        ],
        title: "通信網",
      },
    },
    failed,
  );
}

const FLEET_REGIONS = ["NORTH", "EAST", "SOUTH", "WEST", "HARBOR", "RIDGE", "MESA", "TUNDRA"];
const FLEET_VALUES = ["92 KM/H", "88 KM/H", "PARKED", "71 KM/H", "64 KM/H", "58 KM/H", "80 KM/H", "44 KM/H", "77 KM/H"];

/** a generated fleet: `regions` relays (2 to 8) sharing `units` vehicles, all healthy */
function fleetRegions(regions: number, units: number): [string, string, [string, SystemMapStatus, string][]][] {
  const n = Math.max(2, Math.min(FLEET_REGIONS.length, Math.round(regions)));
  const total = Math.max(n, Math.round(units));
  return FLEET_REGIONS.slice(0, n).map((name, ri) => {
    const count = Math.floor(total / n) + (ri < total % n ? 1 : 0);
    return [
      name.toLowerCase(),
      name,
      Array.from({ length: count }, (_, j) => [
        `K4-${ri + 1}${String(j + 1).padStart(2, "0")}`,
        "ok" as const,
        FLEET_VALUES[(ri * 5 + j * 3) % FLEET_VALUES.length],
      ]),
    ];
  });
}

/* ---- cascade -------------------------------------------------------------- */
export interface SystemMapCascadeOptions {
  /** the node it starts at (default: the first node with kind "relay", else the first node) */
  origin?: string;
  /** ms from start until the last node is red (default 2500) */
  duration?: number;
  /** ms each node spends amber before it goes red (default 300) */
  stage?: number;
}

/**
 * A failure that spreads link by link from one node until the whole map is
 * down: each node goes amber as the wave reaches it, then red `stage` ms
 * later, and every link to a red node severs. Members of a cluster fall one
 * after another round their hub. Returns the map to draw plus start/reset;
 * reduced motion jumps to the end. Pass the result's `data` to EvaSystemMap.
 */
export function useSystemMapCascade(data: EvaSystemMapData, opts: SystemMapCascadeOptions = {}) {
  const { duration = 2500, stage = 300 } = opts;
  const origin = opts.origin ?? (data.nodes.find((n) => n.kind === "relay") ?? data.nodes[0])?.id;

  // when the wave reaches each node: hops are weighted (a backbone hop is
  // slower than a hop out to a vehicle) and siblings are staggered, then the
  // whole schedule is scaled to finish on time
  const arrive = useMemo(() => {
    const nbr = new Map<string, { to: string; w: number }[]>();
    const add = (a: string, b: string, w: number) => nbr.set(a, [...(nbr.get(a) ?? []), { to: b, w }]);
    (data.links ?? []).forEach((l) => {
      const w = (l.weight ?? 2) >= 3 ? 3 : 1;
      add(l.from, l.to, w);
      add(l.to, l.from, w);
    });
    const at = new Map<string, number>();
    if (!origin) return at;
    at.set(origin, 0);
    const queue = [origin];
    while (queue.length) {
      queue.sort((a, b) => at.get(a)! - at.get(b)!);
      const id = queue.shift()!;
      const t = at.get(id)!;
      (nbr.get(id) ?? []).forEach((e, j) => {
        const next = t + (e.w === 3 ? 4 : 1.2) + j * 0.55;
        if (next < (at.get(e.to) ?? Infinity)) {
          at.set(e.to, next);
          queue.push(e.to);
        }
      });
    }
    const last = Math.max(1, ...at.values());
    const k = Math.max(0, duration - stage) / last;
    return new Map([...at].map(([id, t]) => [id, t * k]));
  }, [data.links, origin, duration, stage]);

  const [elapsed, setElapsed] = useState<number | null>(null);
  const [run, setRun] = useState(0);
  useEffect(() => {
    if (!run) return;
    const t0 = performance.now();
    let raf = 0;
    const tick = () => {
      // stepped, like the rest of the map
      const e = Math.floor((performance.now() - t0) / SYSTEM_MAP_STEP_MS) * SYSTEM_MAP_STEP_MS;
      setElapsed(Math.min(duration, e));
      if (e < duration) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [run, duration]);

  const start = useCallback(() => {
    if (window.matchMedia(REDUCE_QUERY).matches) {
      setRun(0);
      setElapsed(duration);
      return;
    }
    setElapsed(0);
    setRun((r) => r + 1);
  }, [duration]);
  const reset = useCallback(() => {
    setRun(0);
    setElapsed(null);
  }, []);
  const running = run > 0 && elapsed !== null && elapsed < duration;

  const out = useMemo<EvaSystemMapData>(() => {
    if (elapsed === null) return data;
    return {
      ...data,
      nodes: data.nodes.map((n) => {
        const a = arrive.get(n.id);
        if (a === undefined || elapsed < a) return n;
        if (elapsed < a + stage) return { ...n, status: "warn" as const };
        return { ...n, status: "fail" as const, verdict: n.verdict ? ("reject" as const) : undefined };
      }),
    };
  }, [data, arrive, elapsed, stage]);

  return { data: out, start, reset, running, done: elapsed !== null && elapsed >= duration };
}
