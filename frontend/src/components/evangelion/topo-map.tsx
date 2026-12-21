"use client";

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
} from "react";
import {
  Dialog,
  DialogBackdrop,
  DialogClose,
  DialogContent,
  DialogTitle,
} from "@ui-sdk/react/dialog";
import * as THREE from "three";
import { markBloomCanvasDirty, registerBloomCanvas } from "./post-sync";
import { playSfx } from "./sfx";
import { useEvaTheme, type EvaTheme } from "./theme";
import "./styles/evangelion-topo-map.css";

/**
 * EvaTopoMap: interactive 3D topographic contour map built with Three.js (WebGL2).
 *
 * - Multi-tier contour isolines with configurable band count or physical step interval.
 * - Supports real-world elevation tiles (`geo`), multi-tile grids (`tiles`),
 *   procedural terrain (`custom`), heightmap URLs, 2D matrices, sampler functions, or `"flat"`.
 * - Optional signal spikes, draped polygon/circle/radial zones, markers, and stacked layers.
 *
 * Works with EvaPostLayer via `data-bloom` on the WebGL canvas.
 */

export type TopoViewPreset = "3d" | "top" | "low" | "stack";
export type TopoTone = "red" | "blue" | "yellow" | "amber" | "mint";
export type TopoMarkerShape = "octahedron" | "diamond" | "pin" | "ring";
export type TopoDemEncoding = "terrarium" | "mapbox";
export type TopoLayerKind = "heatmap" | "grid" | "contours";
export type TopoZoneShape = "polygon" | "circle" | "radial";
export type TopoTerrainFeatureKind = "peak" | "ridge" | "caldera" | "basin" | "plateau";

export interface TopoGeoSurface {
  /** Real-world Earth elevation fetched from Terrarium / Mapbox DEM tiles */
  type: "geo";
  lat: number;
  lng: number;
  /** Half-width of the square terrain patch in kilometers (default 12) */
  radiusKm?: number;
  /** Target tile grid density per side to stitch across `radiusKm` (e.g. 2 = ~2×2 tiles, 3 = ~3×3 tiles; max 6) */
  tiles?: number;
  /** Optional Web Mercator zoom override (2..14); auto-selected from radiusKm & tiles when omitted */
  zoom?: number;
  /** Custom RGB DEM tile URL template containing {z}, {x}, {y} (defaults to AWS Open Data Terrarium) */
  tileUrl?: string;
  /** Pixel decoding formula (default "terrarium") */
  encoding?: TopoDemEncoding;
}

export interface TopoSlippyTile {
  /** Explicit Web Mercator DEM slippy tile coordinates */
  z: number;
  x: number;
  y: number;
  tileUrl?: string;
  encoding?: TopoDemEncoding;
}

export type TopoTileSource =
  | TopoSlippyTile
  | TopoGeoSurface
  | TopoCustomSurface
  | TopoHeightmapSurface
  | TopoGridSurface
  | number[][]
  | ((x: number, z: number) => number);

export interface TopoTilesSurface {
  /** Seamlessly combine N tiles (2D `tiles[row][col]` grid or flat array of N tiles) into one continuous undistorted surface */
  type: "tiles";
  /** Row-major 2D grid `[row][col]` (north-to-south, west-to-east) or flat array of N tiles */
  tiles: TopoTileSource[][] | TopoTileSource[];
  /** Number of columns when `tiles` is a flat array (auto-inferred from Slippy x/y coords or ceil(sqrt(N)) when omitted) */
  cols?: number;
  /** Optional physical [min, max] elevation range override; auto-computed across all N tiles when omitted */
  range?: [number, number];
  /** Per-tile sample resolution before stitching (auto-scaled from tile count when omitted, clamped 24..128) */
  tileResolution?: number;
  /** Optional cosine feather width in samples across internal seams when combining independent tiles (default 0) */
  seamBlend?: number;
}

export interface TopoTerrainFeature {
  /** Landform primitive composed into a procedural terrain surface */
  kind: TopoTerrainFeatureKind;
  /** Normalized X in [-1..1] (+X = East) */
  x: number;
  /** Normalized Z in [-1..1] (-Z = North) */
  z: number;
  /** Feature height (or depth for "basin") in `unit` (or 0..1 normalized if <= 1.5) */
  height: number;
  /** Footprint radius in normalized [-1..1] plane space (default 0.35) */
  radius?: number;
  /** Orientation angle in degrees (used by "ridge", default 0) */
  angle?: number;
  /** Elongation ratio (used by "ridge", default 2.8) */
  aspect?: number;
  /** Rim width factor 0.1..0.8 (used by "caldera", default 0.32) */
  rim?: number;
}

export interface TopoCustomSurface {
  /** Procedural terrain or custom elevation data (alternative to `{ type: "geo", lat, lng }`) */
  type: "custom";
  /** Deterministic seed for ridged multifractal terrain synthesis (default 1) */
  seed?: number;
  /** Half-width of the terrain patch in km (matches `geo.radiusKm` for km-based zone radii, default 12) */
  radiusKm?: number;
  /** Physical [min, max] elevation range in `unit` (default [0, 1600]) */
  range?: [number, number];
  /** Procedural ridged erosion roughness 0..1 (default 0.48) */
  roughness?: number;
  /** Fractal detail octaves 1..6 (default 5) */
  octaves?: number;
  /** Declarative landforms (calderas, mountain ridges, peaks, basins, plateaus) */
  features?: TopoTerrainFeature[];
  /** Optional explicit 2D elevation matrix (row-major north-to-south, west-to-east) */
  data?: number[][];
  /** Optional custom `(x, z) => number` elevation function in normalized [-1..1] space */
  sample?: (x: number, z: number) => number;
}

export interface TopoHeightmapSurface {
  /** Load elevation from any PNG/WebP/JPG heightmap URL */
  type: "heightmap";
  src: string;
  /** Physical [min, max] elevation for grayscale heightmaps (default [0, 1000]) */
  range?: [number, number];
  /** Pixel decoding mode (default "grayscale") */
  encoding?: "grayscale" | TopoDemEncoding;
}

export interface TopoGridSurface {
  /** 2D numeric grid (row-major north-to-south, west-to-east): DEM array, latency grid, LiDAR scan */
  type: "grid";
  data: number[][];
  /** Physical [min, max] clamp; derived from data min/max if omitted */
  range?: [number, number];
}

export type TopoSurface =
  | TopoGeoSurface
  | TopoTilesSurface
  | TopoCustomSurface
  | TopoHeightmapSurface
  | TopoGridSurface
  | "flat"
  | number[][]
  | ((x: number, z: number) => number);

export interface EvaTopoMarker {
  id: string;
  label: string;
  /** Secondary line shown in the hover/pinned tooltip */
  detail?: string;
  /** Normalized X in [-1..1] across the surface (+X = East) */
  x?: number;
  /** Normalized Z in [-1..1] across the surface (-Z = North) */
  z?: number;
  /** Real-world latitude (projected automatically when `surface` is `{ type: "geo" }`) */
  lat?: number;
  /** Real-world longitude (projected automatically when `surface` is `{ type: "geo" }`) */
  lng?: number;
  /** Elevation offset above local terrain in `unit` (0 sits on the surface) */
  altitude?: number;
  tone?: TopoTone;
  shape?: TopoMarkerShape;
  /** Pins this marker initially if no controlled selection is set */
  locked?: boolean;
}

export interface EvaTopoSpike {
  id?: string;
  /** Normalized X in [-1..1] (or provide lat/lng on geo surfaces) */
  x?: number;
  /** Normalized Z in [-1..1] */
  z?: number;
  lat?: number;
  lng?: number;
  /** Peak vertical displacement in world relief units (default 1.35) */
  amplitude?: number;
  /** Footprint radius in normalized [-1..1] plane space (default 0.24) */
  radius?: number;
  /** Cusp sharpness exponent: lower = sharper needle spire (default 0.78) */
  sharpness?: number;
  /** Adds sharp flanking satellite spires around the main needle (default true) */
  harmonics?: boolean;
  /** Show the blinking 3D vertical graduated measurement scale beside the spike (default true) */
  gauge?: boolean;
  /** Gauge color tone (default "red") */
  tone?: TopoTone;
  label?: string;
}

export type EvaTopoZoneVertex =
  | [number, number]
  | { x?: number; z?: number; lat?: number; lng?: number };

export interface EvaTopoZone {
  id?: string;
  /** Optional zone label shown when showLabels is true */
  label?: string;
  /**
   * Custom polygon vertices in normalized `[-1..1]` plane space (`[x, z]`) or `{ lat, lng }` on geo surfaces.
   * Supports arbitrary concave or convex shapes rendered via GPU signed-distance fields.
   */
  points?: EvaTopoZoneVertex[];
  /** Optional corner rounding for custom `points` polygons in normalized units (default 0.025; 0 = sharp vertices) */
  cornerRadius?: number;
  /** Fallback shape when `points` is omitted: "polygon", "circle", or "radial" (stepped serrated sector) */
  shape?: TopoZoneShape;
  /** Center in normalized [-1..1] plane space (when using circle / radial without `points`) */
  x?: number;
  z?: number;
  /** Real-world center (when surface is `{ type: "geo" }` and using circle / radial without `points`) */
  lat?: number;
  lng?: number;
  /** Radius in normalized [-1..1] plane space (circle / radial) */
  radius?: number;
  /** Real-world radius in km (works on both `{ type: "geo" }` and `{ type: "custom", radiusKm }`) */
  radiusKm?: number;
  /** Number of angular sectors when shape === "radial" (default 12) */
  sectors?: number;
  /** Subtle contour-aware elevation shading & gentle border coupling (default true) */
  contourAware?: boolean;
  /** Interior tint intensity 0..1 (default 0.34 — airy & legible) */
  opacity?: number;
  /** Color tone ("red" | "blue" | "yellow" | "amber" | "mint") */
  tone?: TopoTone;
  /** Optional custom CSS hex color override */
  color?: string;
}

export interface EvaTopoLayer {
  id: string;
  /** Stacked layer rendering mode */
  kind: TopoLayerKind;
  /** Optional label shown in the top-left layer legend when showLabels is true */
  label?: string;
  /** Optional independent surface/matrix for this layer (defaults to base surface) */
  surface?: TopoSurface;
  /** Explicit Y offset above the base datum plane; auto-stacked above terrain peaks & spikes when omitted */
  offsetY?: number;
  /** Optional 3D vertical displacement on this layer (0 = flat sheet, >0 = sculpted relief) */
  relief?: number;
  /** Optional plane tilt around X axis in degrees (e.g. 16 for an angled index grid, default 0) */
  tilt?: number;
  /** Relative plane scale (default 1.0, or 0.9 for grid) */
  scale?: number;
  /** Grid divisions (for "grid") or contour band count (for "heatmap" | "contours") */
  density?: number;
  /** Visual opacity 0..1 */
  opacity?: number;
  /** Accent color tone */
  tone?: TopoTone;
  /** Optional custom CSS hex color override */
  color?: string;
  /** Toggle visibility without removing from array (default true) */
  visible?: boolean;
}

export interface EvaTopoReadout {
  label: string;
  value: string;
  progress?: number;
  tone?: TopoTone;
}

export interface EvaTopoHeader {
  title?: ReactNode;
  jp?: ReactNode;
  subtitle?: ReactNode;
  badge?: ReactNode;
  badgeTone?: TopoTone;
}

export interface TopoSurfaceMeta {
  min: number;
  max: number;
  width: number;
  height: number;
}

export interface EvaTopoMapProps {
  /** Required elevation surface: geo coordinates, multi-tile grid, procedural terrain, heightmap, 2D matrix, sampler function, or `"flat"`. */
  surface: TopoSurface;
  /** Physical [min, max] elevation range override; auto-derived from DEM / matrix when omitted */
  elevationRange?: [number, number];
  /** Display unit for elevation & tooltips (default "M") */
  unit?: string;
  /** Displaced mesh subdivision along each axis (default 196, clamped 48..256) */
  resolution?: number;
  /** Number of elevation contour bands (default 22) */
  contourLevels?: number;
  /** Physical contour interval in `unit` (overrides contourLevels when set) */
  step?: number;
  /** Vertical exaggeration factor (default 1) */
  relief?: number;
  /** Optional physical water / floor cutoff in `unit` (areas below cut cleanly to black with a glowing shoreline contour) */
  waterLevel?: number;
  /** Signal spikes with optional vertical 3D scale gauge (up to 6) */
  spikes?: EvaTopoSpike[];
  /** Overlapping colored zones draped onto the 3D surface (red/blue/yellow/custom, circle/radial/polygon, up to 10 shader zones + polygons) */
  zones?: EvaTopoZone[];
  /** Show/hide zones without clearing `zones` (default true) */
  showZones?: boolean;
  /** Interactive 3D point markers with hover tooltips and optional click-to-pin */
  markers?: EvaTopoMarker[];
  /** Show/hide all 3D markers, drop-lines, footprints and tooltips without clearing `markers` (default true) */
  showMarkers?: boolean;
  /** Show/hide zone inline labels and stacked layer legend labels (default true) */
  showLabels?: boolean;
  /** How marker tooltips appear: "hover" (hover to inspect, click to pin), "click" (click only), or false to disable (default "hover") */
  tooltip?: "hover" | "click" | false;
  /** Controlled pinned/selected marker id */
  selectedMarkerId?: string | null;
  /** Initial pinned marker id (uncontrolled) */
  defaultSelectedMarkerId?: string | null;
  onSelectMarker?: (id: string | null) => void;
  /** Flexible stacked spatial data layers floating above the base surface */
  layers?: EvaTopoLayer[];
  /** Vertical spacing between auto-stacked layers in world units (default 1.45) */
  layerGap?: number;
  /** Show perimeter frame and edge ticks around the map (default false) */
  frame?: boolean;
  /** Lifecycle callbacks for async geo DEM and heightmap image loads */
  onSurfaceLoad?: (meta: TopoSurfaceMeta) => void;
  onSurfaceError?: (error: Error) => void;
  /** Controlled camera view preset */
  view?: TopoViewPreset;
  /** Initial camera view preset (default "3d") */
  defaultView?: TopoViewPreset;
  onViewChange?: (view: TopoViewPreset) => void;
  /** Initial camera yaw in degrees (default 22) */
  yaw?: number;
  /** Camera pitch in degrees (overrides active view preset when provided) */
  pitch?: number;
  /** Gentle turntable auto-rotation (true = 4 deg/s, or custom deg/s) */
  autoRotate?: boolean | number;
  /** Drag to orbit, Shift+drag or right-drag to pan, Ctrl/Cmd+wheel or +/− to zoom, hover/click markers (default true) */
  interactive?: boolean;
  /** Optional header strip above the viewport */
  header?: false | EvaTopoHeader;
  /** Show camera view switcher buttons */
  controls?: boolean;
  /** Show a fullscreen dialog toggle button in the map chrome (default true) */
  fullscreen?: boolean;
  /** Optional extra controls/footer rendered at the bottom of the fullscreen dialog */
  fullscreenFooter?: ReactNode;
  /** Optional right-edge vertical elevation scale ruler (default false) */
  elevationRuler?: boolean;
  /** Optional bottom-left compact telemetry bars */
  readouts?: EvaTopoReadout[];
  /** Optional bottom-left camera AZM / ELV coordinate line (default false) */
  telemetry?: boolean;
  /** Optional bottom footer text */
  footer?: ReactNode;
  /** Viewport height in px or CSS length (default 520) */
  height?: number | string;
  ariaLabel?: string;
  className?: string;
}

// ---------------------------------------------------------------------------
// Constants & Web Mercator DEM tile loaders
// ---------------------------------------------------------------------------
const PLANE_SIZE = 10;
const HALF = PLANE_SIZE / 2;
const RELIEF_UNIT = 1.65;
const MAX_ZONES = 8;
const ZONE_SDF_SIZE = 192;
const MAX_SPIKES = 6;
const MAX_GEO_TILES_PER_AXIS = 8;
const DEG = Math.PI / 180;
const MIN_DIST = 2.6;
const MIN_PITCH = 16 * DEG;
const MAX_PITCH = 88.5 * DEG;
const CAM_FOV_DEG = 38;
const TAN_HALF_V = Math.tan(CAM_FOV_DEG * 0.5 * DEG);
const EARTH_CIRCUMFERENCE_M = 40075016.686;

/** Compute undistorted world-space half-dimensions for a surface aspect ratio (cols / rows). */
function planeHalfDims(aspect = 1): [number, number] {
  const safe = Math.max(0.25, Math.min(4, Number.isFinite(aspect) && aspect > 0 ? aspect : 1));
  return safe >= 1 ? [HALF, HALF / safe] : [HALF * safe, HALF];
}

/**
 * Constrained tactical zoom-out bounds:
 * - Single-surface map: keeps the real undistorted terrain slab tightly framed (full-bleed in TOP view,
 *   constrained in 3D/LOW so you never shrink it into distant empty void).
 * - Stacked layers active (in 3D / LOW / STACK): expands smoothly with `topLayerCeiling` so every floating
 *   layer can be viewed without clipping.
 */
function computeMaxDist(
  pitchRad: number,
  aspect: number,
  allowLayerZoomOut: boolean,
  topLayerCeiling: number,
  halfW = HALF,
  halfD = HALF,
): number {
  const safeAspect = Math.max(0.65, Math.min(3.0, aspect));
  const widthCap = halfW / (TAN_HALF_V * safeAspect);
  const heightCap = halfD / TAN_HALF_V;
  const fullBleedCap = Math.min(widthCap, heightCap);
  const isOverhead = pitchRad > 78 * DEG;
  const pitchT = Math.max(0, Math.min(1, (pitchRad - MIN_PITCH) / (54 * DEG)));
  const tacticalMax = isOverhead
    ? Math.max(4.6, fullBleedCap * 0.96)
    : Math.max(5.6, Math.min(7.8 + 1.4 * pitchT, fullBleedCap * 1.12));
  if (allowLayerZoomOut) {
    return Math.max(tacticalMax, 13.5 + topLayerCeiling * 1.45);
  }
  return tacticalMax;
}

/** Zoom-scaled tactical pan clamp inside the real terrain bounds. */
function computePanLimit(
  dist: number,
  maxDist: number,
  aspect: number,
  halfW = HALF,
  halfD = HALF,
): [number, number] {
  const safeAspect = Math.max(0.65, Math.min(3.0, aspect));
  const zoomFrac = Math.max(0, Math.min(1, (maxDist - dist) / Math.max(0.5, maxDist - MIN_DIST)));
  const halfVisY = dist * TAN_HALF_V;
  const halfVisX = halfVisY * safeAspect;
  const limX = Math.max(0, Math.min(halfW * 0.72, (0.35 + 0.65 * zoomFrac) * halfW, Math.max(0.3, halfW - halfVisX * 0.55)));
  const limZ = Math.max(0, Math.min(halfD * 0.72, (0.35 + 0.65 * zoomFrac) * halfD, Math.max(0.3, halfD - halfVisY * 0.55)));
  return [limX, limZ];
}

export const DEFAULT_TERRARIUM_TILE_URL =
  "https://elevation-tiles-prod.s3.amazonaws.com/terrarium/{z}/{x}/{y}.png";

interface TilePixels {
  data: Uint8ClampedArray;
  width: number;
  height: number;
}

const tilePixelCache = new Map<string, Promise<TilePixels>>();

function loadImagePixels(url: string): Promise<TilePixels> {
  const cached = tilePixelCache.get(url);
  if (cached) return cached;

  const promise = new Promise<TilePixels>((resolve, reject) => {
    const img = new Image();
    img.crossOrigin = "anonymous";
    img.decoding = "async";
    img.onload = () => {
      try {
        const w = img.naturalWidth || img.width;
        const h = img.naturalHeight || img.height;
        const c = document.createElement("canvas");
        c.width = w;
        c.height = h;
        const ctx = c.getContext("2d", { willReadFrequently: true });
        if (!ctx) throw new Error("2D canvas context unavailable for DEM decode");
        ctx.drawImage(img, 0, 0);
        const id = ctx.getImageData(0, 0, w, h);
        resolve({ data: id.data, width: w, height: h });
      } catch (err) {
        tilePixelCache.delete(url);
        reject(err instanceof Error ? err : new Error(String(err)));
      }
    };
    img.onerror = () => {
      tilePixelCache.delete(url);
      reject(new Error(`Failed to load elevation image: ${url}`));
    };
    img.src = url;
  });

  tilePixelCache.set(url, promise);
  return promise;
}

function decodeDemPixel(
  r: number,
  g: number,
  b: number,
  encoding: "grayscale" | TopoDemEncoding,
  grayRange: [number, number],
): number {
  if (encoding === "terrarium") return r * 256 + g + b / 256 - 32768;
  if (encoding === "mapbox") return -10000 + (r * 65536 + g * 256 + b) * 0.1;
  const lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
  return grayRange[0] + lum * (grayRange[1] - grayRange[0]);
}

function latLngToTileXY(lat: number, lng: number, z: number): [number, number] {
  const n = 2 ** z;
  const clampedLat = Math.max(-85.0511, Math.min(85.0511, lat));
  const fx = ((lng + 180) / 360) * n;
  const latRad = clampedLat * DEG;
  const fy = ((1 - Math.log(Math.tan(latRad) + 1 / Math.cos(latRad)) / Math.PI) / 2) * n;
  return [fx, fy];
}

function pickGeoZoom(lat: number, radiusKm: number, tilesPerAxis = 1.15): number {
  const cosLat = Math.max(0.15, Math.cos(Math.max(-85, Math.min(85, lat)) * DEG));
  const circ = EARTH_CIRCUMFERENCE_M * cosLat;
  const desiredTiles = Math.max(0.85, Math.min(6, tilesPerAxis));
  const targetTileMeters = (Math.max(0.25, radiusKm) * 2000) / desiredTiles;
  const z = Math.round(Math.log2(Math.max(1, circ / targetTileMeters)));
  return Math.max(2, Math.min(14, z));
}

