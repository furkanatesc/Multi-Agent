"use client";

import { useEffect, useSyncExternalStore, type CSSProperties } from "react";
import { createPortal } from "react-dom";
import "./styles/evangelion-alert-flash.css";

/**
 * EvaAlertFlash: a full-screen alarm card. A huge word scrolls through a band
 * while the furniture round it (chevron tapes, kanji plates, corner tags)
 * blinks. Three looks:
 *
 *   emergency  black field, red chevron tapes, kanji plates, an orange word
 *              band scrolling left; the tapes blink.
 *   danger     flat red field, a black band with the word in red, kanji
 *              plates above and below, outlined corner tags; word and tags blink.
 *   alert      orange-red field, black arrow tapes scrolling inward, a black
 *              word that fades out and back while a caution bar takes its place.
 *
 * align="center" sets the word once, centred and still, instead of the marquee.
 *
 * Blinking is capped at 3 per second (photosensitivity guidance) and turns off,
 * with the scrolling, under prefers-reduced-motion. Styles live in
 * app/ui/evangelion/evangelion-alert-flash.css; themes recolour it through the
 * --af-* custom properties only.
 */

export type AlertFlashVariant = "emergency" | "danger" | "alert";

export interface EvaAlertFlashProps {
  variant?: AlertFlashVariant;
  /** shown or not; a change to true restarts the card */
  open?: boolean;
  /** the big word; defaults to the variant name in capitals */
  word?: string;
  /** the kanji on the plates */
  jp?: string;
  /** small outlined tag (danger corners, alert caution bar) */
  tag?: string;
  /** word band scroll speed, in word lengths per second; 0 holds it still */
  speed?: number;
  /** "marquee" repeats the word across the band; "center" sets it once,
   *  centred and still, between the plates */
  align?: "marquee" | "center";
  /** blinks per second, at most 3 */
  rate?: number;
  /** closes itself after this many ms; omit to stay until `open` is false */
  duration?: number;
  onDone?: () => void;
  /** draw inside the parent box instead of over the whole screen */
  contained?: boolean;
  className?: string;
  style?: CSSProperties;
}

const DEFAULTS: Record<AlertFlashVariant, { word: string; jp: string; tag: string; speed: number; rate: number }> = {
  emergency: { word: "EMERGENCY", jp: "非常事態", tag: "EMERGENCY", speed: 0.55, rate: 2 },
  danger: { word: "DANGER", jp: "危険", tag: "ALERT", speed: 0.18, rate: 2 },
  alert: { word: "ALERT", jp: "警報", tag: "CAUTION", speed: 0.3, rate: 1 },
};

export const ALERT_FLASH_MAX_RATE = 3;

const noopSubscribe = () => () => {};

export function EvaAlertFlash({
  variant = "emergency",
  open = true,
  word,
  jp,
  tag,
  speed,
  align = "marquee",
  rate,
  duration,
  onDone,
  contained = false,
  className,
  style,
}: EvaAlertFlashProps) {
  const d = DEFAULTS[variant];
  const w = word ?? d.word;
  const j = jp ?? d.jp;
  const t = tag ?? d.tag;
  const sp = Math.max(0, speed ?? d.speed);
  const hz = Math.min(ALERT_FLASH_MAX_RATE, Math.max(0.2, rate ?? d.rate));
  // true on the client after hydration, false on the server: the portal needs a document
  const mounted = useSyncExternalStore(noopSubscribe, () => true, () => false);
  useEffect(() => {
    if (!open || !duration) return;
    const id = window.setTimeout(() => onDone?.(), duration);
    return () => window.clearTimeout(id);
  }, [open, duration, onDone]);
  // full screen, it behaves like the Emergency overlay: the page behind it
  // holds still and Escape dismisses it early
  useEffect(() => {
    if (!open || contained) return;
    const root = document.documentElement;
    const prev = root.style.overflow;
    root.style.overflow = "hidden";
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onDone?.();
    };
    window.addEventListener("keydown", onKey);
    return () => {
      root.style.overflow = prev;
      window.removeEventListener("keydown", onKey);
    };
  }, [open, contained, onDone]);

  if (!open) return null;

  const vars = {
    "--af-blink": `${(1 / hz).toFixed(3)}s`,
    "--af-scroll": sp > 0 ? `${(1 / sp).toFixed(3)}s` : "0s",
    ...style,
  } as CSSProperties;

  const centered = align === "center";
  const words = Array.from({ length: centered ? 1 : 6 }, (_, i) => (
    <span key={i} className="eu-af-word" data-bloom="text">
      {w}
    </span>
  ));
  const plates = (n: number) =>
    Array.from({ length: n }, (_, i) => (
      <span key={i} className="eu-af-plate" data-bloom="text">
        {j}
      </span>
    ));

  const body = (
    <div
      className={["eu-af", className].filter(Boolean).join(" ")}
      data-variant={variant}
      data-contained={contained ? "" : undefined}
      data-bloom-cover={contained ? undefined : ""}
      data-still={sp === 0 || centered ? "" : undefined}
      data-align={centered ? "center" : undefined}
      role="alert"
      aria-label={`${w} ${j}`}
      style={vars}
    >
      {variant === "emergency" && (
        <>
          <div className="eu-af-row eu-af-row-top">
            <div className="eu-af-chev eu-af-blinker" data-dir="up" />
            <div className="eu-af-plates eu-af-drift-r">{plates(8)}</div>
          </div>
          <div className="eu-af-band" data-bloom>
            <div className="eu-af-track">{words}</div>
          </div>
          <div className="eu-af-row eu-af-row-bot">
            <div className="eu-af-chev eu-af-blinker" data-dir="down" />
            <div className="eu-af-plates eu-af-drift-r">{plates(8)}</div>
          </div>
        </>
      )}

      {variant === "danger" && (
        <>
          <span className="eu-af-tag eu-af-blinker" data-corner="tl">
            {t}
          </span>
          <div className="eu-af-plates eu-af-plates-solo">{plates(1)}</div>
          <div className="eu-af-band" data-bloom>
            {/* the word blinks on the beat while its track scrolls: two
                elements, so neither animation overrides the other */}
            <div className="eu-af-blinker">
              <div className="eu-af-track">{words}</div>
            </div>
          </div>
          <div className="eu-af-plates eu-af-plates-solo">{plates(1)}</div>
          <span className="eu-af-tag eu-af-blinker" data-corner="br">
            {t}
          </span>
        </>
      )}

      {variant === "alert" && (
        <>
          <div className="eu-af-tape" data-dir="in" data-bloom>
            <span className="eu-af-diamond" data-bloom />
          </div>
          <div className="eu-af-band" data-bloom>
            <div className="eu-af-fader">
              <div className="eu-af-track">{words}</div>
            </div>
            <div className="eu-af-caution" aria-hidden>
              <span className="eu-af-caution-bar" data-bloom />
              <span className="eu-af-caution-tag" data-bloom="text">{t}</span>
            </div>
          </div>
          <div className="eu-af-tape" data-dir="in" data-bloom>
            <span className="eu-af-diamond" data-bloom />
          </div>
        </>
      )}
    </div>
  );

  if (contained) return body;
  if (!mounted) return null;
  const host = document.querySelector(".eu-shell") ?? document.body;
  return createPortal(body, host);
}
