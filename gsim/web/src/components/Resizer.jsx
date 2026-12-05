/**
 * A draggable divider between two panels.
 *
 * The three columns used to be hard-coded (`w-64`, flex, `w-[27rem]`) with no
 * way to change them, which is a strange thing to fix in place in a tool whose
 * two side panels are the parts people stare at for different reasons: someone
 * reading a busy console wants it wide, someone building a nested message wants
 * the workspace wide, and neither wanted the same thing ten minutes later.
 *
 * Keyboard-operable on purpose. A separator that only responds to a drag is one
 * more control that exists for mouse users only, and the arrow keys are the
 * obvious binding for a thing whose whole job is "a bit more this way".
 *
 * `side` names the panel being sized: `left`/`right` measure a column from that
 * window edge; `top` measures the panel above within the shared parent, always
 * leaving `min` for the panel below. `value` null means "default split".
 */
import React from 'react';
import { cx } from './ui';

const STEP = 16;

export default function Resizer({ value, min, max = Infinity, onChange, side = 'left', label }) {
  const dragging = React.useRef(false);
  const vertical = side === 'top';

  // A row split has no fixed max: it is whatever the parent's height leaves
  // after the separator itself and the lower panel's minimum.
  const bounded = (element, next) => {
    const limit = vertical
      ? Math.min(max, element.parentElement.clientHeight - element.offsetHeight - min)
      : max;
    return Math.min(limit, Math.max(min, Math.round(next)));
  };

  // Pointer capture rather than window listeners: the pointer keeps reporting
  // to this element even when it leaves it, which is exactly what a drag needs
  // and what a fast drag across the console would otherwise break.
  const onPointerDown = (event) => {
    dragging.current = true;
    event.currentTarget.setPointerCapture(event.pointerId);
  };

  const onPointerMove = (event) => {
    if (!dragging.current) return;
    const element = event.currentTarget;
    const next = vertical
      ? event.clientY - element.parentElement.getBoundingClientRect().top
      : side === 'left' ? event.clientX : window.innerWidth - event.clientX;
    onChange(bounded(element, next));
  };

  const onPointerUp = (event) => {
    dragging.current = false;
    event.currentTarget.releasePointerCapture?.(event.pointerId);
  };

  // Measured, not read from `value`: a row split at its default has no value.
  const nudge = (element, delta) => {
    const current = vertical ? element.previousElementSibling.offsetHeight : value;
    onChange(bounded(element, current + delta));
  };

  return (
    <div
      role="separator"
      aria-orientation={vertical ? 'horizontal' : 'vertical'}
      aria-label={label}
      aria-valuenow={value ?? undefined}
      aria-valuemin={min}
      aria-valuemax={Number.isFinite(max) ? max : undefined}
      tabIndex={0}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerUp}
      onDoubleClick={() => onChange(null)}
      onKeyDown={(event) => {
        // Grows the panel this separator belongs to, whichever side it is on,
        // so "right arrow widens the thing on the right" always holds.
        const element = event.currentTarget;
        const [less, more] = vertical
          ? ['ArrowUp', 'ArrowDown']
          : side === 'left' ? ['ArrowLeft', 'ArrowRight'] : ['ArrowRight', 'ArrowLeft'];
        if (event.key === less) { event.preventDefault(); nudge(element, -STEP); }
        if (event.key === more) { event.preventDefault(); nudge(element, STEP); }
        if (event.key === 'Home') { event.preventDefault(); onChange(null); }
      }}
      title={`${label} — drag, or use the arrow keys. Double-click to reset.`}
      className={cx(
        'group relative z-10 shrink-0 touch-none bg-slate-800',
        vertical ? 'h-1 cursor-row-resize' : 'w-1 cursor-col-resize',
        'transition-colors hover:bg-sky-600 focus:outline-none focus-visible:bg-sky-500',
      )}
    >
      {/* A 1px target is unhittable, so the grab area is widened without moving
          anything: the visible line stays a hairline between panels. */}
      <span
        className={cx(
          'absolute block',
          vertical ? 'inset-x-0 -top-1 -bottom-1' : 'inset-y-0 -left-1 -right-1',
        )}
      />
    </div>
  );
}
