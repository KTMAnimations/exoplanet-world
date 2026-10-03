"use client";

import { useId } from "react";

const observed = [
  [0, 30], [2, 29], [4, 32], [6, 30], [8, 33], [10, 31], [12, 34],
  [14, 35], [16, 39], [18, 43], [20, 50], [22, 55], [24, 59], [26, 61],
  [28, 63], [30, 62], [32, 64], [34, 61], [36, 62], [38, 60], [40, 61],
  [42, 59], [44, 56], [46, 51], [48, 44], [50, 38], [52, 34], [54, 32],
  [56, 31], [58, 29], [60, 30], [62, 28], [64, 31], [66, 29], [68, 30],
];

const model =
  "M28,61 C80,61 107,61 132,64 C151,67 164,86 181,97 C214,108 344,108 377,97 C395,85 406,67 426,64 C452,61 487,61 522,61";

export function LightCurve({ compact = false }: { compact?: boolean }) {
  const gradientId = useId();

  return (
    <div className={compact ? "curve curve--compact" : "curve"}>
      <svg
        viewBox="0 0 550 160"
        role="img"
        aria-label="Normalized flux light curve for HATS-43 b showing a clear transit"
      >
        <defs>
          <linearGradient id={gradientId} x1="0" x2="0" y1="0" y2="1">
            <stop offset="0" stopColor="#b8ff65" stopOpacity="0.18" />
            <stop offset="1" stopColor="#b8ff65" stopOpacity="0" />
          </linearGradient>
        </defs>
        {[28, 62, 96, 130].map((y) => (
          <line className="curve__grid" key={`y-${y}`} x1="28" x2="522" y1={y} y2={y} />
        ))}
        {[28, 127, 226, 325, 424, 522].map((x) => (
          <line className="curve__grid" key={`x-${x}`} x1={x} x2={x} y1="20" y2="136" />
        ))}
        <path d={`${model} L522,136 L28,136 Z`} fill={`url(#${gradientId})`} />
        <path className="curve__model" d={model} />
        {observed.map(([x, y], index) => {
          const plotX = 28 + (x / 68) * 494;
          const plotY = 18 + y * 1.42;
          return (
            <g key={`${x}-${y}`}>
              <line className="curve__error" x1={plotX} x2={plotX} y1={plotY - 4} y2={plotY + 4} />
              <circle
                className={index % 3 === 0 ? "curve__point curve__point--bright" : "curve__point"}
                cx={plotX}
                cy={plotY}
                r="2.15"
              />
            </g>
          );
        })}
        {!compact && (
          <>
            <text className="curve__axis-label" x="275" y="156" textAnchor="middle">
              HOURS FROM MID-TRANSIT
            </text>
            <text className="curve__tick" x="28" y="148">−2</text>
            <text className="curve__tick" x="274" y="148" textAnchor="middle">0</text>
            <text className="curve__tick" x="522" y="148" textAnchor="end">+2</text>
          </>
        )}
      </svg>
    </div>
  );
}
