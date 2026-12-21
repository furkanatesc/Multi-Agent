"use client";

import { useEffect, useId, useMemo, useRef, useState } from "react";
import { clamp, pickSource, signed, type SyncSourceProps, type SyncState, usePartModel } from "./model";

/**
 * EvaOffsetStrips: offset history.
 *
 * One strip per channel: its offset over the last seconds against the limit
 * band (in-band ink and out-of-band ink are split by clip paths), the current
 * value, and a stepped tag that turns to the out label when the channel
 * passes the limit. Draws from a shared model or runs its own.
 */

/* geometry, viewBox units; same 1000-wide scale as the plot and scope in the block */
const STRIP0 = 24;
const ROW = 46;
const SH = 36;
const WIDE = { W: 1000, LABEL_W: 98, VAL_W: 76, TAG_W: 174, TAG_GAP: 14 };
/** under this rendered width the 1000-unit drawing would shrink its type below
 * 7 px, so the strips are laid out again at one unit per pixel instead */
const COMPACT_BELOW = 560;
const SHORT_TAG: Record<SyncState, string> = { lock: "LOCK", drift: "DRIFT", out: "OUT" };

export type OffsetStripTags = Partial<Record<SyncState, { label: string; jp?: string }>>;

const DEFAULT_TAGS: Record<SyncState, { label: string; jp?: string }> = {
  lock: { label: "LOCK", jp: "同期" },
  drift: { label: "DRIFT", jp: "偏差" },
  out: { label: "OUT OF PHASE", jp: "位相逸脱" },
};

export interface EvaOffsetStripsProps extends SyncSourceProps {
  /** caption at the top left; null or "" hides it */
  caption?: string | null;
  captionJp?: string | null;
  /** text at the top right of the strips; defaults to "±{range}° · LAST {history} s"; null hides it */
  unit?: string | null;
  /** channel labels at the left of each strip */
  showLabels?: boolean;
  /** the current value at the right of each strip */
  showValues?: boolean;
  /** the stepped state tag at the far right */
  showTags?: boolean;
  /** the seconds axis under the last strip */
  showTimeAxis?: boolean;
  /** tag wording per state */
  tags?: OffsetStripTags;
  ariaLabel?: string;
  className?: string;
}