function geoMetrics(geo: TopoGeoSurface) {
  const radiusKm = Math.max(0.25, geo.radiusKm ?? 12);
  let zoom =
    geo.zoom !== undefined
      ? Math.max(2, Math.min(14, Math.round(geo.zoom)))
      : pickGeoZoom(geo.lat, radiusKm, geo.tiles ?? 1.2);
  const cosLat = Math.max(0.15, Math.cos(Math.max(-85, Math.min(85, geo.lat)) * DEG));
  // Guard runaway zoom/radius combos so stitched tile count stays within MAX_GEO_TILES_PER_AXIS^2
  while (zoom > 2) {
    const nCheck = 2 ** zoom;
    const tileMetersCheck = (EARTH_CIRCUMFERENCE_M * cosLat) / nCheck;
    const spanTiles = (radiusKm * 2000) / tileMetersCheck;
    if (spanTiles <= MAX_GEO_TILES_PER_AXIS - 1) break;
    zoom--;
  }
  const n = 2 ** zoom;
  const tileMeters = (EARTH_CIRCUMFERENCE_M * cosLat) / n;
  const halfTiles = (radiusKm * 1000) / tileMeters;
  const [cx, cy] = latLngToTileXY(geo.lat, geo.lng, zoom);
  return { radiusKm, zoom, n, halfTiles, cx, cy };
}

/** Fetch and seamlessly stitch N real-world Earth DEM tiles around `(lat, lng)` with cross-tile bilinear interpolation. */
export async function sampleGeoElevation(
  surface: TopoGeoSurface,
  sampleSize?: number,
): Promise<{ data: number[][]; range: [number, number]; zoom: number; tileCount: number }> {
  const { zoom, n, halfTiles, cx, cy } = geoMetrics(surface);
  const template = surface.tileUrl ?? DEFAULT_TERRARIUM_TILE_URL;
  const encoding = surface.encoding ?? "terrarium";

  const txMin = Math.floor(cx - halfTiles);
  const txMax = Math.floor(cx + halfTiles);
  const tyMin = Math.max(0, Math.floor(cy - halfTiles));
  const tyMax = Math.min(n - 1, Math.floor(cy + halfTiles));

  const tileMap = new Map<string, TilePixels>();
  const jobs: Promise<void>[] = [];
  for (let ty = tyMin; ty <= tyMax; ty++) {
    for (let tx = txMin; tx <= txMax; tx++) {
      const wx = ((tx % n) + n) % n;
      const url = template
        .replace("{z}", String(zoom))
        .replace("{x}", String(wx))
        .replace("{y}", String(ty));
      const key = `${tx},${ty}`;
      jobs.push(
        loadImagePixels(url).then((px) => {
          tileMap.set(key, px);
        }),
      );
    }
  }
  await Promise.all(jobs);

  const firstTile = tileMap.values().next().value as TilePixels | undefined;
  const tileW = firstTile?.width ?? 256;
  const tileH = firstTile?.height ?? 256;
  const tileCount = tileMap.size;
  const outSize =
    sampleSize ??
    Math.min(256, Math.max(128, Math.round(Math.max(txMax - txMin + 1, tyMax - tyMin + 1) * 96)));

  const sampleGlobalPixel = (ix: number, iy: number): number => {
    const rawTx = Math.floor(ix / tileW);
    const rawTy = Math.floor(iy / tileH);
    const tx = Math.max(txMin, Math.min(txMax, rawTx));
    const ty = Math.max(tyMin, Math.min(tyMax, rawTy));
    const tile = tileMap.get(`${tx},${ty}`);
    if (!tile) return 0;
    const lx = rawTx < txMin ? 0 : rawTx > txMax ? tileW - 1 : ((ix % tileW) + tileW) % tileW;
    const ly = rawTy < tyMin ? 0 : rawTy > tyMax ? tileH - 1 : ((iy % tileH) + tileH) % tileH;
    const idx = (ly * tile.width + lx) * 4;
    return decodeDemPixel(tile.data[idx], tile.data[idx + 1], tile.data[idx + 2], encoding, [0, 1000]);
  };

  // True cross-tile bilinear sampling across tile edges (zero 1px seams between combined tiles)
  const sampleTileBilinear = (fx: number, fy: number): number => {
    const gx = fx * tileW - 0.5;
    const gy = fy * tileH - 0.5;
    const ix0 = Math.floor(gx);
    const iy0 = Math.floor(gy);
    const dx = gx - ix0;
    const dy = gy - iy0;
    const a = sampleGlobalPixel(ix0, iy0);
    const b = sampleGlobalPixel(ix0 + 1, iy0);
    const c = sampleGlobalPixel(ix0, iy0 + 1);
    const d = sampleGlobalPixel(ix0 + 1, iy0 + 1);
    return a + (b - a) * dx + (c - a) * dy + (a - b - c + d) * dx * dy;
  };

  const rows: number[][] = new Array(outSize);
  let minM = Infinity;
  let maxM = -Infinity;
  const xStart = cx - halfTiles;
  const yStart = cy - halfTiles;
  const span = halfTiles * 2;

  for (let r = 0; r < outSize; r++) {
    const row = new Array<number>(outSize);
    const fy = yStart + (r / (outSize - 1)) * span;
    for (let c = 0; c < outSize; c++) {
      const fx = xStart + (c / (outSize - 1)) * span;
      const val = sampleTileBilinear(fx, fy);
      row[c] = val;
      if (val < minM) minM = val;
      if (val > maxM) maxM = val;
    }
    rows[r] = row;
  }

  return { data: rows, range: [Math.round(minM), Math.round(maxM)], zoom, tileCount };
}

/** Decode any heightmap image URL (grayscale PNG/WebP/JPG or Terrarium/Mapbox RGB) into a 2D elevation grid. */
export async function sampleHeightmapImage(
  surface: TopoHeightmapSurface,
  sampleSize = 128,
): Promise<{ data: number[][]; range: [number, number] }> {
  const px = await loadImagePixels(surface.src);
  const encoding = surface.encoding ?? "grayscale";
  const grayRange: [number, number] = surface.range ?? [0, 1000];

  const rows: number[][] = new Array(sampleSize);
  let minV = Infinity;
  let maxV = -Infinity;

  for (let r = 0; r < sampleSize; r++) {
    const row = new Array<number>(sampleSize);
    const v = (r / (sampleSize - 1)) * (px.height - 1);
    const y0 = Math.floor(v);
    const y1 = Math.min(px.height - 1, y0 + 1);
    const dy = v - y0;
    for (let c = 0; c < sampleSize; c++) {
      const u = (c / (sampleSize - 1)) * (px.width - 1);
      const x0 = Math.floor(u);
      const x1 = Math.min(px.width - 1, x0 + 1);
      const dx = u - x0;
      const at = (ix: number, iy: number) => {
        const idx = (iy * px.width + ix) * 4;
        return decodeDemPixel(px.data[idx], px.data[idx + 1], px.data[idx + 2], encoding, grayRange);
      };
      const a = at(x0, y0);
      const b = at(x1, y0);
      const cc = at(x0, y1);
      const d = at(x1, y1);
      const val = a + (b - a) * dx + (cc - a) * dy + (a - b - cc + d) * dx * dy;
      row[c] = val;
      if (val < minV) minV = val;
      if (val > maxV) maxV = val;
    }
    rows[r] = row;
  }

  return {
    data: rows,
    range: encoding === "grayscale" ? grayRange : [Math.round(minV), Math.round(maxV)],
  };
}

function resampleGrid(grid: number[][], outRows: number, outCols: number): number[][] {
  const srcR = grid.length;
  const srcC = srcR > 0 ? grid[0].length : 0;
  if (srcR < 2 || srcC < 2) {
    return Array.from({ length: outRows }, () => Array.from({ length: outCols }, () => 0));
  }
  if (srcR === outRows && srcC === outCols) return grid;
  const out: number[][] = new Array(outRows);
  for (let r = 0; r < outRows; r++) {
    const v = (r / (outRows - 1)) * (srcR - 1);
    const r0 = Math.floor(v);
    const r1 = Math.min(srcR - 1, r0 + 1);
    const tz = v - r0;
    const row = new Array<number>(outCols);
    for (let c = 0; c < outCols; c++) {
      const u = (c / (outCols - 1)) * (srcC - 1);
      const c0 = Math.floor(u);
      const c1 = Math.min(srcC - 1, c0 + 1);
      const tx = u - c0;
      const a = grid[r0][c0];
      const b = grid[r0][c1];
      const cc = grid[r1][c0];
      const d = grid[r1][c1];
      row[c] = a + (b - a) * tx + (cc - a) * tz + (a - b - cc + d) * tx * tz;
    }
    out[r] = row;
  }
  return out;
}

/**
 * Seamlessly combine an arbitrary `rows × cols` matrix of N elevation tiles into one continuous
 * undistorted 2D elevation grid with shared-border averaging and optional cosine seam feathering.
 */
export function combineElevationTiles(
  tileGrids: (number[][] | null | undefined)[][],
  options?: {
    range?: [number, number];
    tileResolution?: number;
    seamBlend?: number;
  },
): { data: number[][]; range: [number, number]; cols: number; rows: number; aspect: number } {
  const rows = tileGrids.length;
  const cols = rows > 0 ? Math.max(...tileGrids.map((r) => r.length), 0) : 0;
  if (rows === 0 || cols === 0) {
    return { data: [[0, 0], [0, 0]], range: options?.range ?? [0, 500], cols: 1, rows: 1, aspect: 1 };
  }

  let baseH = 0;
  let baseW = 0;
  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < tileGrids[r].length; c++) {
      const g = tileGrids[r][c];
      if (g && g.length >= 2 && g[0].length >= 2) {
        baseH = g.length;
        baseW = g[0].length;
        break;
      }
    }
    if (baseH > 0) break;
  }
  const maxDim = Math.max(rows, cols);
  const autoRes = Math.max(24, Math.min(128, Math.floor(384 / maxDim)));
  const tileH = options?.tileResolution
    ? Math.max(8, Math.min(128, Math.round(options.tileResolution)))
    : Math.max(8, Math.min(autoRes, baseH || autoRes));
  const tileW = options?.tileResolution
    ? Math.max(8, Math.min(128, Math.round(options.tileResolution)))
    : Math.max(8, Math.min(autoRes, baseW || autoRes));

  const strideR = tileH - 1;
  const strideC = tileW - 1;
  const outH = rows * strideR + 1;
  const outW = cols * strideC + 1;
  const sumBuf = new Float64Array(outH * outW);
  const cntBuf = new Uint8Array(outH * outW);

  const normalized: (number[][] | null)[][] = [];
  for (let tr = 0; tr < rows; tr++) {
    const rowNorm: (number[][] | null)[] = [];
    for (let tc = 0; tc < cols; tc++) {
      const raw = tileGrids[tr]?.[tc];
      const g = raw && raw.length >= 2 ? resampleGrid(raw, tileH, tileW) : null;
      rowNorm.push(g);
      if (!g) continue;
      const rOff = tr * strideR;
      const cOff = tc * strideC;
      for (let r = 0; r < tileH; r++) {
        const dstRow = (rOff + r) * outW;
        const srcRow = g[r];
        for (let c = 0; c < tileW; c++) {
          const idx = dstRow + cOff + c;
          const v = srcRow[c];
          if (Number.isFinite(v)) {
            sumBuf[idx] += v;
            cntBuf[idx] += 1;
          }
        }
      }
    }
    normalized.push(rowNorm);
  }

  const data: number[][] = new Array(outH);
  for (let r = 0; r < outH; r++) {
    const row = new Array<number>(outW);
    const base = r * outW;
    for (let c = 0; c < outW; c++) {
      const cnt = cntBuf[base + c];
      row[c] = cnt > 0 ? sumBuf[base + c] / cnt : 0;
    }
    data[r] = row;
  }

  // Optional cosine feathering across internal tile seams when combining independent tiles
  const blendW = Math.max(0, Math.min(Math.floor(Math.min(strideR, strideC) / 2), Math.round(options?.seamBlend ?? 0)));
  if (blendW > 0) {
    for (let tc = 1; tc < cols; tc++) {
      const seamC = tc * strideC;
      for (let r = 0; r < outH; r++) {
        const leftTile = normalized[Math.min(rows - 1, Math.floor(r / strideR))]?.[tc - 1];
        const rightTile = normalized[Math.min(rows - 1, Math.floor(r / strideR))]?.[tc];
        if (!leftTile || !rightTile) continue;
        const lr = r - Math.min(rows - 1, Math.floor(r / strideR)) * strideR;
        const leftEdge = leftTile[lr][tileW - 1];
        const rightEdge = rightTile[lr][0];
        const halfDelta = (rightEdge - leftEdge) * 0.5;
        for (let k = 1; k <= blendW; k++) {
          const w = 0.5 * (1 + Math.cos((Math.PI * k) / (blendW + 1)));
          data[r][seamC - k] += halfDelta * w;
          data[r][seamC + k] -= halfDelta * w;
        }
      }
    }
    for (let tr = 1; tr < rows; tr++) {
      const seamR = tr * strideR;
      for (let c = 0; c < outW; c++) {
        const tc = Math.min(cols - 1, Math.floor(c / strideC));
        const topTile = normalized[tr - 1]?.[tc];
        const botTile = normalized[tr]?.[tc];
        if (!topTile || !botTile) continue;
        const lc = c - tc * strideC;
        const topEdge = topTile[tileH - 1][lc];
        const botEdge = botTile[0][lc];
        const halfDelta = (botEdge - topEdge) * 0.5;
        for (let k = 1; k <= blendW; k++) {
          const w = 0.5 * (1 + Math.cos((Math.PI * k) / (blendW + 1)));
          data[seamR - k][c] += halfDelta * w;
          data[seamR + k][c] -= halfDelta * w;
        }
      }
    }
  }

  let minV = Infinity;
  let maxV = -Infinity;
  for (let r = 0; r < outH; r++) {
    const row = data[r];
    for (let c = 0; c < outW; c++) {
      const v = row[c];
      if (v < minV) minV = v;
      if (v > maxV) maxV = v;
    }
  }
  const range: [number, number] = options?.range ?? [
    Math.round(Number.isFinite(minV) ? minV : 0),
    Math.round(Number.isFinite(maxV) ? maxV : 500),
  ];

  return { data, range, cols, rows, aspect: cols / rows };
}

function isSlippyTile(t: TopoTileSource): t is TopoSlippyTile {
  return (
    typeof t === "object" &&
    t !== null &&
    !Array.isArray(t) &&
    !("type" in t) &&
    typeof (t as TopoSlippyTile).z === "number" &&
    typeof (t as TopoSlippyTile).x === "number" &&
    typeof (t as TopoSlippyTile).y === "number"
  );
}

function normalizeTileLayout(spec: TopoTilesSurface): (TopoTileSource | null)[][] {
  if (!Array.isArray(spec.tiles) || spec.tiles.length === 0) return [];
  if (Array.isArray(spec.tiles[0]) && typeof (spec.tiles[0] as unknown[])[0] !== "number") {
    return spec.tiles as TopoTileSource[][];
  }
  const flat = spec.tiles as TopoTileSource[];
  // Auto-arrange pure Slippy { z, x, y } flat arrays by their actual Web Mercator (x, y) coordinates!
  if (spec.cols === undefined && flat.every((t) => isSlippyTile(t))) {
    const slippy = flat as TopoSlippyTile[];
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    for (const s of slippy) {
      if (s.x < minX) minX = s.x;
      if (s.x > maxX) maxX = s.x;
      if (s.y < minY) minY = s.y;
      if (s.y > maxY) maxY = s.y;
    }
    const cols = Math.min(MAX_GEO_TILES_PER_AXIS, maxX - minX + 1);
    const rows = Math.min(MAX_GEO_TILES_PER_AXIS, maxY - minY + 1);
    const grid: (TopoTileSource | null)[][] = Array.from({ length: rows }, () =>
      Array.from({ length: cols }, () => null),
    );
    for (const s of slippy) {
      const r = s.y - minY;
      const c = s.x - minX;
      if (r >= 0 && r < rows && c >= 0 && c < cols) grid[r][c] = s;
    }
    return grid;
  }
  const cols = Math.max(1, Math.round(spec.cols ?? Math.ceil(Math.sqrt(flat.length))));
  const rows = Math.ceil(flat.length / cols);
  const grid: (TopoTileSource | null)[][] = [];
  for (let r = 0; r < rows; r++) {
    const row: (TopoTileSource | null)[] = [];
    for (let c = 0; c < cols; c++) {
      row.push(flat[r * cols + c] ?? null);
    }
    grid.push(row);
  }
  return grid;
}

function tileSourceIsAsync(t: TopoTileSource | null): boolean {
  if (!t) return false;
  return isSlippyTile(t) || isGeoSurface(t) || isHeightmapSurface(t);
}

/** Fetch, decode, and seamlessly stitch N tiles (`TopoTilesSurface`) into one continuous undistorted elevation grid. */
export async function sampleTilesElevation(
  spec: TopoTilesSurface,
): Promise<{ data: number[][]; range: [number, number]; cols: number; rows: number; aspect: number }> {
  const layout = normalizeTileLayout(spec);
  const rows = layout.length;
  const cols = rows > 0 ? Math.max(...layout.map((r) => r.length), 0) : 0;
  const maxDim = Math.max(1, rows, cols);
  const perTileRes = Math.max(24, Math.min(128, Math.round(spec.tileResolution ?? Math.floor(320 / maxDim))));

  const resolvedGrids: (number[][] | null)[][] = await Promise.all(
    layout.map((row) =>
      Promise.all(
        row.map(async (tile): Promise<number[][] | null> => {
          if (!tile) return null;
          if (isSlippyTile(tile)) {
            const template = tile.tileUrl ?? DEFAULT_TERRARIUM_TILE_URL;
            const url = template
              .replace("{z}", String(tile.z))
              .replace("{x}", String(tile.x))
              .replace("{y}", String(tile.y));
            const res = await sampleHeightmapImage(
              { type: "heightmap", src: url, encoding: tile.encoding ?? "terrarium" },
              perTileRes,
            );
            return res.data;
          }
          if (isGeoSurface(tile)) {
            const res = await sampleGeoElevation(tile, perTileRes);
            return res.data;
          }
          if (isHeightmapSurface(tile)) {
            const res = await sampleHeightmapImage(tile, perTileRes);
            return res.data;
          }
          if (isCustomSurface(tile)) {
            return generateCustomElevation(tile, perTileRes).data;
          }
          if (Array.isArray(tile)) return tile;
          if (isGridSurface(tile)) return tile.data;
          if (typeof tile === "function") {
            return generateCustomElevation({ type: "custom", sample: tile }, perTileRes).data;
          }
          return null;
        }),
      ),
    ),
  );

  return combineElevationTiles(resolvedGrids, {
    range: spec.range,
    tileResolution: spec.tileResolution,
    seamBlend: spec.seamBlend,
  });
}

// ---------------------------------------------------------------------------
// Surface resolution & spike math
// ---------------------------------------------------------------------------
interface ResolvedSurface {
  normAt: (nx: number, nz: number) => number;
  valueAt: (nx: number, nz: number) => number;
  range: [number, number];
  isFlat: boolean;
  /** Physical width / depth aspect ratio (cols / rows, 1.0 for square surfaces) */
  aspect?: number;
}

function buildGridSurface(
  grid: number[][],
  explicitRange?: [number, number],
  minFlatSpan = 1,
  aspect?: number,
): ResolvedSurface {
  const rows = grid.length;
  const cols = rows > 0 ? grid[0].length : 0;
  if (rows < 2 || cols < 2) {
    return { normAt: () => 0, valueAt: () => 0, range: explicitRange ?? [0, 500], isFlat: true, aspect: 1 };
  }

  let dataMin = Infinity;
  let dataMax = -Infinity;
  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) {
      const val = grid[r][c];
      if (Number.isFinite(val)) {
        if (val < dataMin) dataMin = val;
        if (val > dataMax) dataMax = val;
      }
    }
  }
  if (!Number.isFinite(dataMin)) {
    dataMin = 0;
    dataMax = 0;
  }

  const rawSpan = dataMax - dataMin;
  const range: [number, number] = explicitRange ?? [Math.round(dataMin), Math.round(dataMax)];
  const normMin = explicitRange ? Math.min(explicitRange[0], dataMin) : dataMin;
  const normMax = explicitRange ? Math.max(explicitRange[1], dataMax) : dataMax;
  const normSpan = Math.max(minFlatSpan, normMax - normMin);
  const isFlat = rawSpan < Math.min(minFlatSpan, 0.001);

  const sampleRaw = (nx: number, nz: number) => {
    const u = Math.max(0, Math.min(1, (nx + 1) * 0.5)) * (cols - 1);
    const v = Math.max(0, Math.min(1, (nz + 1) * 0.5)) * (rows - 1);
    const c0 = Math.floor(u);
    const r0 = Math.floor(v);
    const c1 = Math.min(cols - 1, c0 + 1);
    const r1 = Math.min(rows - 1, r0 + 1);
    const tx = u - c0;
    const tz = v - r0;
    const a = grid[r0][c0];
    const b = grid[r0][c1];
    const c = grid[r1][c0];
    const d = grid[r1][c1];
    return a + (b - a) * tx + (c - a) * tz + (a - b - c + d) * tx * tz;
  };

  return {
    valueAt: sampleRaw,
    normAt: (nx, nz) => Math.max(0, (sampleRaw(nx, nz) - normMin) / normSpan),
    range,
    isFlat,
    aspect: aspect ?? cols / rows,
  };
}

function buildFnSurface(
  fn: (x: number, z: number) => number,
  explicitRange?: [number, number],
): ResolvedSurface {
  let minV = Infinity;
  let maxV = -Infinity;
  for (let r = 0; r <= 16; r++) {
    const nz = (r / 16) * 2 - 1;
    for (let c = 0; c <= 16; c++) {
      const nx = (c / 16) * 2 - 1;
      const v = fn(nx, nz);
      if (Number.isFinite(v)) {
        if (v < minV) minV = v;
        if (v > maxV) maxV = v;
      }
    }
  }
  if (!Number.isFinite(minV)) {
    minV = 0;
    maxV = 0;
  }
  const span = maxV - minV;
  const isFlat = span < 1e-4;
  const looksNormalized = maxV <= 1.25 && minV >= -0.25 && explicitRange !== undefined;
  const range: [number, number] =
    explicitRange ?? (looksNormalized ? [0, 1000] : [Math.round(minV), Math.round(maxV || 500)]);

  return {
    isFlat,
    range,
    normAt: (nx, nz) => {
      const v = fn(nx, nz);
      if (!Number.isFinite(v) || isFlat) return 0;
      if (looksNormalized) return Math.max(0, v);
      return (v - minV) / Math.max(1e-4, span);
    },
    valueAt: (nx, nz) => {
      const v = fn(nx, nz);
      if (!Number.isFinite(v)) return range[0];
      if (looksNormalized) return range[0] + v * (range[1] - range[0]);
      return v;
    },
  };
}

