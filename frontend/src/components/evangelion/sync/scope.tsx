"use client";

import { useEffect, useMemo, useRef } from "react";
import { clamp, pickSource, tickLabel, usePartModel, vnoise, type SyncSourceProps } from "./model";

/**
 * EvaScope: a reference scope.
 *
 * Triggered on the reference, so the reference stands still and a channel
 * that keeps phase stands still on top of it; a drifting channel slides
 * sideways, a lost one tangles. An alarm plate shows while any channel is
 * past the limit. Draws from a shared model or runs its own.
 */

/* geometry, viewBox units */
export const SCOPE_W = 480;
export const SCOPE_H = 266;
const SX0 = 0;
const SX1 = 480;
const SY0 = 30;
const SY1 = 226;
const NUM_Y = 248;
const SCOPE_N = 240;

const MID = (SY0 + SY1) / 2;
const HALF = ((SY1 - SY0) / 2) * 0.74;
const sx = (j: number) => SX0 + (j / (SCOPE_N - 1)) * (SX1 - SX0);
const phaseAt = (j: number) => -2 * Math.PI * 2 + (j / (SCOPE_N - 1)) * 4 * Math.PI * 2;

/** the reference never moves */
const REF_PATH = (() => {
  let d = "";
  for (let j = 0; j < SCOPE_N; j++) d += `${j ? "L" : "M"}${sx(j).toFixed(1)} ${(MID - Math.sin(phaseAt(j)) * HALF).toFixed(1)}`;
  return d;
})();

export interface EvaScopeProps extends SyncSourceProps {
  /** caption at the top left; null or "" hides it */
  caption?: string | null;
  captionJp?: string | null;
  /** unit at the top right */
  unit?: string | null;
  /** the reference trace */
  showReference?: boolean;
  /** the division grid */
  showGrid?: boolean;
  /** phase numbers under the screen */
  showScale?: boolean;
  /** plate shown while any channel is past the limit; null or "" hides it */
  alarm?: string | null;
  alarmJp?: string | null;
  ariaLabel?: string;
  className?: string;
}

export function EvaScope(props: EvaScopeProps) {
  const { model: given, channels, options, rest } = pickSource(props);
  const {
    caption = "REFERENCE SCOPE",
    captionJp = "基準波形",
    unit = "REF PHASE °",
    showReference = true,
    showGrid = true,
    showScale = true,
    alarm = "OUT OF PHASE",
    alarmJp = "位相逸脱",
    ariaLabel,
    className,
  } = rest;
  const model = usePartModel(given, channels, options);
  const { subscribe, observe, channels: ch, frequency, reading } = model;
  const ref = useRef<SVGSVGElement | null>(null);

  useEffect(() => {
    const svg = ref.current;
    if (!svg) return;
    const traces = Array.from(svg.querySelectorAll<SVGPathElement>("[data-sync-scope]"));
    const unobserve = observe(svg);
    const unsubscribe = subscribe((f) => {
      const l = f.loss;
      for (let k = 0; k < ch.length; k++) {
        const c = ch[k];
        const ratio = c.frequency / frequency;
        const ph = ((f.offsets[k] ?? 0) * Math.PI) / 180;
        const jit = f.controlled ? 0 : Math.min(0.06, c.noise * 0.01);
        let d = "";
        for (let j = 0; j < SCOPE_N; j++) {
          const th = phaseAt(j);
          let y = c.amplitude * Math.sin(th * ratio + ph);
          if (l > 0) y += l * 0.34 * Math.sin(3 * th * ratio + f.t * (1.1 + k * 0.37) + k);
          if (jit) y += jit * vnoise(j * 0.9 + f.t * 24, k + 31);
          d += `${j ? "L" : "M"}${sx(j).toFixed(1)} ${(MID - clamp(y, -1.25, 1.25) * HALF).toFixed(1)}`;
        }
        traces[k]?.setAttribute("d", d);
      }
    });
    return () => {
      unsubscribe();
      unobserve();
    };
  }, [subscribe, observe, ch, frequency]);

  const gridX = useMemo(() => Array.from({ length: 9 }, (_, i) => SX0 + (i * (SX1 - SX0)) / 8), []);
  const gridY = useMemo(() => Array.from({ length: 5 }, (_, i) => SY0 + (i * (SY1 - SY0)) / 4), []);

  return (
    <svg
      ref={ref}
      data-bloom
      className={["eu-sync-svg", "eu-sync-part", "eu-sync-scope", className].filter(Boolean).join(" ")}
      viewBox={`0 0 ${SCOPE_W} ${SCOPE_H}`}
      data-state={reading.state}
      role="img"
      aria-label={ariaLabel ?? `${caption || "Reference scope"}: ${ch.length} channels against a reference`}
    >
      {caption ? (
        <text className="eu-sync-cap" x={SX0} y={12}>
          {caption}
          {captionJp ? (
            <>
              {" "}
              <tspan className="eu-sync-cap-jp">{captionJp}</tspan>
            </>
          ) : null}
        </text>
      ) : null}
      <rect className="eu-sync-scope-bg" x={SX0} y={SY0} width={SX1 - SX0} height={SY1 - SY0} />
      {showGrid ? (
        <>
          {gridX.map((x, i) => (
            <line key={`gx${i}`} className="eu-sync-grid" data-zero={i === 4 ? "" : undefined} x1={x} x2={x} y1={SY0} y2={SY1} />
          ))}
          {gridY.map((y, i) => (
            <line key={`gy${i}`} className="eu-sync-grid" data-zero={i === 2 ? "" : undefined} x1={SX0} x2={SX1} y1={y} y2={y} />
          ))}
        </>
      ) : null}
      {showReference ? <path className="eu-sync-ref" d={REF_PATH} /> : null}
      {ch.map((c, k) => (
        <path key={c.id} className="eu-sync-trace" data-sync-scope="" data-ch={k} data-state={reading.states[c.id] ?? "lock"} />
      ))}
      <rect className="eu-sync-scope-frame" x={SX0} y={SY0} width={SX1 - SX0} height={SY1 - SY0} />
      {showScale
        ? gridX.map((x, i) =>
            i % 2 === 0 ? (
              <text
                key={`sx${i}`}
                className="eu-sync-num"
                data-zero={i === 4 ? "" : undefined}
                x={x}
                y={NUM_Y}
                textAnchor={i === 0 ? "start" : i === 8 ? "end" : "middle"}
              >
                {tickLabel((i - 4) * 90)}
              </text>
            ) : null,
          )
        : null}
      {unit ? (
        <text className="eu-sync-unit" x={SX1} y={12} textAnchor="end">
          {unit}
        </text>
      ) : null}
      {alarm ? (
        <g className="eu-sync-alarm" transform={`translate(${SX0 + 12} ${SY0 + 12})`}>
          <rect width={182} height={50} />
          <text x={10} y={22}>
            {alarm}
          </text>
          {alarmJp ? (
            <text className="eu-sync-alarm-jp" x={10} y={42}>
              {alarmJp}
            </text>
          ) : null}
        </g>
      ) : null}
    </svg>
  );
}
