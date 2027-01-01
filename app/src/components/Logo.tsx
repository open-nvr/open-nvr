// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The OpenNVR wordmark, drawn inline rather than as <img src=".svg">.
// The file had "Open" filled pure white, and an <img> cannot see the
// app's theme — so on the light theme's grey top bar the word all but
// vanished. Inline, "Open" takes the current text colour and follows
// the theme; "NVR" keeps the brand blue.
//
// `tight` crops the drawing to the word itself. The full 200×60 box
// leaves ~35% of its width blank after "NVR", which a phone's top bar
// cannot spare. Drawn 24 px tall, the tight box shows the word at the
// same size as the full box at 40 px. If squeezed narrower than its
// natural width, the word scales down from the left edge.
export function Logo({ className, style, tight = false }: { className?: string; style?: React.CSSProperties; tight?: boolean }) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox={tight ? '18 14 136 36' : '0 0 200 60'}
      preserveAspectRatio={tight ? 'xMinYMid meet' : undefined}
      role="img"
      // i18n-ignore: the product name
      aria-label="OpenNVR"
      className={className}
      // Inline SVG text inherits CSS text-transform, and the top bar is
      // `uppercase` — without this the wordmark renders as OPENNVR.
      style={{ textTransform: 'none', letterSpacing: 'normal', ...style }}
    >
      <text x="20" y="40" fontFamily="Arial, sans-serif" fontWeight="bold" fontSize="28" fill="currentColor">
        Open<tspan fill="#3b8fe0">NVR</tspan>{/* i18n-ignore: the wordmark */}
      </text>
    </svg>
  )
}