function isGeoSurface(s: TopoSurface | TopoTileSource): s is TopoGeoSurface {
  return typeof s === "object" && s !== null && !Array.isArray(s) && "type" in s && s.type === "geo";
}
function isTilesSurface(s: TopoSurface | TopoTileSource): s is TopoTilesSurface {
  return typeof s === "object" && s !== null && !Array.isArray(s) && "type" in s && s.type === "tiles";
}
function isCustomSurface(s: TopoSurface | TopoTileSource): s is TopoCustomSurface {
  return typeof s === "object" && s !== null && !Array.isArray(s) && "type" in s && s.type === "custom";
}
function isHeightmapSurface(s: TopoSurface | TopoTileSource): s is TopoHeightmapSurface {
  return typeof s === "object" && s !== null && !Array.isArray(s) && "type" in s && s.type === "heightmap";
}
function isGridSurface(s: TopoSurface | TopoTileSource): s is TopoGridSurface {
  return typeof s === "object" && s !== null && !Array.isArray(s) && "type" in s && s.type === "grid";
}

// Deterministic 2D hash & ridged multifractal terrain generator for `{ type: "custom" }` surfaces
function hash2D(ix: number, iz: number, seed: number): number {
  let n = Math.imul(ix, 374761393) + Math.imul(iz, 668265263) + Math.imul(seed, 1442695041);
  n = (n ^ (n >>> 13)) >>> 0;
  n = Math.imul(n, 1274126177) >>> 0;
  return ((n ^ (n >>> 16)) >>> 0) / 4294967295;
}

function valueNoise2D(x: number, z: number, seed: number): number {
  const ix = Math.floor(x);
  const iz = Math.floor(z);
  const fx = x - ix;
  const fz = z - iz;
  const ux = fx * fx * (3 - 2 * fx);
  const uz = fz * fz * (3 - 2 * fz);
  const a = hash2D(ix, iz, seed);
  const b = hash2D(ix + 1, iz, seed);
  const c = hash2D(ix, iz + 1, seed);
  const d = hash2D(ix + 1, iz + 1, seed);
  return a + (b - a) * ux + (c - a) * uz + (a - b - c + d) * ux * uz;
}

function fbm2D(x: number, z: number, seed: number, octaves: number): number {
  let sum = 0;
  let amp = 0.5;
  let freq = 1;
  let norm = 0;
  for (let i = 0; i < octaves; i++) {
    sum += amp * valueNoise2D(x * freq, z * freq, seed + i * 31);
    norm += amp;
    freq *= 2.04;
    amp *= 0.5;
  }
  return norm > 0 ? sum / norm : 0;
}

function ridgedFbm2D(x: number, z: number, seed: number, octaves: number): number {
  let sum = 0;
  let amp = 0.55;
  let freq = 1.15;
  let weight = 1;
  let norm = 0;
  for (let i = 0; i < octaves; i++) {
    const n = valueNoise2D(x * freq, z * freq, seed + i * 53) * 2 - 1;
    let signal = 1 - Math.abs(n);
    signal *= signal * weight;
    weight = Math.max(0.15, Math.min(1, signal * 1.85));
    sum += signal * amp;
    norm += amp;
    freq *= 2.12;
    amp *= 0.48;
  }
  return norm > 0 ? sum / norm : 0;
}

/**
 * Generates a deterministic 2D elevation grid `{ data, range }` for a custom or
 * procedural terrain spec — the exact same data shape returned by `sampleGeoElevation`.
 */
export function generateCustomElevation(
  spec: TopoCustomSurface,
  sampleSize = 128,
): { data: number[][]; range: [number, number] } {
  if (spec.data && spec.data.length > 0) {
    let minV = Infinity;
    let maxV = -Infinity;
    for (const row of spec.data) {
      for (const v of row) {
        if (Number.isFinite(v)) {
          if (v < minV) minV = v;
          if (v > maxV) maxV = v;
        }
      }
    }
    const range: [number, number] =
      spec.range ?? [Math.round(Number.isFinite(minV) ? minV : 0), Math.round(Number.isFinite(maxV) ? maxV : 1000)];
    return { data: spec.data, range };
  }

  const [rMin, rMax] = spec.range ?? [0, 1600];
  const rSpan = Math.max(1, rMax - rMin);

  if (spec.sample) {
    const data: number[][] = [];
    let minV = Infinity;
    let maxV = -Infinity;
    for (let row = 0; row < sampleSize; row++) {
      const nz = (row / (sampleSize - 1)) * 2 - 1;
      const line: number[] = [];
      for (let col = 0; col < sampleSize; col++) {
        const nx = (col / (sampleSize - 1)) * 2 - 1;
        const v = spec.sample(nx, nz);
        const safe = Number.isFinite(v) ? v : rMin;
        if (safe < minV) minV = safe;
        if (safe > maxV) maxV = safe;
        line.push(safe);
      }
      data.push(line);
    }
    const range: [number, number] = spec.range ?? [Math.round(minV), Math.round(maxV || rMax)];
    return { data, range };
  }

  const seed = Math.round(spec.seed ?? 1);
  const roughness = Math.max(0, Math.min(1, spec.roughness ?? 0.48));
  const octaves = Math.max(1, Math.min(6, Math.round(spec.octaves ?? 5)));
  const features = spec.features ?? [];
  const hasFeatures = features.length > 0;

  const data: number[][] = [];
  let minV = Infinity;
  let maxV = -Infinity;

  for (let row = 0; row < sampleSize; row++) {
    const nz = (row / (sampleSize - 1)) * 2 - 1;
    const line: number[] = [];
    for (let col = 0; col < sampleSize; col++) {
      const nx = (col / (sampleSize - 1)) * 2 - 1;

      // Domain-warped coordinates so ridges & gullies snake like tectonic mountain ranges
      const wx = (fbm2D(nx * 1.9 + 3.1, nz * 1.9 - 1.7, seed + 17, 3) - 0.5) * 0.42;
      const wz = (fbm2D(nx * 1.9 - 2.4, nz * 1.9 + 4.3, seed + 41, 3) - 0.5) * 0.42;
      const ridgeNoise = ridgedFbm2D((nx + wx) * 2.15, (nz + wz) * 2.15, seed, octaves);
      const broadNoise = fbm2D((nx + wx * 0.5) * 1.3, (nz + wz * 0.5) * 1.3, seed + 97, 3);

      // Base tectonic relief (stronger when no explicit landforms are listed, subtle tectonic detail when landforms drive the silhouette)
      let normH = hasFeatures
        ? (0.14 + ridgeNoise * 0.46 + broadNoise * 0.16) * (0.35 + roughness * 0.9)
        : ridgeNoise * (0.55 + roughness * 0.45) + broadNoise * 0.25;

      // Compose declarative landforms (calderas, mountain spines, peaks, basins, plateaus)
      for (let i = 0; i < features.length; i++) {
        const f = features[i];
        const dx = nx - f.x;
        const dz = nz - f.z;
        const rad = Math.max(0.05, f.radius ?? 0.35);
        const hNorm = Math.abs(f.height) <= 1.5 ? f.height : f.height / rSpan;
        // Gentle organic contour wobble around feature footprints
        const edgeJitter = 1 + (broadNoise - 0.5) * 0.24 * roughness;

        if (f.kind === "caldera") {
          const r = Math.hypot(dx, dz) / (rad * edgeJitter);
          const rimW = Math.max(0.12, Math.min(0.75, f.rim ?? 0.32));
          const rimRing = Math.exp(-Math.pow((r - 1.0) / rimW, 2));
          const innerBowl = Math.exp(-Math.pow(r / 0.62, 2.4));
          const outerApron = Math.exp(-Math.pow(Math.max(0, r - 1.0) / 0.95, 1.5)) * 0.42;
          normH += hNorm * (rimRing * 0.95 + outerApron - innerBowl * 0.52);
        } else if (f.kind === "ridge") {
          const radAng = (f.angle ?? 0) * DEG;
          const ca = Math.cos(radAng);
          const sa = Math.sin(radAng);
          const lx = dx * ca + dz * sa;
          const lz = -dx * sa + dz * ca;
          const aspect = Math.max(1.2, f.aspect ?? 2.8);
          const along = lx / (rad * aspect);
          const perp = lz / (rad * 0.48 * edgeJitter);
          const spine = Math.exp(-Math.pow(Math.abs(perp), 1.25)) * Math.exp(-along * along * 1.15);
          normH += hNorm * spine * (0.78 + 0.36 * ridgeNoise);
        } else if (f.kind === "peak") {
          const r = Math.hypot(dx, dz) / (rad * edgeJitter);
          const cone = Math.exp(-Math.pow(r, 1.35));
          normH += hNorm * cone * (0.82 + 0.3 * ridgeNoise);
        } else if (f.kind === "basin") {
          const r = Math.hypot(dx, dz) / (rad * edgeJitter);
          normH -= Math.abs(hNorm) * Math.exp(-Math.pow(r, 2.1));
        } else {
          // plateau
          const r = Math.hypot(dx, dz) / (rad * edgeJitter);
          const t = Math.max(0, Math.min(1, (r - 0.62) / 0.38));
          const mesa = 1 - t * t * (3 - 2 * t);
          normH += hNorm * mesa;
        }
      }

      const rawVal = normH;
      if (rawVal < minV) minV = rawVal;
      if (rawVal > maxV) maxV = rawVal;
      line.push(rawVal);
    }
    data.push(line);
  }

  // Smoothly map generated raw range [minV..maxV] into [rMin..rMax] so peaks never flat-clip!
  const rawSpan = Math.max(1e-4, maxV - minV);
  for (let row = 0; row < sampleSize; row++) {
    const line = data[row];
    for (let col = 0; col < sampleSize; col++) {
      line[col] = rMin + ((line[col] - minV) / rawSpan) * rSpan;
    }
  }

  return { data, range: [rMin, rMax] };
}

function resolveSyncSurface(s: TopoSurface, explicitRange?: [number, number]): ResolvedSurface {
  if (s === "flat") {
    return { normAt: () => 0, valueAt: () => 0, range: explicitRange ?? [0, 500], isFlat: true, aspect: 1 };
  }
  if (isTilesSurface(s)) {
    const layout = normalizeTileLayout(s);
    const hasAsync = layout.some((row) => row.some((t) => tileSourceIsAsync(t)));
    if (!hasAsync && layout.length > 0) {
      const maxDim = Math.max(1, layout.length, layout[0]?.length ?? 1);
      const perTileRes = Math.max(24, Math.min(128, Math.round(s.tileResolution ?? Math.floor(320 / maxDim))));
      const grids = layout.map((row) =>
        row.map((tile): number[][] | null => {
          if (!tile) return null;
          if (isCustomSurface(tile)) return generateCustomElevation(tile, perTileRes).data;
          if (Array.isArray(tile)) return tile;
          if (isGridSurface(tile)) return tile.data;
          if (typeof tile === "function") return generateCustomElevation({ type: "custom", sample: tile }, perTileRes).data;
          return null;
        }),
      );
      const stitched = combineElevationTiles(grids, {
        range: explicitRange ?? s.range,
        tileResolution: s.tileResolution,
        seamBlend: s.seamBlend,
      });
      return buildGridSurface(stitched.data, explicitRange ?? stitched.range, 1e-4, stitched.aspect);
    }
    return { normAt: () => 0, valueAt: () => 0, range: explicitRange ?? s.range ?? [0, 1000], isFlat: true, aspect: 1 };
  }
  if (isCustomSurface(s)) {
    const gen = generateCustomElevation(s, 128);
    return buildGridSurface(gen.data, explicitRange ?? gen.range, 15, 1);
  }
  if (typeof s === "function") return buildFnSurface(s, explicitRange);
  if (Array.isArray(s)) return buildGridSurface(s, explicitRange, 1e-4);
  if (isGridSurface(s)) return buildGridSurface(s.data, explicitRange ?? s.range, 1e-4);
  return { normAt: () => 0, valueAt: () => 0, range: explicitRange ?? [0, 1000], isFlat: true, aspect: 1 };
}

interface NormalizedSpike {
  wx: number;
  wz: number;
  amplitude: number;
  radiusWorld: number;
  sharpness: number;
  harmonics: number;
  gauge: boolean;
  label?: string;
  tone: TopoTone;
}

// Mirrors the exact Evangelion sharp cusp GLSL spike formula so markers & clearance match 1:1
function evalSpikesAt(wx: number, wz: number, spikes: NormalizedSpike[], blend = 1) {
  if (blend <= 0.0001) return 0;
  let total = 0;
  for (let i = 0; i < spikes.length; i++) {
    const sp = spikes[i];
    const amp = sp.amplitude * blend;
    if (amp <= 0.0001) continue;
    const sig = Math.max(0.12, sp.radiusWorld);
    const sharp = Math.max(0.45, Math.min(1.4, sp.sharpness));
    const dx = wx - sp.wx;
    const dz = wz - sp.wz;
    const rMain = Math.hypot(dx * 2.25, dz * 1.15);
    let h = Math.exp(-Math.pow(rMain / (sig * 0.22), sharp));
    h += 0.12 * Math.exp(-Math.hypot(dx, dz) / (sig * 0.78));
    if (sp.harmonics > 0.5) {
      const r1 = Math.hypot((dx + sig * 0.34) * 2.25, (dz - sig * 0.24) * 1.35);
      const r2 = Math.hypot((dx - sig * 0.3) * 2.25, (dz - sig * 0.14) * 1.35);
      const r3 = Math.hypot((dx + sig * 0.18) * 2.15, (dz + sig * 0.26) * 1.35);
      const r4 = Math.hypot((dx - sig * 0.46) * 2.1, (dz + sig * 0.12) * 1.35);
      h += 0.54 * Math.exp(-Math.pow(r1 / (sig * 0.15), sharp));
      h += 0.44 * Math.exp(-Math.pow(r2 / (sig * 0.14), sharp));
      h += 0.34 * Math.exp(-Math.pow(r3 / (sig * 0.14), sharp));
      h += 0.22 * Math.exp(-Math.pow(r4 / (sig * 0.13), sharp));
    }
    total += amp * h;
  }
  return total;
}

/**
 * Evangelion 24fps eruption curve (from https://i.imgur.com/Y9WPYt1.mp4):
 * - 0..45ms: brief crisp 14% precursor twitch
 * - 45..135ms: rapid snap-up to 94%
 * - 135..195ms: hard lock to 100% (stays dead-still, zero rubber bounce)
 */
function spikeEruptionCurve(elapsedSec: number): number {
  if (elapsedSec <= 0) return 0;
  if (elapsedSec < 0.045) return 0.14 * (elapsedSec / 0.045);
  if (elapsedSec < 0.135) {
    const t = (elapsedSec - 0.045) / 0.09;
    return 0.14 + 0.8 * (1 - (1 - t) * (1 - t));
  }
  if (elapsedSec < 0.195) {
    const t = (elapsedSec - 0.135) / 0.06;
    return 0.94 + 0.06 * t;
  }
  return 1;
}

// ---------------------------------------------------------------------------
// Theme skins (unified cartographic & zone palette across all 3 themes)
// ---------------------------------------------------------------------------
interface TopoCartoSkin {
  bedDark: string;
  bedMid: string;
  bedBright: string;
  lineMicro: string;
  linePrimary: string;
  lineIndex: string;
  lineVein: string;
  glow: string;
  regTick: string;
  grainTint: [number, number, number];
  /** [veinWeight, glowWeight, grainAmp, pad] */
  params: [number, number, number, number];
}

interface TopoSkin {
  bg: string;
  floorTint: string;
  lineLow: string;
  lineHigh: string;
  lineMajor: string;
  gridMajor: string;
  gridTick: string;
  frame: string;
  heatLow: string;
  heatMid: string;
  heatHigh: string;
  stackGrid: string;
  carto: TopoCartoSkin;
  tones: Record<TopoTone, string>;
}

