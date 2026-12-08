// Measure label text in its real font and cut it with an ellipsis to fit a width. Character counts overflow on caps.
// 6% headroom covers the fallback font measured before Inter has loaded.
const CANVAS = typeof document !== 'undefined' ? document.createElement('canvas').getContext('2d') : null
export const textW = (t, font) => {
  if (!CANVAS) return String(t).length * 7.5
  CANVAS.font = font
  return CANVAS.measureText(String(t)).width * 1.06
}
export function fit(t, maxPx, font) {
  t = String(t ?? '')
  if (maxPx <= 0) return ''
  if (textW(t, font) <= maxPx) return t
  let lo = 0, hi = t.length
  while (lo < hi) { const m = (lo + hi + 1) >> 1; if (textW(t.slice(0, m) + '…', font) <= maxPx) lo = m; else hi = m - 1 }
  return t.slice(0, lo) + '…'
}
