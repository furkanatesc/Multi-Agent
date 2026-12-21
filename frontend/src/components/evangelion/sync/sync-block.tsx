"use client";

import { useEffect, useRef } from "react";
import { signed, type SyncChannel, type SyncModelOptions, type SyncScenario, type SyncState, useSyncModel } from "./model";
import { EvaOffsetStrips } from "./offset-strips";
import { EvaPhasePlot } from "./phase-plot";
import { EvaScope } from "./scope";
import { EvaStatTile, type EvaStatTone } from "./stat-tile";
import { EvaStatusPlate, type EvaStatusTone } from "./status-plate";

/**
 * EvaSyncBlock: a synchronization dashboard built from the sync parts.
 *
 * One useSyncModel clock drives a header with an EvaStatusPlate, four
 * EvaStatTile readouts (mean cos Δφ, worst offset, drift rate, out count),
 * EvaPhasePlot beside EvaScope, and EvaOffsetStrips under them. Every part is
 * exported on its own; this file is the reference composition.
 */

export interface EvaSyncBlockProps extends Omit<SyncModelOptions, "enabled"> {
  channels: SyncChannel[];
  /** where the channels are heading; every change starts a new transition from where they are now */
  scenario?: SyncScenario;
  /** title plate; null hides it */
  title?: string | null;
  titleJp?: string | null;
  /** shown beside the title, e.g. the unit or system being watched; null hides it */
  source?: string | null;
  /** line under the source; defaults to "{n} CH · REF {f} Hz · LIMIT ±{threshold}°"; null hides it */
  meta?: string | null;
  showHeader?: boolean;
  /** the IN PHASE / PHASE DRIFT / OUT OF PHASE plate in the header */
  showStatus?: boolean;
  /** the scope's alarm plate (over its top left while a channel is out); null hides it */
  scopeAlarm?: string | null;
  scopeAlarmJp?: string | null;
  showReadouts?: boolean;
  showPlot?: boolean;
  showScope?: boolean;
  showStrips?: boolean;
  className?: string;
}

const PLATE: Record<SyncState, { tone: EvaStatusTone; label: string; jp: string }> = {
  lock: { tone: "ok", label: "IN PHASE", jp: "同期" },
  drift: { tone: "warn", label: "PHASE DRIFT", jp: "位相偏差" },
  out: { tone: "alert", label: "OUT OF PHASE", jp: "位相逸脱" },
};

const worstTone = (s: SyncState): EvaStatTone => (s === "out" ? "alert" : s === "drift" ? "warn" : "default");

export function EvaSyncBlock({
  channels,
  scenario = "locked",
  duration = 6000,
  offsets,
  threshold = 30,
  range = 90,
  frequency = 1,
  history = 12,
  paused = false,
  spread = 1,
  onStateChange,
  title = "SYNCHRONIZATION",
  titleJp = "同期",
  source = "KESTREL-04 · PHASE MONITOR",
  meta,
  showHeader = true,
  showStatus = true,
  scopeAlarm = "OUT OF PHASE",
  scopeAlarmJp = "位相逸脱",
  showReadouts = true,
  showPlot = true,
  showScope = true,
  showStrips = true,
  className,
}: EvaSyncBlockProps) {
  const model = useSyncModel(channels, { scenario, duration, offsets, threshold, range, frequency, history, paused, spread, onStateChange });
  const { reading: r, observe } = model;
  const rootRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => observe(rootRef.current), [observe]);

  const n = model.channels.length;
  const plate = PLATE[r.state];
  const metaLine = meta === undefined ? `${n} CH · REF ${frequency.toFixed(2)} Hz · LIMIT ±${threshold}°` : meta;
  const plots = showPlot || showScope || showStrips;

  return (
    <div
      ref={rootRef}
      className={className ? `eu-sync ${className}` : "eu-sync"}
      data-state={r.state}
      data-scenario={offsets ? "controlled" : scenario}
    >
      {showHeader ? (
        <div className="eu-sync-head">
          {title || titleJp ? (
            <div className="eu-sync-title">
              {title ? <span className="eu-sync-title-en">{title}</span> : null}
              {titleJp ? <span className="eu-sync-title-jp">{titleJp}</span> : null}
            </div>
          ) : null}
          {source || metaLine ? (
            <div className="eu-sync-source">
              {source ? <span>{source}</span> : null}
              {metaLine ? <span className="eu-sync-meta">{metaLine}</span> : null}
            </div>
          ) : null}
          {showStatus ? <EvaStatusPlate tone={plate.tone} label={plate.label} labelJp={plate.jp} /> : null}
        </div>
      ) : null}

      {showReadouts ? (
        <div className="eu-sync-readouts">
          <EvaStatTile label="SYNC RATIO" labelJp="同期率" value={r.ratio.toFixed(1)} unit="%" caption="MEAN COS Δφ" />
          <EvaStatTile
            label="WORST OFFSET"
            labelJp="最大偏差"
            value={signed(r.worst.offset)}
            unit="°"
            caption={r.worst.label ? `${signed(r.worst.ms)} ms · ${r.worst.label}` : ""}
            tone={worstTone(r.state)}
          />
          <EvaStatTile label="DRIFT RATE" labelJp="偏差速度" value={signed(r.drift)} unit="°/s" caption={r.fastest.label} />
          <EvaStatTile
            label="OUT OF PHASE"
            labelJp="逸脱"
            value={`${r.out.length}/${n}`}
            caption={`LIMIT ±${threshold}°`}
            tone={r.state === "out" ? "alert" : "default"}
          />
        </div>
      ) : null}

      {plots ? (
        <div className="eu-sync-scroll">
          <div className="eu-sync-plots" data-plot={showPlot ? "" : undefined} data-scope={showScope ? "" : undefined}>
            {showPlot ? <EvaPhasePlot model={model} /> : null}
            {showScope ? <EvaScope model={model} alarm={scopeAlarm} alarmJp={scopeAlarmJp} /> : null}
            {showStrips ? <EvaOffsetStrips model={model} className="eu-sync-plots-wide" /> : null}
          </div>
        </div>
      ) : null}
    </div>
  );
}