/** Parse #rrggbb directly into [0..1] display-referred RGB (bypassing THREE.Color SRGBToLinear for direct ShaderMaterial output). */
function setSrgbVec3(target: THREE.Vector3, hex: string): THREE.Vector3 {
  const n = Number.parseInt(hex.slice(1), 16);
  return target.set(((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255);
}

const TOPO_SKIN: Record<EvaTheme, TopoSkin> = {
  original: {
    bg: "#020503",
    floorTint: "#0b2814",
    lineLow: "#29d960",
    lineHigh: "#8cffb3",
    lineMajor: "#62ff96",
    gridMajor: "#238044",
    gridTick: "#a8ffc5",
    frame: "#3be072",
    heatLow: "#421104",
    heatMid: "#d95614",
    heatHigh: "#ffb648",
    stackGrid: "#e8ca82",
    carto: {
      bedDark: "#020b04",
      bedMid: "#083b17",
      bedBright: "#24b84d",
      lineMicro: "#1aad47",
      linePrimary: "#38f070",
      lineIndex: "#8affad",
      lineVein: "#9effb8",
      glow: "#1f6b33",
      regTick: "#e0ffea",
      grainTint: [0.35, 1.0, 0.45],
      params: [1.0, 1.0, 0.05, 0.0],
    },
    tones: {
      red: "#ff2d20",
      blue: "#1da8ff",
      yellow: "#ffd028",
      amber: "#f08724",
      mint: "#52ff8e",
    },
  },
  modern: {
    bg: "#121215",
    floorTint: "#141d36",
    lineLow: "#3a66cc",
    lineHigh: "#6da0ff",
    lineMajor: "#5e92ff",
    gridMajor: "#2e4680",
    gridTick: "#d5b465",
    frame: "#4b6cb8",
    heatLow: "#291810",
    heatMid: "#a85624",
    heatHigh: "#e3be68",
    stackGrid: "#c7b17b",
    carto: {
      bedDark: "#070a14",
      bedMid: "#0d1834",
      bedBright: "#182f6b",
      lineMicro: "#21418f",
      linePrimary: "#3162db",
      lineIndex: "#5e92ff",
      lineVein: "#294fb0",
      glow: "#183a94",
      regTick: "#d5b465",
      grainTint: [0.35, 0.58, 1.0],
      params: [0.68, 0.38, 0.02, 0.0],
    },
    tones: {
      red: "#e84125",
      blue: "#4f7bf5",
      yellow: "#e8c44a",
      amber: "#d5b465",
      mint: "#74c9a0",
    },
  },
  mono: {
    bg: "#121212",
    floorTint: "#1e1e1e",
    lineLow: "#7c7c7c",
    lineHigh: "#f4f4f5",
    lineMajor: "#d4d4d4",
    gridMajor: "#636363",
    gridTick: "#e5e5e5",
    frame: "#737373",
    heatLow: "#1e1e1e",
    heatMid: "#666666",
    heatHigh: "#ececec",
    stackGrid: "#bcbcbc",
    carto: {
      bedDark: "#0b0b0c",
      bedMid: "#1e1e20",
      bedBright: "#4e4e52",
      lineMicro: "#59595e",
      linePrimary: "#b4b4b8",
      lineIndex: "#f4f4f6",
      lineVein: "#cfcfd4",
      glow: "#38383c",
      regTick: "#e5e5e5",
      grainTint: [1.0, 1.0, 1.0],
      params: [0.72, 0.42, 0.024, 0.0],
    },
    tones: {
      red: "#ffffff",
      blue: "#b8b8b8",
      yellow: "#dcdcdc",
      amber: "#cccccc",
      mint: "#a3a3a3",
    },
  },
};

const VIEW_ANGLES: Record<TopoViewPreset, { pitch: number; dist: number; targetY: number }> = {
  "3d": { pitch: 38, dist: 6.4, targetY: 0.25 },
  top: { pitch: 88.5, dist: 6.2, targetY: 0.0 },
  low: { pitch: 22, dist: 5.6, targetY: 0.35 },
  stack: { pitch: 24, dist: 11.4, targetY: 1.75 },
};

// ---------------------------------------------------------------------------
// GLSL Shaders
// ---------------------------------------------------------------------------
const SURFACE_VERT = /* glsl */ `
  attribute float aNormH;
  varying vec3 vWorldPos;
  varying float vNormH;
  varying float vSpikeH;

  uniform float uReliefScale;
  uniform int uSpikeCount;
  uniform vec4 uSpikePos[${MAX_SPIKES}];    // x, z, amplitude, radiusWorld
  uniform vec4 uSpikeParams[${MAX_SPIKES}]; // sharpness, harmonics, pad, pad
  uniform float uSpikeBlend;

  void main() {
    vec3 pos = position;
    float baseY = aNormH * uReliefScale;

    float spikeY = 0.0;
    if (uSpikeBlend > 0.0005) {
      for (int i = 0; i < ${MAX_SPIKES}; i++) {
        if (i >= uSpikeCount) break;
        vec2 sc = uSpikePos[i].xy;
        float amp = uSpikePos[i].z * uSpikeBlend;
        float sig = max(0.12, uSpikePos[i].w);
        float sharp = clamp(uSpikeParams[i].x, 0.45, 1.4);
        float harm = uSpikeParams[i].y;

        vec2 d = pos.xz - sc;
        float rMain = length(vec2(d.x * 2.25, d.y * 1.15));
        float h = exp(-pow(rMain / (sig * 0.22), sharp));
        h += 0.12 * exp(-length(d) / (sig * 0.78));

        if (harm > 0.5) {
          float r1 = length(vec2((d.x + sig * 0.34) * 2.25, (d.y - sig * 0.24) * 1.35));
          float r2 = length(vec2((d.x - sig * 0.30) * 2.25, (d.y - sig * 0.14) * 1.35));
          float r3 = length(vec2((d.x + sig * 0.18) * 2.15, (d.y + sig * 0.26) * 1.35));
          float r4 = length(vec2((d.x - sig * 0.46) * 2.10, (d.y + sig * 0.12) * 1.35));
          h += 0.54 * exp(-pow(r1 / (sig * 0.15), sharp));
          h += 0.44 * exp(-pow(r2 / (sig * 0.14), sharp));
          h += 0.34 * exp(-pow(r3 / (sig * 0.14), sharp));
          h += 0.22 * exp(-pow(r4 / (sig * 0.13), sharp));
        }
        spikeY += amp * h;
      }
    }

    pos.y = baseY + spikeY;
    vNormH = aNormH;
    vSpikeH = spikeY;
    vec4 wp = modelMatrix * vec4(pos, 1.0);
    vWorldPos = wp.xyz;
    gl_Position = projectionMatrix * viewMatrix * wp;
  }
`;

const SURFACE_FRAG = /* glsl */ `
  precision highp float;

  varying vec3 vWorldPos;
  varying float vNormH;
  varying float vSpikeH;

  uniform vec3 uBg;
  uniform vec3 uFloorTint;
  uniform vec3 uLineLow;
  uniform vec3 uGridMajor;
  uniform vec3 uGridTick;
  uniform vec3 uFrame;
  // Unified theme-driven cartographic contour palette (display-referred RGB)
  uniform vec3 uBedDark;
  uniform vec3 uBedMid;
  uniform vec3 uBedBright;
  uniform vec3 uLineMicro;
  uniform vec3 uLinePrimary;
  uniform vec3 uLineIndex;
  uniform vec3 uLineVein;
  uniform vec3 uGlow;
  uniform vec3 uRegTick;
  uniform vec3 uGrainTint;
  uniform vec4 uCartoParams; // x = veinWeight, y = glowWeight, z = grainAmp, w = pad
  uniform float uContourLevels;
  uniform float uWaterLevel; // normalized [0..1] cutoff, or -1.0 when disabled
  uniform float uIsFlat;
  uniform float uShowFrame;
  uniform float uAlpha;
  uniform vec2 uPlaneHalf;   // real undistorted world-space half-dimensions (halfW, halfD)

  // Unified GPU SDF zones (up to 8 arbitrary custom polygons, concave/convex, circles or radials)
  uniform int uZoneCount;
  uniform sampler2D uZoneSdfA;              // zones 0..3 signed distances in normalized [-1..1] plane units
  uniform sampler2D uZoneSdfB;              // zones 4..7 signed distances in normalized [-1..1] plane units
  uniform vec4 uZoneStyle[${MAX_ZONES}];    // r, g, b, opacity
  uniform float uZoneContour[${MAX_ZONES}]; // 1.0 = contour-aware, 0.0 = strict geometric

  float hash21(vec2 p) {
    p = fract(p * vec2(123.34, 456.21));
    p += dot(p, p + 45.32);
    return fract(p.x * p.y);
  }

  float vnoise(vec2 p) {
    vec2 i = floor(p);
    vec2 f = fract(p);
    vec2 u = f * f * (3.0 - 2.0 * f);
    return mix(
      mix(hash21(i), hash21(i + vec2(1.0, 0.0)), u.x),
      mix(hash21(i + vec2(0.0, 1.0)), hash21(i + vec2(1.0, 1.0)), u.x),
      u.y
    );
  }

  float fbmGsi(vec2 p) {
    float v = 0.0;
    float a = 0.5;
    for (int i = 0; i < 3; i++) {
      v += a * vnoise(p);
      p = p * 2.07 + vec2(13.7, -7.3);
      a *= 0.5;
    }
    return v;
  }

  float sampleZoneSd(int idx, vec2 uv) {
    vec4 s = idx < 4 ? texture2D(uZoneSdfA, uv) : texture2D(uZoneSdfB, uv);
    int ch = idx < 4 ? idx : idx - 4;
    if (ch == 0) return s.r;
    if (ch == 1) return s.g;
    if (ch == 2) return s.b;
    return s.a;
  }

  void main() {
    float rawH = vNormH + vSpikeH * 0.42;
    float effH = clamp(rawH, 0.0, 1.25);
    // Normalized [0..1] surface UV across the real undistorted terrain slab
    vec2 sectorUv = vWorldPos.xz / (uPlaneHalf * 2.0) + 0.5;

    vec3 dpdx = dFdx(vWorldPos);
    vec3 dpdy = dFdy(vWorldPos);
    vec3 n = normalize(cross(dpdx, dpdy));
    float slope = clamp(1.0 - abs(n.y), 0.0, 1.0);
    float light = clamp(dot(n, normalize(vec3(0.32, 0.9, 0.28))), 0.0, 1.0);

    // Optional water / basin black cutout with razor-sharp gradient-guarded coastline contour
    float waterMask = 0.0;
    float shoreLine = 0.0;
    if (uWaterLevel >= 0.0 && uIsFlat < 0.5) {
      float coastWobble = (fbmGsi(vWorldPos.xz * 2.2) - 0.5) * 0.012;
      float wDepth = uWaterLevel - (rawH + coastWobble);
      float rawWf = fwidth(wDepth);
      float wf = max(rawWf, 0.00015);
      waterMask = smoothstep(-wf * 0.6, wf * 0.8, wDepth);
      float shoreGuard = smoothstep(0.00025, 0.0018, rawWf);
      shoreLine = (1.0 - smoothstep(0.0, wf * 1.45, abs(wDepth))) * shoreGuard;
    }

    // 1. Base surface tint
    vec3 col = mix(uBg, uFloorTint, 0.36 + 0.34 * light + 0.22 * clamp(effH, 0.0, 1.0));

    // 2. Topographic contours (or flat datum architectural grid when uIsFlat >= 0.5)
    if (uIsFlat < 0.5) {
      // === UNIFIED MULTI-TIER GSI CARTOGRAPHIC CONTOUR ENGINE ===
      // Every layer (micro-contours, index contours, cartographic veins, density glow) scales with uContourLevels (STEP)
      float stepDensity = clamp((uContourLevels - 8.0) / 36.0, 0.0, 1.0);
      float trueElevGrad = fwidth(rawH);
      float slopeGuard = smoothstep(0.00015, 0.0014, trueElevGrad);
      float wobbleScale = clamp(0.42 / max(6.0, uContourLevels), 0.007, 0.022);
      float nWarp = fbmGsi(vWorldPos.xz * mix(2.0, 4.2, stepDensity));
      float nFine = vnoise(vWorldPos.xz * mix(7.0, 14.0, stepDensity));
      float gsiH = rawH + ((nWarp - 0.5) * wobbleScale + (nFine - 0.5) * wobbleScale * 0.25) * slopeGuard;

      // Tier 1: Sub-interval micro-contours (tracks uContourLevels 3x, density-weighted by stepDensity)
      float microBand = gsiH * (uContourLevels * 3.0);
      float rawMicroF = fwidth(microBand);
      float microGuard = smoothstep(0.0014, 0.009, rawMicroF) * slopeGuard;
      float microDist = abs(fract(microBand - 0.5) - 0.5) / max(rawMicroF, 0.0005);
      float microLine = (1.0 - min(microDist / 1.02, 1.0)) * microGuard;

      // Tier 2: Primary step-interval index contours
      float hBand = gsiH * uContourLevels;
      float rawCF = fwidth(hBand);
      float cGuard = smoothstep(0.0008, 0.006, rawCF) * slopeGuard;
      float cDistLine = abs(fract(hBand - 0.5) - 0.5) / max(rawCF, 0.0005);
      float cLine = (1.0 - min(cDistLine / 1.18, 1.0)) * cGuard;

      // Tier 3: Bold major index contours
      float mBand = gsiH * (uContourLevels * 0.25);
      float rawMCF = fwidth(mBand);
      float mGuard = smoothstep(0.0004, 0.003, rawMCF) * slopeGuard;
      float mCDist = abs(fract(mBand - 0.5) - 0.5) / max(rawMCF, 0.0005);
      float mCLine = (1.0 - min(mCDist / 1.38, 1.0)) * mGuard;

      // Branching cartographic road/valley filaments — frequency & intensity scale smoothly with STEP
      float veinScale = mix(0.85, 2.75, stepDensity);
      float vField1 = fbmGsi(vWorldPos.xz * veinScale + vec2(rawH * 1.1, -rawH * 0.9));
      float vField2 = fbmGsi(vWorldPos.xz * (veinScale * 2.05) + vec2(-rawH * 0.8 + 4.3, rawH * 1.2 - 2.1));
      float vf1 = max(fwidth(vField1), 0.002);
      float vf2 = max(fwidth(vField2), 0.002);
      float vein1 = 1.0 - smoothstep(0.0, vf1 * 1.55, abs(vField1 - 0.5));
      float vein2 = (1.0 - smoothstep(0.0, vf2 * 1.3, abs(vField2 - 0.5))) * stepDensity * 0.72;
      float artery = clamp(vein1 + vein2, 0.0, 1.0) * uCartoParams.x;

      // Density-driven topographic bed — tight & quiet at coarse step, lush & luminous at fine step
      float lineDensity = clamp(
        rawCF * 1.75 + slope * mix(0.16, 0.54, stepDensity) + artery * mix(0.06, 0.28, stepDensity),
        0.0,
        1.0
      );
      col = mix(uBedDark, uBedMid, mix(0.14, 0.32, stepDensity) + mix(0.48, 0.68, stepDensity) * lineDensity);
      col = mix(col, uBedBright, smoothstep(0.58, 1.0, lineDensity) * mix(0.14, 0.40, stepDensity));

      // Crisp 3-tier contours + step-responsive branching cartographic veins + active spike phosphor surge
      float spikeHot = smoothstep(0.12, 1.35, vSpikeH);
      vec3 primaryCol = mix(uLinePrimary, uLineIndex * 1.24, spikeHot);
      vec3 indexCol = mix(uLineIndex, uLineIndex * 1.28 + vec3(0.08), spikeHot);
      col = mix(col, uLineMicro, microLine * mix(0.24, 0.78, stepDensity));
      col = mix(col, primaryCol, cLine * mix(0.90, 1.0, spikeHot));
      col = mix(col, indexCol, mCLine * mix(0.94, 1.0, spikeHot));
      col = mix(col, uLineVein, artery * mix(0.20, 0.78, stepDensity));

      // Tight local optical glow scaled by stepDensity, crowding, active spike energy & theme glow weight
      float hotSpot = clamp((microLine * 0.38 + cLine * 0.55 + artery * 0.50) * lineDensity, 0.0, 1.0);
      col += uGlow * hotSpot * mix(0.16, 0.46, stepDensity) * uCartoParams.y;
      col += (uLinePrimary * 0.42 + uGlow * 0.65) * spikeHot * (0.18 + 0.58 * max(cLine, mCLine)) * uCartoParams.y;

      // Subtle film grain & sparse optical registration ticks
      float grain = (hash21(floor(gl_FragCoord.xy)) - 0.5) * uCartoParams.z;
      col += uGrainTint * grain;

      // Optical '+' registration ticks strictly on the flat y=0 datum plane below the contours (never lifted onto peaks/slopes)
      vec3 rayDir = vWorldPos - cameraPosition;
      if (cameraPosition.y > 0.01 && rayDir.y < -0.001) {
        float tPlane = -cameraPosition.y / rayDir.y;
        vec2 flatXZ = cameraPosition.xz + rayDir.xz * tPlane;
        float insideFlat = step(abs(flatXZ.x), uPlaneHalf.x) * step(abs(flatXZ.y), uPlaneHalf.y);
        vec2 flatUv = flatXZ / (uPlaneHalf * 2.0) + 0.5;
        vec2 regCoord = flatUv * 4.0;
        vec2 regF = max(fwidth(regCoord), vec2(0.0006));
        vec2 regD = abs(fract(regCoord - 0.5) - 0.5) / regF;
        vec2 regFrac = abs(fract(regCoord - 0.5) - 0.5);
        float regTick = max(
          (1.0 - min(regD.y / 0.95, 1.0)) * step(regFrac.x, 0.024),
          (1.0 - min(regD.x / 0.95, 1.0)) * step(regFrac.y, 0.024)
        );
        // Strictly reveal on the flat lowlands below the mountain; occluded cleanly by elevated terrain & contour lines
        float flatSurfaceMask = (1.0 - smoothstep(0.07, 0.22, rawH)) * (1.0 - smoothstep(0.12, 0.30, slope));
        float underLines = 1.0 - clamp(max(cLine, mCLine) * 1.15, 0.0, 1.0);
        col = mix(col, uRegTick, regTick * insideFlat * flatSurfaceMask * underLines * 0.48);
      }
    } else {
      // Flat datum plane: crisp architectural grid + spike contours if erupting
      vec2 mCoord = sectorUv * 8.0;
      vec2 mF = max(fwidth(mCoord), vec2(0.0005));
      vec2 mDist = abs(fract(mCoord - 0.5) - 0.5) / mF;
      float majorGrid = 1.0 - min(min(mDist.x, mDist.y), 1.0);
      vec2 mFrac = abs(fract(mCoord - 0.5) - 0.5);
      float crossH = (1.0 - min(mDist.y / 0.95, 1.0)) * step(mFrac.x, 0.036);
      float crossV = (1.0 - min(mDist.x / 0.95, 1.0)) * step(mFrac.y, 0.036);
      float majorTick = max(crossH, crossV);

      vec2 fineC = sectorUv * 32.0;
      vec2 fineF = max(fwidth(fineC), vec2(0.0005));
      vec2 fineD = abs(fract(fineC - 0.5) - 0.5) / fineF;
      float fineGrid = 1.0 - min(min(fineD.x, fineD.y), 1.0);

      col = mix(col, uGridMajor, fineGrid * 0.42);
      col = mix(col, uLineLow, majorGrid * 0.65);
      col = mix(col, uGridTick, majorTick * 0.64);

      if (vSpikeH > 0.01) {
        float hBand = rawH * uContourLevels;
        float rawCF = fwidth(hBand);
        float cLine = (1.0 - min(abs(fract(hBand - 0.5) - 0.5) / max(rawCF, 0.0005) / 1.15, 1.0))
          * smoothstep(0.0008, 0.006, rawCF);
        col = mix(col, uLinePrimary, cLine * 0.9);
      }
    }

    // Apply dead-black water cutout + glowing shoreline contour
    if (waterMask > 0.01) {
      col = mix(col, uBg, waterMask);
    }
    if (shoreLine > 0.01 && uWaterLevel >= 0.0) {
      vec3 shoreCol = mix(uLineIndex, vec3(1.0), 0.18);
      col = mix(col, shoreCol, shoreLine * 0.92);
    }

    // 3. Unified GPU-SDF luminous zone pass (custom polygons, contour-aware edges, glowing overlaps & bold borders)
    if (uZoneCount > 0) {
      vec2 zoneUv = clamp(sectorUv, 0.0, 1.0);
      float mapLuma = clamp(
        mix(dot(col, vec3(0.2126, 0.7152, 0.0722)), max(col.r, max(col.g, col.b)), 0.48),
        0.0,
        1.15
      );
      vec3 gelScreen = vec3(0.0);
      float gelCoverage = 0.0;
      float overlapCount = 0.0;
      vec3 zoneBorderAccum = vec3(0.0);
      float zoneBorderMask = 0.0;

      for (int i = 0; i < ${MAX_ZONES}; i++) {
        if (i >= uZoneCount) break;
        vec3 zCol = uZoneStyle[i].rgb;
        float zOp = uZoneStyle[i].a;
        float cAware = uZoneContour[i] * (1.0 - uIsFlat);

        float sd = sampleZoneSd(i, zoneUv);
        float cSd = sd - (rawH - 0.46) * 0.042 * cAware;
        float sf = max(fwidth(cSd), 0.0014);

        float fillMask = 1.0 - smoothstep(-sf * 0.85, sf * 0.85, cSd);
        float borderLine = 1.0 - smoothstep(1.9, 3.1, abs(cSd) / sf);
        float innerRim = fillMask * smoothstep(-0.085, 0.0, cSd);

        if (fillMask > 0.01) {
          // Topographic contours shine brightly through the zone in a luminous tint of the zone hue
          vec3 litLines = mix(zCol, vec3(0.92, 0.97, 1.0), 0.44) * mapLuma;
          float baseWash = mix(0.14, 0.24, uIsFlat);
          vec3 gelWash = zCol * (baseWash + 0.26 * innerRim + 0.14 * light) * clamp(zOp * 1.4, 0.25, 0.85);
          vec3 zContrib = clamp(gelWash + litLines * (0.68 + 0.24 * innerRim), 0.0, 1.0) * fillMask;
          // Screen-style accumulation so overlapping zones glow brighter instead of turning muddy
          gelScreen = 1.0 - (1.0 - gelScreen) * (1.0 - zContrib);
          gelCoverage = max(gelCoverage, fillMask);
          overlapCount += fillMask;
        }

        float borderStr = borderLine * 0.96;
        if (borderStr > 0.01) {
          zoneBorderAccum = zoneBorderMask > 0.01
            ? mix(zoneBorderAccum, zCol * 1.22, borderStr)
            : zCol * 1.22;
          zoneBorderMask = max(zoneBorderMask, borderStr);
        }
      }

      if (gelCoverage > 0.01) {
        float overlapBoost = smoothstep(1.05, 1.85, overlapCount) * 0.20;
        col = mix(col, gelScreen + vec3(overlapBoost) * gelScreen, gelCoverage * 0.88);
      }

      if (zoneBorderMask > 0.01) {
        col = mix(col, min(zoneBorderAccum, vec3(1.18)), zoneBorderMask * 0.96);
      }
    }

    // 4. Optional architectural perimeter frame + edge scale notches
    if (uShowFrame > 0.5) {
      vec2 edgeD = min(sectorUv, 1.0 - sectorUv);
      float minEdge = min(edgeD.x, edgeD.y);
      float ef = max(fwidth(minEdge), 0.0005);
      float rim = 1.0 - smoothstep(0.0, ef * 1.65, minEdge);
      col = mix(col, uFrame, rim * 0.92);

      vec2 tickC = sectorUv * 40.0;
      vec2 tickF = max(fwidth(tickC), vec2(0.0005));
      vec2 tickD = abs(fract(tickC - 0.5) - 0.5) / tickF;
      float tickX = 1.0 - min(tickD.x, 1.0);
      float tickY = 1.0 - min(tickD.y, 1.0);
      float onTB = 1.0 - smoothstep(0.016, 0.02, edgeD.y);
      float onLR = 1.0 - smoothstep(0.016, 0.02, edgeD.x);
      float edgeNotch = max(tickX * onTB, tickY * onLR);
      col = mix(col, uGridTick, edgeNotch * 0.65);
    }

    gl_FragColor = vec4(col, uAlpha);
  }
`;

// Stacked Layer Shader
const LAYER_VERT = /* glsl */ `
  attribute float aNormH;
  varying vec2 vUv;
  varying float vNormH;
  varying vec3 vLocalPos;

  void main() {
    vUv = uv;
    vNormH = aNormH;
    vLocalPos = position;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`;

const LAYER_FRAG = /* glsl */ `
  precision highp float;

  varying vec2 vUv;
  varying float vNormH;
  varying vec3 vLocalPos;

  uniform int uLayerKind; // 0 = heatmap, 1 = grid, 2 = contours
  uniform vec3 uColLow;
  uniform vec3 uColMid;
  uniform vec3 uColHigh;
  uniform float uDensity;
  uniform float uOpacity;

  void main() {
    vec2 edgeD = min(vUv, 1.0 - vUv);
    float minEdge = min(edgeD.x, edgeD.y);
    float ef = max(fwidth(minEdge), 0.0005);
    float border = 1.0 - smoothstep(0.0, ef * 1.8, minEdge);

    if (uLayerKind == 0) {
      float h = clamp(vNormH, 0.0, 1.0);
      vec3 c = mix(uColLow, uColMid, smoothstep(0.05, 0.52, h));
      c = mix(c, uColHigh, smoothstep(0.48, 0.96, h));

      float bands = h * uDensity;
      float bf = max(fwidth(bands), 0.001);
      float bDist = abs(fract(bands - 0.5) - 0.5) / bf;
      float bLine = 1.0 - min(bDist / 1.2, 1.0);
      c = mix(c, uColHigh * 1.15, bLine * 0.52);
      c = mix(c, uColHigh, border * 0.85);

      float alpha = clamp((0.36 + 0.56 * h + bLine * 0.25 + border * 0.5) * uOpacity, 0.0, 0.94);
      gl_FragColor = vec4(c, alpha);
      return;
    }

    if (uLayerKind == 1) {
      vec2 gCoord = vUv * uDensity;
      vec2 gF = max(fwidth(gCoord), vec2(0.0006));
      vec2 gDist = abs(fract(gCoord - 0.5) - 0.5) / gF;
      float line = 1.0 - min(min(gDist.x, gDist.y), 1.0);

      vec2 mFrac = abs(fract(gCoord - 0.5) - 0.5);
      float crossH = (1.0 - min(gDist.y / 1.05, 1.0)) * step(mFrac.x, 0.048);
      float crossV = (1.0 - min(gDist.x / 1.05, 1.0)) * step(mFrac.y, 0.048);
      float tick = max(crossH, crossV);

      float mask = clamp(line * 0.72 + tick * 0.85 + border * 0.95, 0.0, 1.0);
      float plate = 0.045;
      float alpha = clamp((plate + mask) * uOpacity, 0.0, 0.95);
      if (alpha < 0.01) discard;
      vec3 c = mix(uColMid, uColHigh, clamp(tick + border, 0.0, 1.0));
      gl_FragColor = vec4(c, alpha);
      return;
    }

    float h = clamp(vNormH, 0.0, 1.0);
    float bands = h * uDensity;
    float bf = max(fwidth(bands), 0.001);
    float bDist = abs(fract(bands - 0.5) - 0.5) / bf;
    float bLine = 1.0 - min(bDist / 1.25, 1.0);
    float mask = clamp(bLine * 0.88 + border * 0.78, 0.0, 1.0);
    float alpha = clamp((0.05 + mask) * uOpacity, 0.0, 0.92);
    if (alpha < 0.01) discard;
    gl_FragColor = vec4(mix(uColMid, uColHigh, h), alpha);
  }
`;

// ---------------------------------------------------------------------------
// Geometry & formatting helpers
// ---------------------------------------------------------------------------
function formatLatLng(lat: number, lng: number) {
  const ns = lat >= 0 ? "N" : "S";
  const ew = lng >= 0 ? "E" : "W";
  return `${Math.abs(lat).toFixed(2)}°${ns} ${Math.abs(lng).toFixed(2)}°${ew}`;
}

function buildMarkerGeometry(shape: TopoMarkerShape): {
  edges: THREE.BufferGeometry;
  core: THREE.BufferGeometry;
} {
  if (shape === "diamond") {
    const g = new THREE.OctahedronGeometry(0.22, 0);
    g.scale(0.82, 1.4, 0.82);
    return { edges: new THREE.EdgesGeometry(g), core: g };
  }
  if (shape === "ring") {
    const g = new THREE.TorusGeometry(0.22, 0.024, 6, 20);
    return { edges: new THREE.EdgesGeometry(g), core: g };
  }
  if (shape === "pin") {
    const g = new THREE.OctahedronGeometry(0.11, 0);
    return { edges: new THREE.EdgesGeometry(g), core: g };
  }
  const g = new THREE.OctahedronGeometry(0.28, 0);
  return { edges: new THREE.EdgesGeometry(g), core: g };
}

function buildFootprintReticle(radius: number, locked: boolean): THREE.BufferGeometry {
  const segs: number[] = [];
  const steps = 24;
  const addCircle = (r: number) => {
    for (let i = 0; i < steps; i++) {
      const a0 = (i / steps) * Math.PI * 2;
      const a1 = ((i + 1) / steps) * Math.PI * 2;
      segs.push(Math.cos(a0) * r, 0, Math.sin(a0) * r, Math.cos(a1) * r, 0, Math.sin(a1) * r);
    }
  };
  addCircle(radius);
  if (locked) addCircle(radius * 0.5);
  const arm = radius * 1.4;
  segs.push(-arm, 0, 0, arm, 0, 0, 0, 0, -arm, 0, 0, arm);
  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.Float32BufferAttribute(segs, 3));
  return geo;
}

/**
 * Builds the iconic vertical graduated red measurement gauge beside an active Evangelion spike
 * (observed in https://i.imgur.com/Y9WPYt1.mp4 at 3.3s–4.5s: spine + fine minor ticks + bold major bars + base chevron).
 */
function buildSpikeGaugeGeometry(x: number, z: number, yBot: number, yTop: number): THREE.BufferGeometry {
  const segs: number[] = [];
  const h = Math.max(0.5, yTop - yBot);
  // Main vertical spine
  segs.push(x, yBot, z, x, yTop, z);

  // Minor + major horizontal graduations extending to the right (+X) and subtle left notch
  const tickSteps = 20;
  for (let i = 0; i <= tickSteps; i++) {
    const y = yBot + (i / tickSteps) * h;
    const isMajor = i % 4 === 0;
    const rightLen = isMajor ? 0.24 : 0.095;
    const leftLen = isMajor ? 0.07 : 0;
    segs.push(x - leftLen, y, z, x + rightLen, y, z);
    if (isMajor) {
      // Double-thickness major bar for strong CRT presence
      segs.push(x, y + 0.018, z, x + rightLen, y + 0.018, z);
    }
  }

  // Base datum chevron / triangle marker
  segs.push(x - 0.09, yBot - 0.04, z, x + 0.14, yBot - 0.04, z);
  segs.push(x, yBot - 0.04, z, x + 0.14, yBot + 0.07, z);
  segs.push(x + 0.14, yBot - 0.04, z, x + 0.14, yBot + 0.07, z);

  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.Float32BufferAttribute(segs, 3));
  return geo;
}

