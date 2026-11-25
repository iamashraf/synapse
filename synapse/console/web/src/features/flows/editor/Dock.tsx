import { useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from 'react';
import { IconButton } from '@/ui';
import { messages } from '../messages';
import './Chrome.css';

const STEP = 16;
/** The width tokens (--dock-w, --dock-min, --dock-max) are the source; the numbers only cover a page without styles. */
const token = (name: string, fallback: number) => parseFloat(getComputedStyle(document.documentElement).getPropertyValue(name)) || fallback;

/** The side panel: one at a time, right of the canvas. A separator on its left edge resizes it (drag, or Left and Right keys). */
export function Dock({ label, onClose, children }: { readonly label: string; readonly onClose: () => void; readonly children: ReactNode }) {
  const root = useRef<HTMLElement>(null);
  const min = token('--dock-min', 280);
  const max = token('--dock-max', 480);
  const [width, setWidth] = useState<number>(() => token('--dock-w', 320));
  const set = (next: number) => { setWidth(Math.min(max, Math.max(min, Math.round(next)))); };
  const drag = (event: PointerEvent<HTMLDivElement>) => {
    if (event.buttons !== 1 || root.current === null) return;
    set(root.current.getBoundingClientRect().right - event.clientX);
  };
  const key = (event: KeyboardEvent) => {
    const next = event.key === 'ArrowLeft' ? width + STEP : event.key === 'ArrowRight' ? width - STEP : event.key === 'Home' ? min : event.key === 'End' ? max : undefined;
    if (next === undefined) return;
    event.preventDefault();
    set(next);
  };
  return (
    <section ref={root} className="flows-dock" aria-label={label} style={{ width }}>
      <div
        className="flows-dock-sep"
        role="separator"
        aria-orientation="vertical"
        aria-label={messages.editor.dock.resize}
        aria-valuemin={min}
        aria-valuemax={max}
        aria-valuenow={width}
        tabIndex={0}
        onPointerDown={(event) => { event.currentTarget.setPointerCapture(event.pointerId); }}
        onPointerMove={drag}
        onKeyDown={key}
      />
      <div className="flows-dock-head">
        <IconButton icon="x" label={messages.editor.dock.close} onClick={onClose} />
      </div>
      <div className="flows-dock-body">{children}</div>
    </section>
  );
}
