import { useEffect, useRef, useState } from 'react';

// Counts smoothly to the new value on mount and on updates. Respects
// prefers-reduced-motion and exposes the final value to assistive tech.
export default function AnimatedNumber({ value = 0, className = '' }) {
  const target = Number.isFinite(Number(value)) ? Number(value) : 0;
  const [display, setDisplay] = useState(0);
  const displayRef = useRef(0);

  useEffect(() => {
    const reduceMotion =
      typeof window !== 'undefined' &&
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (reduceMotion) {
      displayRef.current = target;
      setDisplay(target);
      return undefined;
    }
    const from = displayRef.current;
    if (from === target) {
      setDisplay(target);
      return undefined;
    }
    const duration = 620;
    let frame = 0;
    const start = performance.now();
    const tick = (now) => {
      const progress = Math.min(1, (now - start) / duration);
      const eased = 1 - (1 - progress) ** 3;
      const next = from + (target - from) * eased;
      displayRef.current = next;
      setDisplay(next);
      if (progress < 1) {
        frame = requestAnimationFrame(tick);
      } else {
        displayRef.current = target;
        setDisplay(target);
      }
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [target]);

  return (
    <span className={`animated-number ${className}`.trim()}>
      <span aria-hidden="true">{Math.round(display)}</span>
      <span className="sr-only">{target}</span>
    </span>
  );
}
