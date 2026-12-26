import { useId, useRef, type PointerEvent } from "react";
import styles from "./SalonMark.module.css";

const outline = "M0 0 C-30 -54 -120 -126 0 -276 C120 -126 30 -54 0 0Z";
const petals = Array.from({ length: 8 }, (_, i) => i);

export function SalonMark() {
  const id = useId();
  const flower = useRef<HTMLDivElement>(null);
  const light = useRef<HTMLDivElement>(null);
  const bounds = useRef<DOMRect | null>(null);

  function tilt(event: PointerEvent<HTMLDivElement>) {
    if (!bounds.current || !flower.current || !light.current) return;
    const { left, top, width, height } = bounds.current;
    const x = (event.clientX - left) / width - 0.5;
    const y = (event.clientY - top) / height - 0.5;
    flower.current.style.transform = `rotateX(${-y * 17}deg) rotateY(${x * 19}deg) rotateZ(${x * 6}deg)`;
    light.current.style.transform = `translate(${x * 110}%, ${y * 110}%)`;
  }
  function reset() {
    bounds.current = null;
    flower.current?.style.removeProperty("transform");
    light.current?.style.removeProperty("transform");
  }

  return (
    <div
      className="salonMark"
      aria-hidden="true"
      onPointerEnter={(event) => {
        if (event.pointerType === "mouse" && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
          bounds.current = event.currentTarget.getBoundingClientRect();
          tilt(event);
        }
      }}
      onPointerMove={tilt}
      onPointerLeave={reset}
      onPointerCancel={reset}
    >
      <svg width="0" height="0" className={styles.defs}>
        <defs>
          <linearGradient id={id + "-silk"} x1="0" y1="0" x2="1" y2=".24">
            <stop stopColor="#b5ecff" stopOpacity=".62" />
            <stop offset=".18" stopColor="#81d6ff" stopOpacity=".19" />
            <stop offset=".53" stopColor="#376cff" stopOpacity=".04" />
            <stop offset=".8" stopColor="#e9ddff" stopOpacity=".18" />
            <stop offset="1" stopColor="#ffffff" stopOpacity=".75" />
          </linearGradient>
          <linearGradient id={id + "-thread"} x1=".05" y1="0" x2=".8" y2=".95">
            <stop stopColor="#abf5ff" stopOpacity=".53" />
            <stop offset=".36" stopColor="#e0edff" stopOpacity=".8" />
            <stop offset=".61" stopColor="#f8f2ff" stopOpacity=".38" />
            <stop offset=".92" stopColor="white" />
          </linearGradient>
          <g id={id + "-petal"}>
            <path d={outline} fill={`url(#${id}-silk)`} stroke="#e0f9ff" strokeOpacity=".85" strokeWidth="1.25" />
            <g stroke={`url(#${id}-thread)`} fill="none">
              {Array.from({ length: 22 }, (_, i) => (
                <path
                  key={i}
                  d={outline}
                  transform={`rotate(${(i + 1) * 0.74}) scale(${1 - (i + 1) * 0.029})`}
                  strokeWidth="1.04"
                />
              ))}
            </g>
          </g>
        </defs>
      </svg>
      <div className={styles.focus}>
        <div className={styles.light} ref={light} />
        <div className={styles.scene}>
          <div className={styles.flower} ref={flower}>
            {[false, true].map((inner) => (
              <div className={inner ? styles.inner : styles.outer} key={String(inner)}>
                {petals.map((i) => (
                  <div className={styles.spoke} key={i} style={{ transform: `rotateZ(${i * 45}deg)` }}>
                    <svg
                      className={styles.petal}
                      viewBox="-110 -280 220 280"
                      style={{ animationDelay: `${(inner ? 80 : 210) + (i % 4) * 55}ms` }}
                    >
                      <use href={`#${id}-petal`} />
                    </svg>
                  </div>
                ))}
              </div>
            ))}
          </div>
        </div>
      </div>
      <strong className={styles.name}>Вай Тай</strong>
    </div>
  );
}