interface ResolvedZone {
  key: string;
  label?: string;
  kind: TopoZoneShape;
  px: number;
  pz: number;
  rad: number;
  polyPts: [number, number][] | null;
  cornerRadius: number;
  sectors: number;
  contourAware: boolean;
  opacity: number;
  tone?: TopoTone;
  color?: string;
  seed: number;
}

/** Exact signed distance to any simple 2D polygon (concave or convex) in normalized [-1..1] plane space. */
function sdPolygon2D(px: number, pz: number, pts: [number, number][]): number {
  const n = pts.length;
  let minDistSq = Infinity;
  let inside = false;
  for (let i = 0, j = n - 1; i < n; j = i++) {
    const ax = pts[i][0];
    const az = pts[i][1];
    const bx = pts[j][0];
    const bz = pts[j][1];
    if ((az > pz) !== (bz > pz) && px < ((bx - ax) * (pz - az)) / (bz - az) + ax) {
      inside = !inside;
    }
    const ex = bx - ax;
    const ez = bz - az;
    const wx = px - ax;
    const wz = pz - az;
    const denom = ex * ex + ez * ez;
    const t = denom > 1e-10 ? Math.max(0, Math.min(1, (wx * ex + wz * ez) / denom)) : 0;
    const dx = wx - ex * t;
    const dz = wz - ez * t;
    const dSq = dx * dx + dz * dz;
    if (dSq < minDistSq) minDistSq = dSq;
  }
  const d = Math.sqrt(minDistSq);
  return inside ? -d : d;
}

/** Signed distance for a stepped serrated radial sector footprint in normalized [-1..1] plane space. */
function sdRadial2D(
  px: number,
  pz: number,
  cx: number,
  cz: number,
  rad: number,
  sectors: number,
  seed: number,
): number {
  const dx = px - cx;
  const dz = pz - cz;
  const dist = Math.hypot(dx, dz);
  const theta = Math.atan2(dz, dx);
  const normA = ((theta / (Math.PI * 2)) % 1 + 1) % 1;
  const secIdx = Math.floor(normA * sectors);
  const hRaw = Math.sin(secIdx * 12.9898 + seed * 78.233) * 43758.5453;
  const hStep = hRaw - Math.floor(hRaw);
  const effRad = rad * (0.76 + 0.3 * hStep);
  return dist - effRad;
}

/** Bakes up to 8 arbitrary custom polygon / circle / radial zone SDFs into two RGBA16F DataTextures. */
function bakeZoneSdfBuffers(
  zones: ResolvedZone[],
  bufA: Uint16Array,
  bufB: Uint16Array,
  size = ZONE_SDF_SIZE,
) {
  const farHalf = THREE.DataUtils.toHalfFloat(2.0);
  bufA.fill(farHalf);
  bufB.fill(farHalf);

  const count = Math.min(MAX_ZONES, zones.length);
  if (count === 0) return;

  for (let zi = 0; zi < count; zi++) {
    const z = zones[zi];
    const target = zi < 4 ? bufA : bufB;
    const ch = zi < 4 ? zi : zi - 4;
    const cr = z.cornerRadius;

    for (let row = 0; row < size; row++) {
      const pz = ((row + 0.5) / size) * 2 - 1;
      const rowOff = row * size * 4;
      for (let col = 0; col < size; col++) {
        const px = ((col + 0.5) / size) * 2 - 1;
        let sd: number;
        if (z.kind === "polygon" && z.polyPts && z.polyPts.length >= 3) {
          sd = sdPolygon2D(px, pz, z.polyPts) - cr;
        } else if (z.kind === "radial") {
          sd = sdRadial2D(px, pz, z.px, z.pz, z.rad, z.sectors, z.seed);
        } else {
          sd = Math.hypot(px - z.px, pz - z.pz) - z.rad;
        }
        target[rowOff + col * 4 + ch] = THREE.DataUtils.toHalfFloat(sd);
      }
    }
  }
}

function ExpandIcon() {
  return (
    <svg width="13" height="13" viewBox="0 0 14 14" fill="none" aria-hidden="true">
      <path d="M2 5.5V2H5.5M8.5 2H12V5.5M12 8.5V12H8.5M5.5 12H2V8.5" stroke="currentColor" strokeWidth="1.4" strokeLinecap="square" />
    </svg>
  );
}

