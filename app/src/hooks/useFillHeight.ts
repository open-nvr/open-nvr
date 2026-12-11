import { useLayoutEffect, useRef, useState } from 'react'

/**
 * Height that makes an element reach the bottom of the window from where it
 * starts, so a page can keep its header in view and scroll only its body.
 * Re-measured when the window resizes or anything above it changes size
 * (a banner appearing, the top bar wrapping).
 */
export function useFillHeight<T extends HTMLElement>(bottomGap = 16, minHeight = 320) {
  const ref = useRef<T>(null)
  const [height, setHeight] = useState<number | null>(null)
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    const measure = () => {
      const top = el.getBoundingClientRect().top + window.scrollY
      setHeight(Math.max(minHeight, Math.floor(window.innerHeight - top - bottomGap)))
    }
    measure()
    // Watch the containers, not only <body>: a banner appearing above grows
    // <main> while <body> (height: 100%) keeps its size.
    const ro = new ResizeObserver(measure)
    ro.observe(document.body)
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) ro.observe(p)
    for (let s = el.previousElementSibling; s; s = s.previousElementSibling) ro.observe(s)
    window.addEventListener('resize', measure)
    return () => { ro.disconnect(); window.removeEventListener('resize', measure) }
  }, [bottomGap, minHeight])
  return { ref, height }
}