export function EvaOffsetStrips(props: EvaOffsetStripsProps) {
  const { model: given, channels, options, rest } = pickSource(props);
  const {
    caption = "OFFSET HISTORY",
    captionJp = "位相偏差履歴",
    unit,
    showLabels = true,
    showValues = true,
    showTags = true,
    showTimeAxis = true,
    tags,
    ariaLabel,
    className,
  } = rest;
  const model = usePartModel(given, channels, options);
  const { subscribe, observe, channels: ch, range, threshold, history, reading } = model;
  const uid = useId().replace(/:/g, "");
  const ref = useRef<SVGSVGElement | null>(null);

  // phones: measure the drawing and, when narrow, lay it out 1:1 in pixels
  // with shorter tags, so the labels stay at their real type size
  const [boxW, setBoxW] = useState<number | null>(null);
  useEffect(() => {
    const svg = ref.current;
    if (!svg) return;
    const ro = new ResizeObserver(([e]) => setBoxW(Math.round(e.contentRect.width)));
    ro.observe(svg);
    return () => ro.disconnect();
  }, []);
  // a hidden or unlaid-out box measures 0: keep the wide layout then
  const compact = boxW !== null && boxW > 0 && boxW < COMPACT_BELOW;
  const { W, LABEL_W, VAL_W, TAG_W, TAG_GAP } = compact
    ? { W: Math.max(boxW, 300), LABEL_W: 58, VAL_W: 58, TAG_W: 58, TAG_GAP: 8 }
    : WIDE;

  const n = ch.length;
  const tagX = showTags ? W - TAG_W : W;
  const valX = showTags ? tagX - TAG_GAP : W;
  const TX0 = showLabels ? LABEL_W : 0;
  const TX1 = showValues ? valX - VAL_W : tagX - (showTags ? TAG_GAP : 0);
  const height = STRIP0 + n * ROW + (showTimeAxis ? 26 : 0);
  const strip = (k: number) => STRIP0 + k * ROW;
  const half = (Math.min(threshold, range) / range) * (SH / 2);
  const bandTop = (k: number) => strip(k) + SH / 2 - half;
  const bandBot = (k: number) => strip(k) + SH / 2 + half;
  const words = { ...DEFAULT_TAGS, ...tags };

  const timeTicks = useMemo(() => {
    const step = history <= 6 ? (compact ? 2 : 1) : history <= 15 ? (compact ? 6 : 3) : compact ? 10 : 5;
    const out: number[] = [];
    for (let s = 0; s <= history + 1e-9; s += step) out.push(s);
    return out;
  }, [history, compact]);

  useEffect(() => {
    const svg = ref.current;
    if (!svg) return;
    const ins = Array.from(svg.querySelectorAll<SVGPathElement>("[data-sync-hist-in]"));
    const outs = Array.from(svg.querySelectorAll<SVGPathElement>("[data-sync-hist-out]"));
    const unobserve = observe(svg);
    const unsubscribe = subscribe((f) => {
      for (let k = 0; k < f.history.length; k++) {
        const h = f.history[k];
        const N = h.length;
        const yc = STRIP0 + k * ROW + SH / 2;
        let d = "";
        let prev = 0;
        for (let j = 0; j < N; j++) {
          const v = h[j];
          const x = TX0 + (j / (N - 1)) * (TX1 - TX0);
          const y = yc - (clamp(v, -range, range) / range) * (SH / 2);
          d += `${j === 0 || Math.abs(v - prev) > 180 ? "M" : "L"}${x.toFixed(1)} ${y.toFixed(1)}`;
          prev = v;
        }
        ins[k]?.setAttribute("d", d);
        outs[k]?.setAttribute("d", d);
      }
    });
    return () => {
      unsubscribe();
      unobserve();
    };
  }, [subscribe, observe, range, TX0, TX1, n]);

  return (
    <svg
      ref={ref}
      data-bloom
      className={["eu-sync-svg", "eu-sync-part", "eu-sync-strips", className].filter(Boolean).join(" ")}
      viewBox={`0 0 ${W} ${height}`}
      data-state={reading.state}
      data-compact={compact ? "" : undefined}
      role="img"
      aria-label={ariaLabel ?? `${caption || "Offset history"}: ${n} channels over the last ${history} seconds, limit ±${threshold} degrees`}
    >
      <defs>
        {ch.map((c, k) => (
          <g key={c.id}>
            <clipPath id={`${uid}-in-${k}`}>
              <rect x={TX0} y={bandTop(k)} width={TX1 - TX0} height={bandBot(k) - bandTop(k)} />
            </clipPath>
            <clipPath id={`${uid}-out-${k}`}>
              <path d={`M${TX0} ${strip(k) - 2}H${TX1}V${bandTop(k)}H${TX0}Z M${TX0} ${bandBot(k)}H${TX1}V${strip(k) + SH + 2}H${TX0}Z`} />
            </clipPath>
          </g>
        ))}
      </defs>
      {caption ? (
        <text className="eu-sync-cap" x={0} y={STRIP0 - 12}>
          {caption}
          {captionJp && !compact ? (
            <>
              {" "}
              <tspan className="eu-sync-cap-jp">{captionJp}</tspan>
            </>
          ) : null}
        </text>
      ) : null}
      {unit !== null && unit !== "" ? (
        <text className="eu-sync-unit" x={TX1} y={STRIP0 - 12} textAnchor="end">
          {unit ?? `±${range}° · LAST ${history} s`}
        </text>
      ) : null}
      {ch.map((c, k) => {
        const st = reading.states[c.id] ?? "lock";
        const off = reading.offsets[c.id];
        return (
          <g key={c.id} className="eu-sync-row" data-state={st}>
            {showLabels ? (
              <text className="eu-sync-lbl" x={0} y={strip(k) + SH / 2 + 4}>
                {c.label}
              </text>
            ) : null}
            <rect className="eu-sync-strip" x={TX0} y={strip(k)} width={TX1 - TX0} height={SH} />
            <rect className="eu-sync-band" x={TX0} y={bandTop(k)} width={TX1 - TX0} height={bandBot(k) - bandTop(k)} />
            <line className="eu-sync-zero" x1={TX0} x2={TX1} y1={strip(k) + SH / 2} y2={strip(k) + SH / 2} />
            <line className="eu-sync-edge" x1={TX0} x2={TX1} y1={bandTop(k)} y2={bandTop(k)} />
            <line className="eu-sync-edge" x1={TX0} x2={TX1} y1={bandBot(k)} y2={bandBot(k)} />
            <path className="eu-sync-hist" data-sync-hist-in="" clipPath={`url(#${uid}-in-${k})`} />
            <path className="eu-sync-hist" data-out="" data-sync-hist-out="" clipPath={`url(#${uid}-out-${k})`} />
            <line className="eu-sync-now" x1={TX1} x2={TX1} y1={strip(k) - 2} y2={strip(k) + SH + 2} />
            {showValues ? (
              <text className="eu-sync-val" x={valX} y={strip(k) + SH / 2 + 5} textAnchor="end">
                {off === undefined ? "" : `${signed(off)}°`}
              </text>
            ) : null}
            {showTags ? (
              <g className="eu-sync-tag" data-bloom-skip>
                <rect x={tagX} y={strip(k) + 1} width={W - tagX - 1} height={SH - 2} />
                <text x={tagX + (compact ? 7 : 10)} y={strip(k) + SH / 2 + 4}>
                  {compact && !tags?.[st] ? SHORT_TAG[st] : words[st].label}
                  {words[st].jp && !compact ? (
                    <>
                      {" "}
                      <tspan className="eu-sync-tag-jp">{words[st].jp}</tspan>
                    </>
                  ) : null}
                </text>
              </g>
            ) : null}
          </g>
        );
      })}
      {showTimeAxis
        ? timeTicks.map((s) => {
            const x = TX1 - (s / history) * (TX1 - TX0);
            const y = STRIP0 + n * ROW - 6;
            return (
              <g key={s}>
                <line className="eu-sync-tick" x1={x} x2={x} y1={y} y2={y + 5} />
                <text
                  className="eu-sync-num"
                  data-zero={s === 0 ? "" : undefined}
                  x={x}
                  y={y + 18}
                  textAnchor={s === 0 ? "end" : x - TX0 < 12 ? "start" : "middle"}
                >
                  {s === 0 ? "NOW" : `−${s} s`}
                </text>
              </g>
            );
          })
        : null}
    </svg>
  );
}