function CollapseIcon() {
  return (
    <svg width="13" height="13" viewBox="0 0 14 14" fill="none" aria-hidden="true">
      <path d="M5.5 2V5.5H2M12 5.5H8.5V2M8.5 12V8.5H12M2 8.5H5.5V12" stroke="currentColor" strokeWidth="1.4" strokeLinecap="square" />
    </svg>
  );
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------
export function EvaTopoMap({
  surface,
  elevationRange,
  unit = "M",
  resolution = 196,
  contourLevels = 22,
  step,
  relief = 1,
  waterLevel,
  spikes = [],
  zones = [],
  showZones = true,
  markers = [],
  showMarkers = true,
  showLabels = true,
  tooltip = "hover",
  selectedMarkerId,
  defaultSelectedMarkerId,
  onSelectMarker,
  layers = [],
  layerGap = 1.45,
  frame = false,
  onSurfaceLoad,
  onSurfaceError,
  view,
  defaultView = "3d",
  onViewChange,
  yaw = 22,
  pitch,
  autoRotate = false,
  interactive = true,
  header = false,
  controls = true,
  fullscreen = true,
  fullscreenFooter,
  elevationRuler = false,
  readouts,
  telemetry = false,
  footer,
  height = 520,
  ariaLabel = "3D topographic elevation map",
  className,
}: EvaTopoMapProps) {
  const theme = useEvaTheme();
  const skin = TOPO_SKIN[theme];

  const activeLayers = useMemo(() => layers.filter((l) => l.visible !== false), [layers]);
  const hasLayers = activeLayers.length > 0;
  const [isFullscreen, setIsFullscreen] = useState(false);

  // Controlled / uncontrolled view preset
  const [internalView, setInternalView] = useState<TopoViewPreset>(defaultView);
  const activeView = view ?? internalView;
  const pickView = useCallback(
    (next: TopoViewPreset) => {
      playSfx("cut");
      if (view === undefined) setInternalView(next);
      onViewChange?.(next);
    },
    [view, onViewChange],
  );

  // Controlled / uncontrolled pinned marker + transient hover tooltip marker
  const [internalSelected, setInternalSelected] = useState<string | null | undefined>(
    defaultSelectedMarkerId !== undefined ? defaultSelectedMarkerId : undefined,
  );
  const [hoveredMarkerId, setHoveredMarkerId] = useState<string | null>(null);

  const pinnedMarkerId = useMemo(() => {
    if (!showMarkers) return null;
    if (selectedMarkerId !== undefined) return selectedMarkerId;
    if (internalSelected === null) return null;
    if (internalSelected && markers.some((m) => m.id === internalSelected)) return internalSelected;
    return markers.find((m) => m.locked)?.id ?? null;
  }, [showMarkers, selectedMarkerId, internalSelected, markers]);

  const displayedMarkerId = useMemo(() => {
    if (!showMarkers || tooltip === false) return null;
    if (tooltip === "hover") {
      if (hoveredMarkerId && markers.some((m) => m.id === hoveredMarkerId)) return hoveredMarkerId;
      return pinnedMarkerId;
    }
    return pinnedMarkerId;
  }, [showMarkers, tooltip, hoveredMarkerId, pinnedMarkerId, markers]);

  const selectMarker = useCallback(
    (id: string | null) => {
      playSfx(id ? "select" : "click");
      if (selectedMarkerId === undefined) setInternalSelected(id);
      onSelectMarker?.(id);
    },
    [selectedMarkerId, onSelectMarker],
  );

  // Stable primitive key for async geo / multi-tile / heightmap surfaces
  const geoSpec = isGeoSurface(surface) ? surface : null;
  const hmSpec = isHeightmapSurface(surface) ? surface : null;
  const tilesSpec = isTilesSurface(surface) ? surface : null;
  const tilesHasAsync = useMemo(() => {
    if (!tilesSpec) return false;
    return normalizeTileLayout(tilesSpec).some((row) => row.some((t) => tileSourceIsAsync(t)));
  }, [tilesSpec]);
  const asyncKey = useMemo(() => {
    if (geoSpec) {
      return `geo:${geoSpec.lat}:${geoSpec.lng}:${geoSpec.radiusKm ?? 12}:${geoSpec.tiles ?? "auto"}:${geoSpec.zoom ?? "auto"}:${geoSpec.tileUrl ?? ""}:${geoSpec.encoding ?? "terrarium"}`;
    }
    if (hmSpec) {
      return `hm:${hmSpec.src}:${hmSpec.encoding ?? "grayscale"}:${hmSpec.range?.join(",") ?? ""}`;
    }
    if (tilesSpec && tilesHasAsync) {
      try {
        return `tiles:${JSON.stringify(tilesSpec)}`;
      } catch {
        return `tiles:${tilesSpec.cols ?? "auto"}:${tilesSpec.tileResolution ?? "auto"}:${tilesSpec.seamBlend ?? 0}`;
      }
    }
    return null;
  }, [geoSpec, hmSpec, tilesSpec, tilesHasAsync]);

  const [asyncTerrain, setAsyncTerrain] = useState<{
    key: string;
    data: number[][];
    range: [number, number];
    aspect?: number;
  } | null>(null);
  const [surfaceStatus, setSurfaceStatus] = useState<"idle" | "loading" | "error">("idle");

  const surfaceCallbacksRef = useRef({ onSurfaceLoad, onSurfaceError });
  useEffect(() => {
    surfaceCallbacksRef.current = { onSurfaceLoad, onSurfaceError };
  });

  useEffect(() => {
    if (!asyncKey) return;
    let cancelled = false;
    queueMicrotask(() => {
      if (!cancelled) setSurfaceStatus("loading");
    });

    const job: Promise<{ data: number[][]; range: [number, number]; aspect?: number }> | null = geoSpec
      ? sampleGeoElevation(geoSpec).then((res) => ({ data: res.data, range: res.range, aspect: 1 }))
      : hmSpec
        ? sampleHeightmapImage(hmSpec, 128).then((res) => ({ data: res.data, range: res.range, aspect: 1 }))
        : tilesSpec && tilesHasAsync
          ? sampleTilesElevation(tilesSpec).then((res) => ({
              data: res.data,
              range: res.range,
              aspect: res.aspect,
            }))
          : null;

    if (!job) return;
    job
      .then((res) => {
        if (cancelled) return;
        setAsyncTerrain({ key: asyncKey, data: res.data, range: res.range, aspect: res.aspect });
        setSurfaceStatus("idle");
        surfaceCallbacksRef.current.onSurfaceLoad?.({
          min: res.range[0],
          max: res.range[1],
          width: res.data[0]?.length ?? 0,
          height: res.data.length,
        });
      })
      .catch((err) => {
        if (cancelled) return;
        setSurfaceStatus("error");
        surfaceCallbacksRef.current.onSurfaceError?.(
          err instanceof Error ? err : new Error(String(err)),
        );
      });

    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [asyncKey]);

  const resolvedSurface = useMemo<ResolvedSurface>(() => {
    if (surface === "flat") {
      const maxAlt = markers.reduce((m, c) => Math.max(m, c.altitude ?? 0), 0);
      const flatMax = maxAlt > 0 ? Math.max(100, Math.ceil((maxAlt * 1.4) / 50) * 50) : 500;
      return {
        normAt: () => 0,
        valueAt: () => 0,
        range: elevationRange ?? [0, flatMax],
        isFlat: true,
        aspect: 1,
      };
    }
    if (asyncKey && asyncTerrain && asyncTerrain.key === asyncKey) {
      return buildGridSurface(
        asyncTerrain.data,
        elevationRange ?? asyncTerrain.range,
        geoSpec ? 25 : 1,
        asyncTerrain.aspect,
      );
    }
    return resolveSyncSurface(surface, elevationRange);
  }, [surface, elevationRange, asyncKey, asyncTerrain, geoSpec, markers]);

  const [halfW, halfD] = useMemo(() => planeHalfDims(resolvedSurface.aspect), [resolvedSurface.aspect]);

  const customSpec = isCustomSurface(surface) ? surface : null;
  const customRadiusKm = customSpec ? Math.max(0.5, customSpec.radiusKm ?? 12) : null;

  // Report resolved elevation bounds for synchronous/custom surfaces too (matches geo DEM metadata)
  useEffect(() => {
    if (asyncKey) return;
    const [min, max] = resolvedSurface.range;
    surfaceCallbacksRef.current.onSurfaceLoad?.({
      min,
      max,
      width: 128,
      height: 128,
    });
  }, [asyncKey, resolvedSurface]);

  const geoProj = useMemo(() => {
    if (!geoSpec) return null;
    const m = geoMetrics(geoSpec);
    return {
      radiusKm: m.radiusKm,
      toPlaneXZ: (lat: number, lng: number): [number, number] => {
        const [fx, fy] = latLngToTileXY(lat, lng, m.zoom);
        return [(fx - m.cx) / m.halfTiles, (fy - m.cy) / m.halfTiles];
      },
      kmToPlaneRadius: (km: number) => km / m.radiusKm,
    };
  }, [geoSpec]);

  const resolvedMarkers = useMemo(
    () =>
      markers.map((m) => {
        if (geoProj && m.lat !== undefined && m.lng !== undefined) {
          const [px, pz] = geoProj.toPlaneXZ(m.lat, m.lng);
          return { ...m, px, pz };
        }
        return { ...m, px: m.x ?? 0, pz: m.z ?? 0 };
      }),
    [markers, geoProj],
  );

  const resolvedSpikes = useMemo<NormalizedSpike[]>(
    () =>
      spikes.slice(0, MAX_SPIKES).map((sp) => {
        let px = sp.x ?? 0;
        let pz = sp.z ?? 0;
        if (geoProj && sp.lat !== undefined && sp.lng !== undefined) {
          [px, pz] = geoProj.toPlaneXZ(sp.lat, sp.lng);
        }
        return {
          wx: px * halfW,
          wz: pz * halfD,
          amplitude: sp.amplitude ?? 1.35,
          radiusWorld: (sp.radius ?? 0.24) * Math.min(halfW, halfD),
          sharpness: sp.sharpness ?? 0.78,
          harmonics: sp.harmonics !== false ? 1 : 0,
          gauge: sp.gauge !== false,
          label: sp.label,
          tone: sp.tone ?? "red",
        };
      }),
    [spikes, geoProj, halfW, halfD],
  );

  // Resolve up to 8 custom polygon / circle / radial zones into unified GPU SDF format
  const resolvedZones = useMemo<ResolvedZone[]>(() => {
    if (!showZones) return [];
    return zones.slice(0, MAX_ZONES).map((z, idx) => {
      const key = z.id ?? `zone-${idx}`;
      const isPoly = Array.isArray(z.points) && z.points.length >= 3;
      if (isPoly && z.points) {
        const polyPts: [number, number][] = z.points.map((pt) => {
          if (Array.isArray(pt)) return pt;
          if (geoProj && pt.lat !== undefined && pt.lng !== undefined) {
            return geoProj.toPlaneXZ(pt.lat, pt.lng);
          }
          return [pt.x ?? 0, pt.z ?? 0];
        });
        let cx = 0;
        let cz = 0;
        for (const [px, pz] of polyPts) {
          cx += px;
          cz += pz;
        }
        cx /= polyPts.length;
        cz /= polyPts.length;
        return {
          key,
          label: z.label,
          kind: "polygon",
          px: cx,
          pz: cz,
          rad: 0,
          polyPts,
          cornerRadius: Math.max(0, z.cornerRadius ?? 0.02),
          sectors: z.sectors ?? 12,
          contourAware: z.contourAware !== false,
          opacity: z.opacity ?? 0.34,
          tone: z.tone,
          color: z.color,
          seed: idx + 1,
        };
      }

      let px = z.x ?? 0;
      let pz = z.z ?? 0;
      let rad = z.radius ?? 0.34;
      if (geoProj && z.lat !== undefined && z.lng !== undefined) {
        [px, pz] = geoProj.toPlaneXZ(z.lat, z.lng);
      }
      if (geoProj && z.radiusKm !== undefined) {
        rad = geoProj.kmToPlaneRadius(z.radiusKm);
      } else if (customRadiusKm !== null && z.radiusKm !== undefined) {
        rad = z.radiusKm / customRadiusKm;
      }
      return {
        key,
        label: z.label,
        kind: z.shape === "radial" ? "radial" : "circle",
        px,
        pz,
        rad,
        polyPts: null,
        cornerRadius: 0,
        sectors: z.sectors ?? 12,
        contourAware: z.contourAware !== false,
        opacity: z.opacity ?? 0.34,
        tone: z.tone,
        color: z.color,
        seed: idx + 1,
      };
    });
  }, [zones, showZones, geoProj, customRadiusKm]);

  const clampedRes = Math.max(48, Math.min(256, Math.round(resolution)));
  const [elevMin, elevMax] = resolvedSurface.range;
  const elevSpan = Math.max(1, elevMax - elevMin);
  const altToWorld = useCallback(
    (alt: number) => (alt / elevSpan) * RELIEF_UNIT * relief * 1.15,
    [elevSpan, relief],
  );

  const normalizedWaterLevel = useMemo(() => {
    if (waterLevel === undefined || resolvedSurface.isFlat) return -1;
    return Math.max(0.002, Math.min(0.95, (waterLevel - elevMin) / elevSpan));
  }, [waterLevel, resolvedSurface.isFlat, elevMin, elevSpan]);

  // Resolve effective contour levels from physical `step` (if provided) or `contourLevels`
  const effectiveContourLevels = useMemo(() => {
    if (step !== undefined && step > 0) {
      return Math.max(4, Math.min(64, elevSpan / step));
    }
    return Math.max(4, Math.min(64, contourLevels));
  }, [step, elevSpan, contourLevels]);

  // Sample true peak height of the base surface (plus active spikes & gauge headroom)
  const { terrainPeakY, basePeakCeiling } = useMemo(() => {
    let maxNorm = 0;
    if (!resolvedSurface.isFlat) {
      const steps = 28;
      for (let r = 0; r <= steps; r++) {
        const nz = (r / steps) * 2 - 1;
        for (let c = 0; c <= steps; c++) {
          const nx = (c / steps) * 2 - 1;
          const h = resolvedSurface.normAt(nx, nz);
          if (h > maxNorm) maxNorm = h;
        }
      }
    }
    const tPeak = maxNorm * RELIEF_UNIT * relief;
    let peak = tPeak;
    for (const sp of resolvedSpikes) {
      const localTerrain = resolvedSurface.normAt(sp.wx / HALF, sp.wz / HALF) * RELIEF_UNIT * relief;
      const spPeak = localTerrain + evalSpikesAt(sp.wx, sp.wz, [sp], 1) + (sp.gauge ? 0.14 : 0);
      if (spPeak > peak) peak = spPeak;
    }
    return { terrainPeakY: tPeak, basePeakCeiling: peak };
  }, [resolvedSurface, relief, resolvedSpikes]);

  // Dynamically space stacked layers based on contour height, layer 3D relief, and tilt dip!
  const { resolvedLayerOffsets, topLayerCeiling } = useMemo(() => {
    const dynamicBaseGap = Math.max(0.9, 0.78 + terrainPeakY * 0.42);
    const dynamicInterGap = Math.max(layerGap, 1.15 + terrainPeakY * 0.36);

    const offsets: number[] = [];
    let prevTop = basePeakCeiling;
    let maxCeil = basePeakCeiling;

    for (let idx = 0; idx < activeLayers.length; idx++) {
      const layer = activeLayers[idx];
      const scale = layer.scale ?? (layer.kind === "grid" ? 0.9 : 1.0);
      const tiltRad = Math.abs(layer.tilt ?? 0) * DEG;
      const tiltHalfSpan = HALF * scale * Math.sin(tiltRad);
      const layerReliefH =
        (layer.relief ?? 0) > 0 && !resolvedSurface.isFlat
          ? Math.max(0.35, terrainPeakY) * (layer.relief ?? 0)
          : 0;

      const gap = idx === 0 ? dynamicBaseGap : dynamicInterGap;
      // Add tiltHalfSpan so even the lowest dipped edge of a tilted grid clears `prevTop + gap`
      const minCenterY = prevTop + gap + tiltHalfSpan;
      const target = layer.offsetY !== undefined ? Math.max(layer.offsetY, minCenterY) : minCenterY;
      offsets.push(target);

      const layerTop = target + Math.max(tiltHalfSpan * 0.65, layerReliefH);
      prevTop = layerTop;
      if (layerTop > maxCeil) maxCeil = layerTop;
    }

    return { resolvedLayerOffsets: offsets, topLayerCeiling: maxCeil };
  }, [activeLayers, basePeakCeiling, terrainPeakY, layerGap, resolvedSurface.isFlat]);

  const [webglFailed, setWebglFailed] = useState(false);

  const stageRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const telemetryRef = useRef<HTMLSpanElement>(null);
  const markerBtnRefs = useRef<Map<string, HTMLButtonElement>>(new Map());
  const zoneLabelRefs = useRef<Map<string, HTMLSpanElement>>(new Map());
  const calloutRef = useRef<HTMLDivElement>(null);
  const leaderPathRef = useRef<SVGPathElement>(null);

  const initialPitchRad = Math.max(
    MIN_PITCH,
    Math.min(MAX_PITCH, (pitch ?? VIEW_ANGLES[activeView].pitch) * DEG),
  );

  const camState = useRef({
    yaw: yaw * DEG,
    pitch: initialPitchRad,
    dist: VIEW_ANGLES[activeView].dist,
    targetX: 0,
    targetY: VIEW_ANGLES[activeView].targetY,
    targetZ: 0,
    goalYaw: yaw * DEG,
    goalPitch: initialPitchRad,
    goalDist: VIEW_ANGLES[activeView].dist,
    goalTargetX: 0,
    goalTargetY: VIEW_ANGLES[activeView].targetY,
    goalTargetZ: 0,
    dragging: false,
    dragMode: "orbit" as "orbit" | "pan",
    moved: false,
    downX: 0,
    downY: 0,
    lastX: 0,
    lastY: 0,
  });

  useEffect(() => {
    const preset = VIEW_ANGLES[activeView];
    const st = stageRef.current;
    const aspect = st ? Math.max(0.65, st.clientWidth / Math.max(1, st.clientHeight)) : 1.55;

    const allowLayerZoom = hasLayers && activeView !== "top";
    const desiredPitchDeg =
      pitch !== undefined
        ? pitch
        : hasLayers && activeView === "3d"
          ? 26
          : preset.pitch;
    const targetPitch = Math.max(MIN_PITCH, Math.min(MAX_PITCH, desiredPitchDeg * DEG));
    const maxD = computeMaxDist(targetPitch, aspect, allowLayerZoom, topLayerCeiling, halfW, halfD);

    camState.current.goalPitch = targetPitch;
    camState.current.goalTargetX = 0;
    camState.current.goalTargetZ = 0;

    if (activeView === "top") {
      camState.current.goalYaw = 0;
      camState.current.goalTargetY = 0;
      camState.current.goalDist = Math.max(MIN_DIST, maxD);
    } else if (hasLayers && (activeView === "stack" || activeView === "3d")) {
      camState.current.goalYaw = yaw * DEG;
      camState.current.goalTargetY = topLayerCeiling * (activeView === "stack" ? 0.48 : 0.44);
      const layerFrameDist =
        activeView === "stack"
          ? Math.max(preset.dist, 9.2 + topLayerCeiling * 1.15)
          : Math.max(9.8, 8.2 + topLayerCeiling * 1.08);
      camState.current.goalDist = Math.max(MIN_DIST, Math.min(maxD, layerFrameDist));
    } else if (hasLayers && activeView === "low") {
      camState.current.goalYaw = yaw * DEG;
      camState.current.goalTargetY = topLayerCeiling * 0.36;
      camState.current.goalDist = Math.max(MIN_DIST, Math.min(maxD, 8.6 + topLayerCeiling * 0.96));
    } else {
      camState.current.goalYaw = yaw * DEG;
      camState.current.goalTargetY = preset.targetY;
      camState.current.goalDist = Math.max(MIN_DIST, Math.min(maxD, preset.dist));
    }
  }, [activeView, hasLayers, topLayerCeiling, yaw, pitch, isFullscreen, halfW, halfD]);

  const hasTopRightChrome = header === false && (controls || fullscreen);

  // Spike animation state (authentic Evangelion snap-erupt + steady hold + blinking vertical scale gauge)
  const spikeAnimRef = useRef({
    activeSpikes: resolvedSpikes,
    wantActive: resolvedSpikes.length > 0,
    phase: (resolvedSpikes.length > 0 ? "active" : "idle") as "idle" | "erupting" | "active" | "retracting",
    timer: resolvedSpikes.length > 0 ? 0.5 : 0,
    blend: resolvedSpikes.length > 0 ? 1 : 0,
  });

  const spikeSig = useMemo(
    () => resolvedSpikes.map((s) => `${s.wx.toFixed(2)},${s.wz.toFixed(2)},${s.amplitude}`).join("|"),
    [resolvedSpikes],
  );
  const prevSpikeSigRef = useRef(spikeSig);

  useEffect(() => {
    const sa = spikeAnimRef.current;
    const prev = prevSpikeSigRef.current;
    prevSpikeSigRef.current = spikeSig;
    if (resolvedSpikes.length > 0) {
      sa.activeSpikes = resolvedSpikes;
      sa.wantActive = true;
      if (prev === "" || prev !== spikeSig) {
        sa.phase = "erupting";
        sa.timer = 0;
        sa.blend = 0;
      }
    } else {
      sa.wantActive = false;
      if (sa.blend > 0.001) {
        sa.phase = "retracting";
        sa.timer = 0;
      } else {
        sa.phase = "idle";
      }
    }
  }, [resolvedSpikes, spikeSig]);

  const liveRef = useRef({
    skin,
    effectiveContourLevels,
    normalizedWaterLevel,
    frame,
    autoRotate,
    markers: resolvedMarkers,
    showMarkers,
    showLabels,
    spikes: resolvedSpikes,
    zones: resolvedZones,
    layers: activeLayers,
    hasLayers,
    topLayerCeiling,
    activeView,
    layerOffsets: resolvedLayerOffsets,
    displayedMarkerId,
    pinnedMarkerId,
    elevMin,
    elevMax,
    elevSpan,
    resolvedSurface,
    halfW,
    halfD,
    relief,
    altToWorld,
    clampedRes,
    elevationRuler,
    hasTopRightChrome,
  });
  useEffect(() => {
    liveRef.current = {
      skin,
      effectiveContourLevels,
      normalizedWaterLevel,
      frame,
      autoRotate,
      markers: resolvedMarkers,
      showMarkers,
      showLabels,
      spikes: resolvedSpikes,
      zones: resolvedZones,
      layers: activeLayers,
      hasLayers,
      topLayerCeiling,
      activeView,
      layerOffsets: resolvedLayerOffsets,
      displayedMarkerId,
      pinnedMarkerId,
      elevMin,
      elevMax,
      elevSpan,
      resolvedSurface,
      halfW,
      halfD,
      relief,
      altToWorld,
      clampedRes,
      elevationRuler,
      hasTopRightChrome,
    };
  });

  const stageSizeRef = useRef({ w: 1, h: 1 });
  const sceneHooksRef = useRef<{
    rebuildTerrain?: () => void;
    rebuildLayers?: () => void;
    syncZoneSdf?: () => void;
    applyTheme?: () => void;
    rebuildOverlay?: () => void;
    markDirty?: () => void;
  }>({});

  // Persistent WebGL2 context lifecycle (rebinds seamlessly between inline & fullscreen dialog)
  useEffect(() => {
    const canvas = canvasRef.current;
    const stage = stageRef.current;
    if (!canvas || !stage) return;

    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({
        canvas,
        antialias: true,
        alpha: false,
        powerPreference: "high-performance",
        preserveDrawingBuffer: false,
      });
    } catch {
      queueMicrotask(() => setWebglFailed(true));
      return;
    }

    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    renderer.setPixelRatio(dpr);
    const initW = Math.max(1, stage.clientWidth);
    const initH = Math.max(1, stage.clientHeight);
    stageSizeRef.current = { w: initW, h: initH };
    renderer.setSize(initW, initH, false);

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(CAM_FOV_DEG, initW / initH, 0.1, 120);

    const zoneSdfBufA = new Uint16Array(ZONE_SDF_SIZE * ZONE_SDF_SIZE * 4);
    const zoneSdfBufB = new Uint16Array(ZONE_SDF_SIZE * ZONE_SDF_SIZE * 4);
    const zoneSdfTexA = new THREE.DataTexture(
      zoneSdfBufA,
      ZONE_SDF_SIZE,
      ZONE_SDF_SIZE,
      THREE.RGBAFormat,
      THREE.HalfFloatType,
    );
    zoneSdfTexA.magFilter = THREE.LinearFilter;
    zoneSdfTexA.minFilter = THREE.LinearFilter;
    zoneSdfTexA.wrapS = THREE.ClampToEdgeWrapping;
    zoneSdfTexA.wrapT = THREE.ClampToEdgeWrapping;
    zoneSdfTexA.generateMipmaps = false;

    const zoneSdfTexB = new THREE.DataTexture(
      zoneSdfBufB,
      ZONE_SDF_SIZE,
      ZONE_SDF_SIZE,
      THREE.RGBAFormat,
      THREE.HalfFloatType,
    );
    zoneSdfTexB.magFilter = THREE.LinearFilter;
    zoneSdfTexB.minFilter = THREE.LinearFilter;
    zoneSdfTexB.wrapS = THREE.ClampToEdgeWrapping;
    zoneSdfTexB.wrapT = THREE.ClampToEdgeWrapping;
    zoneSdfTexB.generateMipmaps = false;

    const zoneStyleArr = Array.from({ length: MAX_ZONES }, () => new THREE.Vector4(1, 0, 0, 0.34));
    const zoneContourArr = Array.from({ length: MAX_ZONES }, () => 1.0);
    const spikePosArr = Array.from({ length: MAX_SPIKES }, () => new THREE.Vector4());
    const spikeParamArr = Array.from({ length: MAX_SPIKES }, () => new THREE.Vector4(0.78, 1, 0, 0));

    const initCarto = liveRef.current.skin.carto;
    const uniforms = {
      uBg: { value: setSrgbVec3(new THREE.Vector3(), liveRef.current.skin.bg) },
      uFloorTint: { value: setSrgbVec3(new THREE.Vector3(), liveRef.current.skin.floorTint) },
      uLineLow: { value: new THREE.Color(liveRef.current.skin.lineLow) },
      uGridMajor: { value: new THREE.Color(liveRef.current.skin.gridMajor) },
      uGridTick: { value: new THREE.Color(liveRef.current.skin.gridTick) },
      uFrame: { value: new THREE.Color(liveRef.current.skin.frame) },
      uBedDark: { value: setSrgbVec3(new THREE.Vector3(), initCarto.bedDark) },
      uBedMid: { value: setSrgbVec3(new THREE.Vector3(), initCarto.bedMid) },
      uBedBright: { value: setSrgbVec3(new THREE.Vector3(), initCarto.bedBright) },
      uLineMicro: { value: setSrgbVec3(new THREE.Vector3(), initCarto.lineMicro) },
      uLinePrimary: { value: setSrgbVec3(new THREE.Vector3(), initCarto.linePrimary) },
      uLineIndex: { value: setSrgbVec3(new THREE.Vector3(), initCarto.lineIndex) },
      uLineVein: { value: setSrgbVec3(new THREE.Vector3(), initCarto.lineVein) },
      uGlow: { value: setSrgbVec3(new THREE.Vector3(), initCarto.glow) },
      uRegTick: { value: setSrgbVec3(new THREE.Vector3(), initCarto.regTick) },
      uGrainTint: { value: new THREE.Vector3(...initCarto.grainTint) },
      uCartoParams: { value: new THREE.Vector4(...initCarto.params) },
      uContourLevels: { value: liveRef.current.effectiveContourLevels },
      uWaterLevel: { value: liveRef.current.normalizedWaterLevel },
      uIsFlat: { value: liveRef.current.resolvedSurface.isFlat ? 1.0 : 0.0 },
      uShowFrame: { value: liveRef.current.frame ? 1.0 : 0.0 },
      uAlpha: { value: 1.0 },
      uPlaneHalf: { value: new THREE.Vector2(liveRef.current.halfW, liveRef.current.halfD) },
      uReliefScale: { value: RELIEF_UNIT * liveRef.current.relief },
      uSpikeCount: { value: 0 },
      uSpikePos: { value: spikePosArr },
      uSpikeParams: { value: spikeParamArr },
      uSpikeBlend: { value: spikeAnimRef.current.blend },
      uZoneCount: { value: 0 },
      uZoneSdfA: { value: zoneSdfTexA },
      uZoneSdfB: { value: zoneSdfTexB },
      uZoneStyle: { value: zoneStyleArr },
      uZoneContour: { value: zoneContourArr },
    };

    const terrainMat = new THREE.ShaderMaterial({
      vertexShader: SURFACE_VERT,
      fragmentShader: SURFACE_FRAG,
      uniforms,
      side: THREE.DoubleSide,
    });

    // 1. Primary terrain mesh + datum base frame
    const terrainGroup = new THREE.Group();
    scene.add(terrainGroup);
    let terrainDisposables: (THREE.BufferGeometry | THREE.Material)[] = [];
    let baseFrameMat: THREE.LineBasicMaterial | null = null;

    const disposeTerrain = () => {
      while (terrainGroup.children.length > 0) terrainGroup.remove(terrainGroup.children[0]);
      for (const d of terrainDisposables) d.dispose();
      terrainDisposables = [];
      baseFrameMat = null;
    };

    const rebuildTerrain = () => {
      disposeTerrain();
      const {
        clampedRes: res,
        resolvedSurface: surf,
        halfW: hw,
        halfD: hd,
        relief: rel,
        frame: showFrame,
        skin: s,
      } = liveRef.current;

      const planeW = hw * 2;
      const planeD = hd * 2;
      const flatNoSpikes = surf.isFlat && liveRef.current.spikes.length === 0;
      const resX = flatNoSpikes ? 1 : Math.max(24, Math.round(res * (hw / HALF)));
      const resZ = flatNoSpikes ? 1 : Math.max(24, Math.round(res * (hd / HALF)));
      const terrainGeo = new THREE.PlaneGeometry(planeW, planeD, resX, resZ);
      terrainGeo.rotateX(-Math.PI / 2);
      const posAttr = terrainGeo.attributes.position as THREE.BufferAttribute;
      const normHeights = new Float32Array(posAttr.count);
      for (let i = 0; i < posAttr.count; i++) {
        const wx = posAttr.getX(i);
        const wz = posAttr.getZ(i);
        normHeights[i] = surf.normAt(wx / hw, wz / hd);
      }
      terrainGeo.setAttribute("aNormH", new THREE.BufferAttribute(normHeights, 1));
      terrainGroup.add(new THREE.Mesh(terrainGeo, terrainMat));
      terrainDisposables.push(terrainGeo);

      uniforms.uIsFlat.value = surf.isFlat ? 1.0 : 0.0;
      uniforms.uReliefScale.value = RELIEF_UNIT * rel;
      uniforms.uShowFrame.value = showFrame ? 1.0 : 0.0;
      uniforms.uPlaneHalf.value.set(hw, hd);

      if (showFrame) {
        const y0 = -0.04;
        const corners: [number, number][] = [
          [-hw, -hd],
          [hw, -hd],
          [hw, hd],
          [-hw, hd],
        ];
        const segs: number[] = [];
        for (let i = 0; i < 4; i++) {
          const [x0, z0] = corners[i];
          const [x1, z1] = corners[(i + 1) % 4];
          segs.push(x0, y0, z0, x1, y0, z1);
          const ty = surf.normAt(x0 / hw, z0 / hd) * RELIEF_UNIT * rel;
          if (ty > 0.05) segs.push(x0, y0, z0, x0, ty, z0);
        }
        const fGeo = new THREE.BufferGeometry();
        fGeo.setAttribute("position", new THREE.Float32BufferAttribute(segs, 3));
        baseFrameMat = new THREE.LineBasicMaterial({
          color: new THREE.Color(s.frame),
          transparent: true,
          opacity: 0.52,
        });
        terrainGroup.add(new THREE.LineSegments(fGeo, baseFrameMat));
        terrainDisposables.push(fGeo, baseFrameMat);
      }
    };

    // 2. Flexible stacked spatial layers
    const layersGroup = new THREE.Group();
    scene.add(layersGroup);
    let layerDisposables: (THREE.BufferGeometry | THREE.Material)[] = [];

    const disposeLayers = () => {
      while (layersGroup.children.length > 0) layersGroup.remove(layersGroup.children[0]);
      for (const d of layerDisposables) d.dispose();
      layerDisposables = [];
    };

    const rebuildLayers = () => {
      disposeLayers();
      const {
        layers: list,
        layerOffsets: offsets,
        resolvedSurface: baseSurf,
        halfW: hw,
        halfD: hd,
        skin: s,
      } = liveRef.current;
      if (list.length === 0) return;

      let topOffsetY = 0;

      list.forEach((layer, idx) => {
        const yOff = offsets[idx] ?? 1.85 + idx * 1.45;
        if (yOff > topOffsetY) topOffsetY = yOff;
        const kindIdx = layer.kind === "heatmap" ? 0 : layer.kind === "grid" ? 1 : 2;

        const layerSurf = layer.surface ? resolveSyncSurface(layer.surface) : baseSurf;
        const layerScale = layer.scale ?? (layer.kind === "grid" ? 0.9 : 1.0);
        const layerRelief = layer.relief ?? 0;
        const subDiv = layer.kind === "grid" && layerRelief === 0 ? 2 : 84;
        const planeW = hw * 2 * layerScale;
        const planeD = hd * 2 * layerScale;
        const geo = new THREE.PlaneGeometry(planeW, planeD, subDiv, subDiv);
        geo.rotateX(-Math.PI / 2);

        const posAttr = geo.attributes.position as THREE.BufferAttribute;
        const normH = new Float32Array(posAttr.count);
        for (let i = 0; i < posAttr.count; i++) {
          const wx = posAttr.getX(i);
          const wz = posAttr.getZ(i);
          const h = layerSurf.normAt(wx / (planeW / 2), wz / (planeD / 2));
          normH[i] = h;
          if (layerRelief > 0) {
            posAttr.setY(i, h * layerRelief);
          }
        }
        geo.setAttribute("aNormH", new THREE.BufferAttribute(normH, 1));

        let colLow = new THREE.Color(s.heatLow);
        let colMid = new THREE.Color(s.heatMid);
        let colHigh = new THREE.Color(s.heatHigh);

        if (layer.color) {
          const custom = new THREE.Color(layer.color);
          colLow = custom.clone().multiplyScalar(0.24);
          colMid = custom.clone();
          colHigh = custom.clone().offsetHSL(0, 0, 0.18);
        } else if (layer.kind === "grid") {
          const baseCol = layer.tone ? s.tones[layer.tone] : s.stackGrid;
          colLow = new THREE.Color(baseCol);
          colMid = new THREE.Color(baseCol);
          colHigh = new THREE.Color(baseCol).offsetHSL(0, 0, 0.14);
        } else if (layer.kind !== "heatmap") {
          const baseCol = layer.tone ? s.tones[layer.tone] : s.lineMajor;
          colLow = new THREE.Color(baseCol).multiplyScalar(0.45);
          colMid = new THREE.Color(baseCol);
          colHigh = new THREE.Color(baseCol).offsetHSL(0, 0, 0.15);
        } else if (layer.tone && layer.tone !== "amber") {
          const baseCol = new THREE.Color(s.tones[layer.tone]);
          colLow = baseCol.clone().multiplyScalar(0.18);
          colMid = baseCol.clone().multiplyScalar(0.75);
          colHigh = baseCol.clone().offsetHSL(0, 0, 0.22);
        }

        const defaultDensity = layer.kind === "grid" ? 8 : layer.kind === "heatmap" ? 18 : 16;

        const mat = new THREE.ShaderMaterial({
          vertexShader: LAYER_VERT,
          fragmentShader: LAYER_FRAG,
          transparent: true,
          depthWrite: false,
          side: THREE.DoubleSide,
          uniforms: {
            uLayerKind: { value: kindIdx },
            uColLow: { value: colLow },
            uColMid: { value: colMid },
            uColHigh: { value: colHigh },
            uDensity: { value: layer.density ?? defaultDensity },
            uOpacity: {
              value: layer.opacity ?? (layer.kind === "heatmap" ? 0.76 : layer.kind === "grid" ? 0.68 : 0.7),
            },
          },
        });

        const mesh = new THREE.Mesh(geo, mat);
        mesh.position.y = yOff;
        if (layer.tilt) mesh.rotation.x = layer.tilt * DEG;
        mesh.renderOrder = 2 + idx;
        layersGroup.add(mesh);
        layerDisposables.push(geo, mat);
      });

      const railSegs: number[] = [];
      const railCorners: [number, number][] = [
        [-hw, -hd],
        [hw, -hd],
        [hw, hd],
        [-hw, hd],
      ];
      for (const [rx, rz] of railCorners) {
        railSegs.push(rx, 0, rz, rx, topOffsetY, rz);
      }
      const railGeo = new THREE.BufferGeometry();
      railGeo.setAttribute("position", new THREE.Float32BufferAttribute(railSegs, 3));
      const railMat = new THREE.LineDashedMaterial({
        color: new THREE.Color(s.frame),
        dashSize: 0.14,
        gapSize: 0.14,
        transparent: true,
        opacity: 0.34,
      });
      const railLine = new THREE.LineSegments(railGeo, railMat);
      railLine.computeLineDistances();
      layersGroup.add(railLine);
      layerDisposables.push(railGeo, railMat);
    };

    // 3. Dynamic overlay group (markers, draped polygon zones, blinking spike vertical gauges)
    const overlayGroup = new THREE.Group();
    scene.add(overlayGroup);
    const gaugeGroup = new THREE.Group();
    scene.add(gaugeGroup);
    let overlayDisposables: (THREE.BufferGeometry | THREE.Material)[] = [];
    const rotatingMarkers: { mesh: THREE.Object3D; terrainY: number; altOff: number; wx: number; wz: number; angle: number }[] = [];
    const markerAnchors = new Map<string, { wx: number; wz: number; terrainY: number; altOff: number }>();
    const zoneLabelAnchors = new Map<string, THREE.Vector3>();

    const disposeOverlay = () => {
      while (overlayGroup.children.length > 0) overlayGroup.remove(overlayGroup.children[0]);
      while (gaugeGroup.children.length > 0) gaugeGroup.remove(gaugeGroup.children[0]);
      for (const d of overlayDisposables) d.dispose();
      overlayDisposables = [];
      rotatingMarkers.length = 0;
      markerAnchors.clear();
      zoneLabelAnchors.clear();
    };

    const rebuildOverlay = () => {
      disposeOverlay();
      const {
        skin: s,
        markers: list,
        showMarkers: markersVisible,
        zones: zList,
        spikes: curSpikes,
        pinnedMarkerId: pinId,
        altToWorld: a2w,
        resolvedSurface: surf,
        halfW: hw,
        halfD: hd,
        relief: rel,
      } = liveRef.current;

      // 3D Markers
      if (markersVisible) {
        for (const m of list) {
          const wx = m.px * hw;
          const wz = m.pz * hd;
          const terrainY = surf.normAt(m.px, m.pz) * RELIEF_UNIT * rel;
          const altOff = Math.max(0.08, a2w(m.altitude ?? 0));
          const groundY = terrainY + evalSpikesAt(wx, wz, curSpikes, spikeAnimRef.current.blend);
          const topY = groundY + altOff;
          const toneHex = s.tones[m.tone ?? "amber"];
          const color = new THREE.Color(toneHex);
          const isLocked = m.id === pinId;

          markerAnchors.set(m.id, { wx, wz, terrainY, altOff });

          const { edges, core } = buildMarkerGeometry(m.shape ?? (isLocked ? "octahedron" : "pin"));
          const edgeMat = new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.96 });
          const coreMat = new THREE.MeshBasicMaterial({
            color,
            transparent: true,
            opacity: isLocked ? 0.24 : 0.16,
            depthWrite: false,
          });
          const holder = new THREE.Group();
          holder.position.set(wx, topY, wz);
          holder.add(new THREE.Mesh(core, coreMat));
          holder.add(new THREE.LineSegments(edges, edgeMat));
          overlayGroup.add(holder);
          rotatingMarkers.push({ mesh: holder, terrainY, altOff, wx, wz, angle: Math.atan2(wx, -wz) });
          overlayDisposables.push(edges, core, edgeMat, coreMat);

          if (topY - groundY > 0.1) {
            const dropGeo = new THREE.BufferGeometry().setFromPoints([
              new THREE.Vector3(wx, topY - 0.1, wz),
              new THREE.Vector3(wx, groundY + 0.03, wz),
            ]);
            const dropMat = new THREE.LineDashedMaterial({
              color,
              dashSize: 0.12,
              gapSize: 0.09,
              transparent: true,
              opacity: isLocked ? 0.9 : 0.62,
            });
            const dropLine = new THREE.Line(dropGeo, dropMat);
            dropLine.computeLineDistances();
            overlayGroup.add(dropLine);
            overlayDisposables.push(dropGeo, dropMat);
          }

          const retGeo = buildFootprintReticle(isLocked ? 0.34 : 0.16, isLocked);
          const retMat = new THREE.LineBasicMaterial({
            color: isLocked ? new THREE.Color(s.tones.red) : color,
            transparent: true,
            opacity: isLocked ? 0.92 : 0.72,
          });
          const retLines = new THREE.LineSegments(retGeo, retMat);
          retLines.position.set(wx, groundY + 0.035, wz);
          overlayGroup.add(retLines);
          overlayDisposables.push(retGeo, retMat);
        }
      }

      // Zone Label Anchors (all custom polygons, circles, and radials render via unified GPU SDF!)
      const sampleSurfY = (px: number, pz: number) =>
        surf.normAt(px, pz) * RELIEF_UNIT * rel + evalSpikesAt(px * hw, pz * hd, curSpikes, 1);

      for (const z of zList) {
        if (z.label) {
          const cy = sampleSurfY(z.px, z.pz) + 0.18;
          zoneLabelAnchors.set(z.key, new THREE.Vector3(z.px * hw, cy, z.pz * hd));
        }
      }

      // Blinking 3D vertical graduated scale gauge beside each active spike (from video at 3.3s!)
      for (const sp of curSpikes) {
        if (!sp.gauge) continue;
        const baseY = surf.normAt(sp.wx / hw, sp.wz / hd) * RELIEF_UNIT * rel;
        const peakY = baseY + evalSpikesAt(sp.wx, sp.wz, [sp], 1);
        const gaugeGeo = buildSpikeGaugeGeometry(
          sp.wx + 0.44,
          sp.wz + 0.08,
          Math.max(0.02, baseY - 0.12),
          peakY + 0.02,
        );
        const gaugeMat = new THREE.LineBasicMaterial({
          color: new THREE.Color(s.tones[sp.tone ?? "red"]),
          transparent: true,
          opacity: 0.95,
        });
        gaugeGroup.add(new THREE.LineSegments(gaugeGeo, gaugeMat));
        overlayDisposables.push(gaugeGeo, gaugeMat);
      }
    };

    const syncZoneSdf = () => {
      const { zones: zs } = liveRef.current;
      bakeZoneSdfBuffers(zs, zoneSdfBufA, zoneSdfBufB, ZONE_SDF_SIZE);
      zoneSdfTexA.needsUpdate = true;
      zoneSdfTexB.needsUpdate = true;
    };

    const applyTheme = () => {
      const {
        skin: s,
        effectiveContourLevels: cl,
        normalizedWaterLevel: wl,
        frame: showFrame,
        zones: zs,
      } = liveRef.current;

      renderer.setClearColor(s.bg, 1);
      setSrgbVec3(uniforms.uBg.value, s.bg);
      setSrgbVec3(uniforms.uFloorTint.value, s.floorTint);
      uniforms.uLineLow.value.set(s.lineLow);
      uniforms.uGridMajor.value.set(s.gridMajor);
      uniforms.uGridTick.value.set(s.gridTick);
      uniforms.uFrame.value.set(s.frame);
      setSrgbVec3(uniforms.uBedDark.value, s.carto.bedDark);
      setSrgbVec3(uniforms.uBedMid.value, s.carto.bedMid);
      setSrgbVec3(uniforms.uBedBright.value, s.carto.bedBright);
      setSrgbVec3(uniforms.uLineMicro.value, s.carto.lineMicro);
      setSrgbVec3(uniforms.uLinePrimary.value, s.carto.linePrimary);
      setSrgbVec3(uniforms.uLineIndex.value, s.carto.lineIndex);
      setSrgbVec3(uniforms.uLineVein.value, s.carto.lineVein);
      setSrgbVec3(uniforms.uGlow.value, s.carto.glow);
      setSrgbVec3(uniforms.uRegTick.value, s.carto.regTick);
      uniforms.uGrainTint.value.set(...s.carto.grainTint);
      uniforms.uCartoParams.value.set(...s.carto.params);
      uniforms.uContourLevels.value = cl;
      uniforms.uWaterLevel.value = wl;
      uniforms.uShowFrame.value = showFrame ? 1.0 : 0.0;

      // Upload unified GPU SDF zone styles (custom polygons, circles & radials)
      const count = Math.min(MAX_ZONES, zs.length);
      uniforms.uZoneCount.value = count;
      for (let i = 0; i < count; i++) {
        const z = zs[i];
        const c = new THREE.Color(z.color ?? s.tones[z.tone ?? "red"]);
        zoneStyleArr[i].set(c.r, c.g, c.b, z.opacity);
        zoneContourArr[i] = z.contourAware ? 1.0 : 0.0;
      }

      if (baseFrameMat) baseFrameMat.color.set(s.frame);
    };

    rebuildTerrain();
    rebuildLayers();
    syncZoneSdf();
    applyTheme();
    rebuildOverlay();

    let w = initW;
    let h = initH;
    let visible = true;
    let raf = 0;
    let prevTime: number | null = null;
    let elapsed = 0;
    let dirtyFrame = true;
    let prevGaugeVisible = false;
    let lastTelemetry = "";
    let lastLeaderD = "";
    let lastCalloutVisible = false;
    let lastCalloutTransform = "";
    let calloutW = 200;
    let calloutH = 52;
    const lastMarkerStyles = new Map<string, string>();
    const lastZoneStyles = new Map<string, string>();

    const calloutRo = new ResizeObserver((entries) => {
      const box = entries[0]?.borderBoxSize?.[0];
      if (box) {
        calloutW = box.inlineSize || 200;
        calloutH = box.blockSize || 52;
      } else if (calloutRef.current) {
        calloutW = calloutRef.current.offsetWidth || 200;
        calloutH = calloutRef.current.offsetHeight || 52;
      }
      dirtyFrame = true;
    });
    if (calloutRef.current) calloutRo.observe(calloutRef.current);

    const startLoop = () => {
      if (!visible || document.hidden || raf) return;
      prevTime = null;
      raf = requestAnimationFrame(tick);
    };
    const stopLoop = () => {
      if (raf) {
        cancelAnimationFrame(raf);
        raf = 0;
      }
    };
    const markDirty = () => {
      dirtyFrame = true;
      startLoop();
    };

    sceneHooksRef.current = { rebuildTerrain, rebuildLayers, syncZoneSdf, applyTheme, rebuildOverlay, markDirty };

    const ro = new ResizeObserver(() => {
      const nw = Math.max(1, stage.clientWidth);
      const nh = Math.max(1, stage.clientHeight);
      if (nw === w && nh === h) return;
      w = nw;
      h = nh;
      stageSizeRef.current = { w, h };
      renderer.setSize(w, h, false);
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
      markDirty();
    });
    ro.observe(stage);

    const io = new IntersectionObserver(
      (entries) => {
        const next = entries[0]?.isIntersecting ?? true;
        if (next === visible) return;
        visible = next;
        if (visible) markDirty();
        else stopLoop();
      },
      { threshold: 0.02 },
    );
    io.observe(stage);

    const onVisibilityChange = () => {
      if (document.hidden) stopLoop();
      else markDirty();
    };
    document.addEventListener("visibilitychange", onVisibilityChange);

    const unregBloom = registerBloomCanvas(canvas, () => {
      // Synchronous 1-frame render on demand when post-engine needs a fresh snapshot
      // of a settled preserveDrawingBuffer:false canvas (mount / theme switch / scroll in).
      renderer.render(scene, camera);
    });

    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
    const tmp = new THREE.Vector3();
    const projectVec = new THREE.Vector3();

    const projectToScreen = (world: THREE.Vector3) => {
      tmp.copy(world).project(camera);
      return {
        x: (tmp.x * 0.5 + 0.5) * w,
        y: (-tmp.y * 0.5 + 0.5) * h,
        inFront: tmp.z >= -1 && tmp.z <= 1,
      };
    };

    const tick = (now: number) => {
      raf = 0;
      if (!visible || document.hidden) return;
      const dt = prevTime === null ? 0 : Math.max(0, Math.min(0.05, (now - prevTime) / 1000));
      prevTime = now;
      const still = reducedMotion.matches;
      if (!still) elapsed += dt;

      const c = camState.current;
      const {
        autoRotate: ar,
        displayedMarkerId: tipId,
        showMarkers: markersVisible,
        showLabels: labelsVisible,
        elevationRuler: hasRuler,
        hasTopRightChrome: topRightChrome,
        activeView: curView,
        hasLayers: layersPresent,
        topLayerCeiling: layerCeil,
        resolvedSurface: surfNow,
        halfW: hwNow,
        halfD: hdNow,
        relief: relNow,
      } = liveRef.current;

      const autoSpin = !still && !c.dragging && Boolean(ar);
      if (autoSpin) {
        const degPerSec = typeof ar === "number" ? ar : 4;
        c.goalYaw += degPerSec * DEG * dt;
      }

      // Enforce constrained zoom & pan bounds
      const aspect = w / Math.max(1, h);
      const allowLayerZoom = layersPresent && curView !== "top";
      c.goalPitch = Math.max(MIN_PITCH, Math.min(MAX_PITCH, c.goalPitch));
      const maxD = computeMaxDist(c.goalPitch, aspect, allowLayerZoom, layerCeil, hwNow, hdNow);
      c.goalDist = Math.max(MIN_DIST, Math.min(maxD, c.goalDist));
      const [panLimX, panLimZ] = computePanLimit(c.goalDist, maxD, aspect, hwNow, hdNow);
      c.goalTargetX = Math.max(-panLimX, Math.min(panLimX, c.goalTargetX));
      c.goalTargetZ = Math.max(-panLimZ, Math.min(panLimZ, c.goalTargetZ));

      const camDelta =
        Math.abs(c.goalYaw - c.yaw) +
        Math.abs(c.goalPitch - c.pitch) +
        Math.abs(c.goalDist - c.dist) +
        Math.abs(c.goalTargetX - c.targetX) +
        Math.abs(c.goalTargetY - c.targetY) +
        Math.abs(c.goalTargetZ - c.targetZ);
      const camMoving = c.dragging || camDelta > 2e-4;

      if (camMoving) {
        const ease = 1 - Math.exp(-9 * dt);
        c.yaw += (c.goalYaw - c.yaw) * ease;
        c.pitch += (c.goalPitch - c.pitch) * ease;
        c.dist += (c.goalDist - c.dist) * ease;
        c.targetX += (c.goalTargetX - c.targetX) * ease;
        c.targetY += (c.goalTargetY - c.targetY) * ease;
        c.targetZ += (c.goalTargetZ - c.targetZ) * ease;
      } else {
        c.yaw = c.goalYaw;
        c.pitch = c.goalPitch;
        c.dist = c.goalDist;
        c.targetX = c.goalTargetX;
        c.targetY = c.goalTargetY;
        c.targetZ = c.goalTargetZ;
      }

      // Spike animation state
      const sa = spikeAnimRef.current;
      let spikeAnimating = false;
      if (sa.phase === "erupting") {
        spikeAnimating = true;
        sa.timer += dt;
        sa.blend = still ? 1 : spikeEruptionCurve(sa.timer);
        if (sa.blend >= 1) {
          sa.blend = 1;
          sa.phase = "active";
        }
      } else if (sa.phase === "active") {
        sa.timer += dt;
        sa.blend = 1;
      } else if (sa.phase === "retracting") {
        spikeAnimating = true;
        sa.timer += dt;
        const p = Math.min(1, sa.timer / 0.12);
        sa.blend = still ? 0 : 1 - p * p;
        if (sa.blend <= 0.001) {
          sa.blend = 0;
          sa.phase = "idle";
          sa.activeSpikes = [];
        }
      }

      const curSpikes = sa.blend > 0.001 ? sa.activeSpikes : [];
      let nextGaugeVisible = false;
      if (sa.phase === "active" && curSpikes.length > 0) {
        if (still) {
          nextGaugeVisible = true;
        } else {
          const gaugeElapsed = sa.timer - 0.34;
          nextGaugeVisible = gaugeElapsed >= 0 && gaugeElapsed % 0.52 < 0.24;
        }
      }
      const gaugeChanged = nextGaugeVisible !== prevGaugeVisible;
      prevGaugeVisible = nextGaugeVisible;
      const markersAnimating = !still && rotatingMarkers.length > 0;
      const shouldRender = dirtyFrame || camMoving || autoSpin || spikeAnimating || gaugeChanged || markersAnimating;

      if (shouldRender) {
        dirtyFrame = false;

        const cp = Math.cos(c.pitch);
        const camX = c.targetX + Math.sin(c.yaw) * cp * c.dist;
        const camZ = c.targetZ + Math.cos(c.yaw) * cp * c.dist;
        let camY = c.targetY + Math.sin(c.pitch) * c.dist;
        if (!surfNow.isFlat) {
          const clampedNx = Math.max(-1, Math.min(1, camX / hwNow));
          const clampedNz = Math.max(-1, Math.min(1, camZ / hdNow));
          const groundUnderCam = surfNow.normAt(clampedNx, clampedNz) * RELIEF_UNIT * relNow;
          if (camY < groundUnderCam + 0.35) {
            camY = groundUnderCam + 0.35;
          }
        }
        camera.position.set(camX, camY, camZ);
        camera.lookAt(c.targetX, c.targetY, c.targetZ);

        uniforms.uSpikeCount.value = curSpikes.length;
        uniforms.uSpikeBlend.value = sa.blend;
        for (let i = 0; i < curSpikes.length; i++) {
          const sp = curSpikes[i];
          spikePosArr[i].set(sp.wx, sp.wz, sp.amplitude, sp.radiusWorld);
          spikeParamArr[i].set(sp.sharpness, sp.harmonics, 0, 0);
        }
        gaugeGroup.visible = nextGaugeVisible;

        for (const m of rotatingMarkers) {
          const spY = evalSpikesAt(m.wx, m.wz, curSpikes, sa.blend);
          if (!still) {
            m.mesh.rotation.y = elapsed * 0.72 + m.angle;
            m.mesh.position.y = m.terrainY + spY + m.altOff + Math.sin(elapsed * 2.1 + m.angle) * 0.03;
          } else {
            m.mesh.position.y = m.terrainY + spY + m.altOff;
          }
        }

        renderer.render(scene, camera);
        markBloomCanvasDirty(canvas);

        if (telemetryRef.current) {
          const azm = (((Math.round(c.yaw / DEG) % 360) + 360) % 360);
          const elv = Math.round(c.pitch / DEG);
          const nextTel = `AZM ${String(azm).padStart(3, "0")}° · ELV ${String(elv).padStart(2, "0")}°`;
          if (nextTel !== lastTelemetry) {
            lastTelemetry = nextTel;
            telemetryRef.current.textContent = nextTel;
          }
        }

        // Project compact bare zone labels when showLabels is true
        zoneLabelRefs.current.forEach((el, key) => {
          const pt3 = labelsVisible ? zoneLabelAnchors.get(key) : undefined;
          let nextState = "0";
          if (pt3) {
            const pt = projectToScreen(pt3);
            if (pt.inFront && pt.x > 16 && pt.x < w - (hasRuler ? 76 : 16) && pt.y > 14 && pt.y < h - 14) {
              nextState = `translate3d(${pt.x.toFixed(1)}px, ${pt.y.toFixed(1)}px, 0) translate(-50%, -50%)`;
            }
          }
          if (lastZoneStyles.get(key) !== nextState) {
            lastZoneStyles.set(key, nextState);
            if (nextState === "0") {
              el.style.opacity = "0";
            } else {
              el.style.opacity = "1";
              el.style.transform = nextState;
            }
          }
        });

        // Project interactive marker hotspots & hover/pinned tooltip (dirty-checked, zero sync layout reads!)
        let selScreen: { x: number; y: number } | null = null;
        if (markersVisible) {
          markerBtnRefs.current.forEach((btn, id) => {
            const anchor = markerAnchors.get(id);
            if (!anchor) return;
            const spY = evalSpikesAt(anchor.wx, anchor.wz, curSpikes, sa.blend);
            projectVec.set(anchor.wx, anchor.terrainY + spY + anchor.altOff, anchor.wz);
            const pt = projectToScreen(projectVec);
            const nextState = pt.inFront
              ? `translate3d(${pt.x.toFixed(1)}px, ${pt.y.toFixed(1)}px, 0) translate(-50%, -50%)`
              : "0";
            if (pt.inFront && id === tipId) selScreen = { x: pt.x, y: pt.y };
            if (lastMarkerStyles.get(id) !== nextState) {
              lastMarkerStyles.set(id, nextState);
              if (nextState === "0") {
                btn.style.opacity = "0";
              } else {
                btn.style.opacity = "1";
                btn.style.transform = nextState;
              }
            }
          });
        }

        const callout = calloutRef.current;
        const leader = leaderPathRef.current;
        if (callout && leader) {
          if (selScreen) {
            const sx = (selScreen as { x: number; y: number }).x;
            const sy = (selScreen as { x: number; y: number }).y;
            const cw = calloutW;
            const ch = calloutH;
            const rightPad = hasRuler ? 84 : 14;
            const fitsRight = sx + 48 + cw <= w - rightPad;
            const fitsLeft = sx - 48 - cw >= 14;
            const flipLeft = !fitsRight && fitsLeft ? true : sx > w * 0.56;
            const dx = flipLeft ? -52 : 52;
            const topPad = !flipLeft && topRightChrome ? 50 : 14;
            const dy = sy < topPad + 72 ? 36 : -40;
            const maxBx = Math.max(14, w - cw - rightPad);
            const bx = Math.max(14, Math.min(maxBx, flipLeft ? sx + dx - cw : sx + dx));
            const by = Math.max(topPad, Math.min(h - ch - 14, sy + dy - ch * 0.5));
            const attachX = flipLeft ? bx + cw : bx;
            const attachY = by + ch * 0.5;
            const elbowX = flipLeft ? attachX + 16 : attachX - 16;

            const nextTransform = `translate3d(${bx.toFixed(1)}px, ${by.toFixed(1)}px, 0)`;
            const nextD = `M ${sx.toFixed(1)} ${sy.toFixed(1)} L ${elbowX.toFixed(1)} ${attachY.toFixed(1)} L ${attachX.toFixed(1)} ${attachY.toFixed(1)}`;
            if (!lastCalloutVisible) {
              lastCalloutVisible = true;
              callout.style.opacity = "1";
              leader.style.opacity = "1";
            }
            if (nextTransform !== lastCalloutTransform) {
              lastCalloutTransform = nextTransform;
              callout.style.transform = nextTransform;
            }
            if (nextD !== lastLeaderD) {
              lastLeaderD = nextD;
              leader.setAttribute("d", nextD);
            }
          } else if (lastCalloutVisible) {
            lastCalloutVisible = false;
            callout.style.opacity = "0";
            leader.style.opacity = "0";
          }
        }
      }

      // Keep ticking only if something is actively animating or blinking
      const keepTicking =
        camMoving ||
        autoSpin ||
        spikeAnimating ||
        markersAnimating ||
        (!still && sa.phase === "active" && curSpikes.length > 0);
      if (keepTicking) {
        raf = requestAnimationFrame(tick);
      }
    };

    startLoop();

    return () => {
      stopLoop();
      unregBloom();
      document.removeEventListener("visibilitychange", onVisibilityChange);
      calloutRo.disconnect();
      ro.disconnect();
      io.disconnect();
      sceneHooksRef.current = {};
      disposeOverlay();
      disposeLayers();
      disposeTerrain();
      zoneSdfTexA.dispose();
      zoneSdfTexB.dispose();
      terrainMat.dispose();
      renderer.dispose();
    };
  }, [isFullscreen]);

  const hasSpikes = resolvedSpikes.length > 0;
  useEffect(() => {
    sceneHooksRef.current.rebuildTerrain?.();
    sceneHooksRef.current.rebuildLayers?.();
    sceneHooksRef.current.applyTheme?.();
    sceneHooksRef.current.rebuildOverlay?.();
    sceneHooksRef.current.markDirty?.();
  }, [clampedRes, resolvedSurface, relief, frame, hasSpikes]);

  useEffect(() => {
    sceneHooksRef.current.rebuildLayers?.();
    sceneHooksRef.current.markDirty?.();
  }, [activeLayers, resolvedLayerOffsets, theme]);

  useEffect(() => {
    sceneHooksRef.current.syncZoneSdf?.();
    sceneHooksRef.current.markDirty?.();
  }, [resolvedZones]);

  useEffect(() => {
    sceneHooksRef.current.applyTheme?.();
    sceneHooksRef.current.rebuildOverlay?.();
    sceneHooksRef.current.markDirty?.();
  }, [
    theme,
    effectiveContourLevels,
    normalizedWaterLevel,
    resolvedMarkers,
    showMarkers,
    showLabels,
    displayedMarkerId,
    pinnedMarkerId,
    resolvedZones,
    resolvedSpikes,
  ]);

  useEffect(() => {
    sceneHooksRef.current.markDirty?.();
  }, [activeView, hasLayers, topLayerCeiling, yaw, pitch, halfW, halfD, spikeSig]);

  const zoomBy = useCallback((factor: number) => {
    playSfx("click");
    const { w: sw, h: sh } = stageSizeRef.current;
    const aspect = sw > 1 && sh > 1 ? Math.max(0.65, sw / sh) : 1.55;
    const c = camState.current;
    const {
      activeView: curView,
      hasLayers: layersPresent,
      topLayerCeiling: layerCeil,
      halfW: hwNow,
      halfD: hdNow,
    } = liveRef.current;
    const maxD = computeMaxDist(c.goalPitch, aspect, layersPresent && curView !== "top", layerCeil, hwNow, hdNow);
    c.goalDist = Math.max(MIN_DIST, Math.min(maxD, c.goalDist * factor));
    sceneHooksRef.current.markDirty?.();
  }, []);

  const onPointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!interactive) return;
    if ((e.target as HTMLElement).closest("button")) return;
    if (e.button !== 0 && e.button !== 2) return;
    const isPan = e.button === 2 || (e.button === 0 && e.shiftKey);
    camState.current.dragging = true;
    camState.current.dragMode = isPan ? "pan" : "orbit";
    camState.current.moved = false;
    camState.current.downX = e.clientX;
    camState.current.downY = e.clientY;
    camState.current.lastX = e.clientX;
    camState.current.lastY = e.clientY;
    e.currentTarget.setPointerCapture(e.pointerId);
  };

  const onPointerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!interactive || !camState.current.dragging) return;
    const dx = e.clientX - camState.current.lastX;
    const dy = e.clientY - camState.current.lastY;
    if (Math.hypot(e.clientX - camState.current.downX, e.clientY - camState.current.downY) > 4) {
      camState.current.moved = true;
    }
    camState.current.lastX = e.clientX;
    camState.current.lastY = e.clientY;

    const c = camState.current;
    const stageW = Math.max(1, stageSizeRef.current.w);
    const stageH = Math.max(1, stageSizeRef.current.h);
    const aspect = stageW / stageH;
    const {
      activeView: curView,
      hasLayers: layersPresent,
      topLayerCeiling: layerCeil,
      halfW: hwNow,
      halfD: hdNow,
    } = liveRef.current;
    const allowLayerZoom = layersPresent && curView !== "top";
    const maxD = computeMaxDist(c.goalPitch, aspect, allowLayerZoom, layerCeil, hwNow, hdNow);

    if (c.dragMode === "pan") {
      const panScale = (c.goalDist * 2 * TAN_HALF_V) / stageH;
      const panRight = -dx * panScale;
      const panFwd = (dy * panScale) / Math.max(0.45, Math.sin(c.pitch));
      const cosY = Math.cos(c.yaw);
      const sinY = Math.sin(c.yaw);
      const [panLimX, panLimZ] = computePanLimit(c.goalDist, maxD, aspect, hwNow, hdNow);
      c.goalTargetX = Math.max(-panLimX, Math.min(panLimX, c.goalTargetX + panRight * cosY - panFwd * sinY));
      c.goalTargetZ = Math.max(-panLimZ, Math.min(panLimZ, c.goalTargetZ - panRight * sinY - panFwd * cosY));
      sceneHooksRef.current.markDirty?.();
      return;
    }

    c.goalYaw -= dx * 0.0075;
    c.goalPitch = Math.max(MIN_PITCH, Math.min(MAX_PITCH, c.goalPitch + dy * 0.0065));
    const nextMaxD = computeMaxDist(c.goalPitch, aspect, allowLayerZoom, layerCeil, hwNow, hdNow);
    c.goalDist = Math.max(MIN_DIST, Math.min(nextMaxD, c.goalDist));
    sceneHooksRef.current.markDirty?.();
  };

  const onPointerUp = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!camState.current.dragging) return;
    const wasClick = !camState.current.moved;
    camState.current.dragging = false;
    if (e.currentTarget.hasPointerCapture(e.pointerId)) {
      e.currentTarget.releasePointerCapture(e.pointerId);
    }
    if (wasClick && e.button === 0 && pinnedMarkerId) {
      selectMarker(null);
    }
  };

  useEffect(() => {
    const stage = stageRef.current;
    if (!stage || !interactive) return;
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey && !e.metaKey && Math.abs(e.deltaY) < 4) return;
      if (e.ctrlKey || e.metaKey) {
        e.preventDefault();
        const aspect = Math.max(0.65, stageSizeRef.current.w / Math.max(1, stageSizeRef.current.h));
        const c = camState.current;
        const {
          activeView: curView,
          hasLayers: layersPresent,
          topLayerCeiling: layerCeil,
          halfW: hwNow,
          halfD: hdNow,
        } = liveRef.current;
        const maxD = computeMaxDist(c.goalPitch, aspect, layersPresent && curView !== "top", layerCeil, hwNow, hdNow);
        const stepScale = Math.max(0.45, c.goalDist / 6.0);
        c.goalDist = Math.max(MIN_DIST, Math.min(maxD, c.goalDist + e.deltaY * 0.009 * stepScale));
        sceneHooksRef.current.markDirty?.();
      }
    };
    stage.addEventListener("wheel", onWheel, { passive: false });
    return () => stage.removeEventListener("wheel", onWheel);
  }, [interactive, isFullscreen]);

  const displayedMarker = resolvedMarkers.find((m) => m.id === displayedMarkerId) ?? null;
  const isDisplayedPinned = Boolean(displayedMarker && displayedMarker.id === pinnedMarkerId);
  const labeledLayers = useMemo(
    () => (showLabels ? activeLayers.filter((l) => Boolean(l.label)) : []),
    [showLabels, activeLayers],
  );

  const rulerTicks = useMemo(() => {
    const steps = 5;
    return Array.from({ length: steps }, (_, i) => {
      const val = Math.round(elevMax - (i / (steps - 1)) * elevSpan);
      return `${val > 0 ? "+" : ""}${val.toLocaleString("en-US")}${unit}`;
    });
  }, [elevMax, elevSpan, unit]);

  const viewOptions: { id: TopoViewPreset; label: string }[] = hasLayers
    ? [
        { id: "3d", label: "3D" },
        { id: "top", label: "TOP" },
        { id: "low", label: "LOW" },
        { id: "stack", label: "STACK" },
      ]
    : [
        { id: "3d", label: "3D" },
        { id: "top", label: "TOP" },
        { id: "low", label: "LOW" },
      ];

  const stageStyle: CSSProperties = {
    height: typeof height === "number" ? `${height}px` : height,
  };

  const selectedMetaLine = useMemo(() => {
    if (!displayedMarker) return null;
    const localVal = Math.round(resolvedSurface.valueAt(displayedMarker.px, displayedMarker.pz));
    const alt = Math.round(displayedMarker.altitude ?? 0);
    if (geoSpec && displayedMarker.lat !== undefined && displayedMarker.lng !== undefined) {
      const total = (localVal + alt).toLocaleString("en-US");
      return `${formatLatLng(displayedMarker.lat, displayedMarker.lng)} · ${total}${unit}`;
    }
    const gridCoords = `${displayedMarker.px >= 0 ? "+" : ""}${displayedMarker.px.toFixed(2)}, ${displayedMarker.pz >= 0 ? "+" : ""}${displayedMarker.pz.toFixed(2)}`;
    if (resolvedSurface.isFlat) {
      return `GRID ${gridCoords} · ALT ${alt >= 0 ? "+" : ""}${alt}${unit}`;
    }
    return `GRID ${gridCoords} · VAL ${localVal.toLocaleString("en-US")}${unit}`;
  }, [displayedMarker, resolvedSurface, geoSpec, unit]);

  const toggleFullscreen = useCallback(() => {
    playSfx("cut");
    setIsFullscreen((prev) => !prev);
  }, []);

  const mapSurface = (
    <div
      className={["eu-tm", isFullscreen ? "eu-tm--fs" : undefined, className].filter(Boolean).join(" ")}
      data-interactive={interactive ? "" : undefined}
      role="region"
      aria-label={ariaLabel}
    >
      {header !== false && (
        <div className="eu-tm-head">
          <div className="eu-tm-title-wrap">
            {header.jp ? <span className="eu-tm-jp">{header.jp}</span> : null}
            <div className="eu-tm-title-stack">
              {header.title ? <span className="eu-tm-title">{header.title}</span> : null}
              {header.subtitle ? <span className="eu-tm-sub">{header.subtitle}</span> : null}
            </div>
          </div>
          <div className="eu-tm-head-right">
            {controls && (
              <div className="eu-tm-views" role="group" aria-label="Camera angle">
                {viewOptions.map((v) => (
                  <button
                    key={v.id}
                    type="button"
                    className="eu-tm-view-btn"
                    aria-pressed={activeView === v.id}
                    onClick={() => pickView(v.id)}
                  >
                    {v.label}
                  </button>
                ))}
              </div>
            )}
            {controls && interactive && (
              <div className="eu-tm-views" role="group" aria-label="Zoom">
                <button
                  type="button"
                  className="eu-tm-view-btn"
                  aria-label="Zoom out"
                  title="Zoom out (Ctrl+scroll)"
                  style={{ padding: "6px 8px" }}
                  onClick={() => zoomBy(1.22)}
                >
                  −
                </button>
                <button
                  type="button"
                  className="eu-tm-view-btn"
                  aria-label="Zoom in"
                  title="Zoom in (Ctrl+scroll)"
                  style={{ padding: "6px 8px" }}
                  onClick={() => zoomBy(0.82)}
                >
                  +
                </button>
              </div>
            )}
            {header.badge ? (
              <span className="eu-tm-badge" data-tone={header.badgeTone ?? "red"} data-bloom="box text">
                {header.badge}
              </span>
            ) : null}
            {fullscreen &&
              (isFullscreen ? (
                <DialogClose
                  className="eu-tm-fs-btn"
                  aria-label="Exit fullscreen"
                  title="Exit fullscreen (Esc)"
                  onClick={() => playSfx("cut")}
                >
                  <CollapseIcon />
                </DialogClose>
              ) : (
                <button
                  type="button"
                  className="eu-tm-fs-btn"
                  aria-label="Open fullscreen"
                  title="Open fullscreen"
                  onClick={toggleFullscreen}
                >
                  <ExpandIcon />
                </button>
              ))}
          </div>
        </div>
      )}

      <div
        ref={stageRef}
        className="eu-tm-stage"
        style={isFullscreen ? undefined : stageStyle}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
        onContextMenu={(e) => {
          if (interactive) e.preventDefault();
        }}
      >
        {webglFailed ? (
          <div className="eu-tm-fallback">WEBGL UNAVAILABLE</div>
        ) : (
          <canvas ref={canvasRef} className="eu-tm-canvas" data-bloom="" aria-hidden="true" />
        )}

        {header === false && (controls || fullscreen) && (
          <div className="eu-tm-floating-views" role="group" aria-label="Viewport controls">
            {controls &&
              viewOptions.map((v) => (
                <button
                  key={v.id}
                  type="button"
                  className="eu-tm-view-btn"
                  aria-pressed={activeView === v.id}
                  onClick={() => pickView(v.id)}
                >
                  {v.label}
                </button>
              ))}
            {controls && interactive && (
              <>
                <button
                  type="button"
                  className="eu-tm-view-btn"
                  aria-label="Zoom out"
                  title="Zoom out (Ctrl+scroll)"
                  style={{ padding: "6px 8px" }}
                  onClick={() => zoomBy(1.22)}
                >
                  −
                </button>
                <button
                  type="button"
                  className="eu-tm-view-btn"
                  aria-label="Zoom in"
                  title="Zoom in (Ctrl+scroll)"
                  style={{ padding: "6px 8px" }}
                  onClick={() => zoomBy(0.82)}
                >
                  +
                </button>
              </>
            )}
            {fullscreen &&
              (isFullscreen ? (
                <DialogClose
                  className="eu-tm-fs-btn"
                  aria-label="Exit fullscreen"
                  title="Exit fullscreen (Esc)"
                  onClick={() => playSfx("cut")}
                >
                  <CollapseIcon />
                </DialogClose>
              ) : (
                <button
                  type="button"
                  className="eu-tm-fs-btn"
                  aria-label="Open fullscreen"
                  title="Open fullscreen"
                  onClick={toggleFullscreen}
                >
                  <ExpandIcon />
                </button>
              ))}
          </div>
        )}

        <div
          className="eu-tm-hud"
          data-has-top-right={hasTopRightChrome ? "" : undefined}
        >
          <svg className="eu-tm-leader-svg" aria-hidden="true">
            <path
              ref={leaderPathRef}
              className="eu-tm-leader-path"
              data-tone={displayedMarker?.tone ?? "red"}
              style={{ opacity: 0 }}
            />
          </svg>

          {/* Compact bare zone labels */}
          {showLabels &&
            resolvedZones.map((z) =>
              z.label ? (
                <span
                  key={z.key}
                  ref={(el) => {
                    if (el) zoneLabelRefs.current.set(z.key, el);
                    else zoneLabelRefs.current.delete(z.key);
                  }}
                  className="eu-tm-route-tag"
                  data-tone={z.tone ?? "red"}
                  style={{ opacity: 0, ...(z.color ? { color: z.color } : undefined) }}
                >
                  {z.label}
                </span>
              ) : null,
            )}

          {/* Quiet top-left stacked layer legend */}
          {labeledLayers.length > 0 && (
            <div className="eu-tm-layer-legend" aria-label="Active layers">
              {[...labeledLayers].reverse().map((layer) => (
                <div
                  key={layer.id}
                  className="eu-tm-layer-item"
                  data-tone={layer.tone ?? (layer.kind === "heatmap" ? "amber" : "mint")}
                >
                  <span
                    className="eu-tm-layer-swatch"
                    style={layer.color ? { background: layer.color } : undefined}
                    aria-hidden="true"
                  />
                  <span>{layer.label}</span>
                </div>
              ))}
            </div>
          )}

          {/* Interactive 3D marker hotspots */}
          {showMarkers &&
            resolvedMarkers.map((m) => {
              const pinned = m.id === pinnedMarkerId;
              const active = m.id === displayedMarkerId;
              return (
                <button
                  key={m.id}
                  ref={(el) => {
                    if (el) markerBtnRefs.current.set(m.id, el);
                    else markerBtnRefs.current.delete(m.id);
                  }}
                  type="button"
                  className="eu-tm-hotspot"
                  data-locked={pinned ? "" : undefined}
                  data-hover={active && !pinned ? "" : undefined}
                  data-tone={m.tone ?? "amber"}
                  aria-pressed={pinned}
                  aria-label={`${m.label}, coordinates ${m.px.toFixed(2)}, ${m.pz.toFixed(2)}`}
                  onPointerEnter={() => {
                    if (tooltip === "hover") setHoveredMarkerId(m.id);
                  }}
                  onPointerLeave={() => {
                    if (tooltip === "hover") {
                      setHoveredMarkerId((prev) => (prev === m.id ? null : prev));
                    }
                  }}
                  onFocus={() => {
                    if (tooltip === "hover") setHoveredMarkerId(m.id);
                  }}
                  onBlur={() => {
                    if (tooltip === "hover") {
                      setHoveredMarkerId((prev) => (prev === m.id ? null : prev));
                    }
                  }}
                  onClick={(e) => {
                    e.stopPropagation();
                    if (tooltip !== false) selectMarker(pinned ? null : m.id);
                  }}
                >
                  {active && <span className="eu-tm-brackets" aria-hidden="true" />}
                </button>
              );
            })}

          {/* Hover / pinned marker tooltip */}
          <div
            ref={calloutRef}
            className="eu-tm-callout"
            data-tone={displayedMarker?.tone ?? "red"}
            data-pinned={isDisplayedPinned ? "" : undefined}
            role="status"
            aria-live="polite"
            style={{ opacity: 0 }}
          >
            {displayedMarker ? (
              <>
                <div className="eu-tm-callout-head">
                  <span className="eu-tm-callout-name">{displayedMarker.label}</span>
                  {isDisplayedPinned ? <span className="eu-tm-callout-tag">PINNED</span> : null}
                </div>
                <div className="eu-tm-callout-meta">{selectedMetaLine}</div>
                {displayedMarker.detail ? (
                  <div className="eu-tm-callout-detail">{displayedMarker.detail}</div>
                ) : null}
              </>
            ) : null}
          </div>

          {elevationRuler && (
            <div className="eu-tm-ruler" aria-hidden="true">
              {rulerTicks.map((t, idx) => (
                <div key={`${t}-${idx}`} className="eu-tm-ruler-tick">
                  <span className="eu-tm-ruler-bar" />
                  <span className="eu-tm-ruler-val">{t}</span>
                </div>
              ))}
            </div>
          )}

          {readouts && readouts.length > 0 && (
            <div className="eu-tm-readouts">
              {readouts.map((r) => (
                <div key={r.label} className="eu-tm-readout-row" data-tone={r.tone}>
                  <span className="eu-tm-readout-k">{r.label}</span>
                  <span className="eu-tm-readout-v">{r.value}</span>
                  {r.progress !== undefined && (
                    <span className="eu-tm-readout-bar" aria-hidden="true">
                      <i style={{ width: `${Math.max(0, Math.min(100, r.progress * 100))}%` }} />
                    </span>
                  )}
                </div>
              ))}
            </div>
          )}

          {telemetry && (
            <div className="eu-tm-telemetry">
              <span ref={telemetryRef}>AZM 022° · ELV 38°</span>
              {geoSpec ? <span> · {formatLatLng(geoSpec.lat, geoSpec.lng)}</span> : null}
              {surfaceStatus === "loading" ? <span> · LOADING…</span> : null}
              {surfaceStatus === "error" ? <span> · ELEVATION UNAVAILABLE</span> : null}
              {surfaceStatus === "idle" && hasLayers ? (
                <span> · {activeLayers.length + 1} LAYERS</span>
              ) : null}
            </div>
          )}

          {/* Subtle status indicator only while loading or offline when telemetry is off */}
          {!telemetry && surfaceStatus !== "idle" && (
            <div className="eu-tm-telemetry">
              {surfaceStatus === "loading" ? "LOADING ELEVATION…" : "ELEVATION UNAVAILABLE"}
            </div>
          )}
        </div>
      </div>

      {footer ? <div className="eu-tm-foot">{footer}</div> : null}
      {isFullscreen && fullscreenFooter ? <div className="eu-tm-fs-footer">{fullscreenFooter}</div> : null}
    </div>
  );

  if (!fullscreen) {
    return mapSurface;
  }

  return (
    <>
      {isFullscreen ? (
        <div
          className="eu-tm-placeholder"
          style={{
            height:
              typeof height === "number" ? `${height + (header !== false ? 56 : 0)}px` : height,
          }}
          aria-hidden="true"
        />
      ) : (
        mapSurface
      )}

      <Dialog open={isFullscreen} onOpenChange={setIsFullscreen}>
        <DialogBackdrop className="eu-dialog-backdrop" />
        <DialogContent className="eu-tm-fs-dialog" data-bloom-cover="">
          <DialogTitle className="sr-only">
            {header !== false && typeof header.title === "string" ? header.title : ariaLabel}
          </DialogTitle>
          {isFullscreen ? mapSurface : null}
        </DialogContent>
      </Dialog>
    </>
  );
}
