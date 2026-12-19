/**
 * Shared UI primitives.
 *
 * The design system lives here rather than being re-typed as class strings in
 * every panel: one definition of what a button, input or panel looks like, so
 * the surfaces stay consistent and a token change is a one-line edit.
 *
 * Palette: slate-950 app ground, slate-900 panels, slate-800 raised/hover,
 * slate-700/800 borders. Sky is the interactive accent (focus, primary
 * actions); emerald means "live" (running connections, inbound messages).
 */
import React from 'react';

export function cx(...parts) {
  return parts.filter(Boolean).join(' ');
}

/**
 * UDP's "server"/"client" names its socket role, not the traffic direction --
 * confusing here specifically because the roles don't map to intuition.
 * Confirmed against `core/connections/udp.py`: a client has `remote_addr`
 * set at `_do_start` and can send immediately, while a server only learns a
 * peer address from its first inbound datagram (`_remember_peer`) -- so the
 * client is the one that sends first and the server the one that starts out
 * waiting to receive. Everywhere UDP's side is displayed, it reads as what
 * it does (Sender/Receiver) with the socket role kept alongside for anyone
 * who already thinks in those terms. TCP and DDS keep their own vocabulary
 * (client/server, publisher/subscriber) unchanged -- this relabeling is
 * UDP-specific.
 */
const UDP_SIDE_LABELS = { client: 'Sender (Client)', server: 'Receiver (Server)' };
export function sideLabel(protocol, side) {
  if (protocol === 'udp') return UDP_SIDE_LABELS[side] ?? side;
  return side;
}

/* ------------------------------------------------------------------ */
/* Surfaces                                                            */
/* ------------------------------------------------------------------ */
export function Panel({ className, children, ...rest }) {
  return (
    <section
      className={cx('flex min-h-0 flex-col bg-slate-900', className)}
      {...rest}
    >
      {children}
    </section>
  );
}

/**
 * `rank` is the difference between the panel you are working in and the panels
 * you are picking things out of. Every header used to be the same 11px
 * uppercase slate-400 -- Connections, Messages, Behaviours, Compose, Sent and
 * Received all reading as equals -- so nothing in the type said where the
 * workspace was, and the empty centre read as a void rather than as the panel
 * waiting for input.
 */
const HEADER_RANKS = {
  rail: 'text-body text-slate-400',
  workspace: 'text-body text-slate-200',
};

export function PanelHeader({ title, icon: Icon, count, children, className, rank = 'rail', ...rest }) {
  return (
    <header
      className={cx(
        'flex h-9 shrink-0 items-center gap-2 border-b border-slate-800 px-3',
        className,
      )}
      {...rest}
    >
      {Icon && <Icon size={14} className={rank === 'workspace' ? 'text-slate-400' : 'text-slate-500'} />}
      <h2 className={cx('font-semibold', HEADER_RANKS[rank])}>
        {title}
      </h2>
      {count !== undefined && (
        <span className="rounded bg-slate-800 px-1.5 py-px font-mono text-meta text-slate-400">
          {count}
        </span>
      )}
      <div className="ml-auto flex items-center gap-1">{children}</div>
    </header>
  );
}

/* ------------------------------------------------------------------ */
/* Buttons                                                             */
/* ------------------------------------------------------------------ */
const BUTTON_VARIANTS = {
  default:
    'bg-slate-800 text-slate-200 hover:bg-slate-700 border border-slate-700 hover:border-slate-600',
  primary:
    'bg-sky-600 text-white hover:bg-sky-700 border border-sky-500/60 shadow-sm shadow-sky-950/40',
  ghost: 'text-slate-400 hover:text-slate-100 hover:bg-slate-800 border border-transparent',
  // Quiet until pointed at: a red, filled trash can was the loudest thing in
  // every header it sat in, while the actions beside it were ghosts.
  danger:
    'text-slate-400 hover:bg-rose-950/60 hover:text-rose-300 border border-transparent hover:border-rose-900',
};

export function Button({ variant = 'default', icon: Icon, className, children, ...rest }) {
  return (
    <button
      type="button"
      className={cx(
        'inline-flex items-center justify-center gap-1.5 rounded-md px-2.5 py-1.5',
        'text-body font-medium transition-colors duration-100',
        'focus:outline-none focus-visible:ring-2 focus-visible:ring-sky-500/70',
        'disabled:pointer-events-none disabled:opacity-40',
        BUTTON_VARIANTS[variant],
        className,
      )}
      {...rest}
    >
      {Icon && <Icon size={14} strokeWidth={2} />}
      {children}
    </button>
  );
}

/** Square icon-only button. `title` doubles as the accessible label. */
export function IconButton({ icon: Icon, title, variant = 'ghost', className, ...rest }) {
  return (
    <button
      type="button"
      title={title}
      aria-label={title}
      className={cx(
        'inline-flex h-7 w-7 items-center justify-center rounded-md transition-colors duration-100',
        'focus:outline-none focus-visible:ring-2 focus-visible:ring-sky-500/70',
        'disabled:pointer-events-none disabled:opacity-30',
        BUTTON_VARIANTS[variant],
        className,
      )}
      {...rest}
    >
      <Icon size={15} strokeWidth={2} />
    </button>
  );
}

/* ------------------------------------------------------------------ */
/* Form controls                                                       */
/* ------------------------------------------------------------------ */
const CONTROL = cx(
  'w-full rounded-md border border-control bg-slate-950/60 px-2.5 py-1.5',
  'text-body text-slate-100 placeholder:text-slate-600',
  'transition-colors duration-100',
  'hover:border-slate-600',
  'focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500/40',
  'disabled:cursor-not-allowed disabled:bg-slate-900 disabled:text-slate-500',
);

/** The id a `Field` gives its control, so its label points at it. */
const FieldId = React.createContext(undefined);

export function Input({ className, ...rest }) {
  return <input id={React.useContext(FieldId)} className={cx(CONTROL, 'font-mono', className)} {...rest} />;
}

/**
 * An Input for filesystem paths, abbreviated while idle.
 *
 * A browsed structures path is long and front-loaded with the least useful part
 * (`C:\Projects\Rapat\rapay\core\IRS\...`), so in a narrow field the only thing
 * visible is the part that never varies. This shows the tail while the field is
 * idle and the REAL value the moment it is focused -- so clicking in, Ctrl+A and
 * copy all yield the complete path, and the value handed to the server is
 * always untouched.
 *
 * Deliberately not a formatting of the value itself: the path is what core
 * resolves and what a saved config stores, so it must survive a round trip
 * through this field byte for byte.
 */
export function PathInput({ value, className, onFocus, onBlur, ...rest }) {
  const [focused, setFocused] = React.useState(false);
  const text = String(value ?? '');
  return (
    <input
      id={React.useContext(FieldId)}
      className={cx(CONTROL, 'font-mono', className)}
      // `title` covers the hover case; focus covers select/copy.
      title={text || undefined}
      value={focused ? text : abbreviatePath(text)}
      onFocus={(event) => { setFocused(true); onFocus?.(event); }}
      onBlur={(event) => { setFocused(false); onBlur?.(event); }}
      {...rest}
    />
  );
}

/** `…\Structures\Tiful\tiful_to_dtu.py` -- the last few segments, which are the
 *  ones that identify the file. Left alone if it is already short, or if it is
 *  a dotted module name rather than a path. */
export function abbreviatePath(text, segments = 3) {
  if (!text || text.length <= 40) return text;
  const separator = text.includes('\\') ? '\\' : '/';
  const parts = text.split(separator).filter(Boolean);
  if (parts.length <= segments) return text;
  return `…${separator}${parts.slice(-segments).join(separator)}`;
}

export function Select({ className, children, ...rest }) {
  return (
    <select id={React.useContext(FieldId)} className={cx(CONTROL, 'cursor-pointer appearance-none pr-7', className)} {...rest}>
      {children}
    </select>
  );
}

/** Label + one control + optional hint. The label is linked to the control; pass
 *  `htmlFor` only when the control sets its own `id`. */
export function Field({ label, type, hint, htmlFor, children, className }) {
  const ownId = React.useId();
  const id = htmlFor ?? ownId;
  return (
    <div className={cx('flex min-w-0 flex-1 flex-col gap-1', className)}>
      {label && (
        <label
          htmlFor={id}
          className="flex items-baseline gap-1.5 text-body font-medium text-slate-300"
        >
          {label}
          {type && <span className="font-mono text-meta text-slate-500">{type}</span>}
        </label>
      )}
      <FieldId.Provider value={id}>{children}</FieldId.Provider>
      {hint && <span className="text-meta text-slate-500">{hint}</span>}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Indicators                                                          */
/* ------------------------------------------------------------------ */
/**
 * `pending` is the third state between off and on: started, but with nothing
 * actually on the other end yet -- a TCP client retrying a refused connection,
 * a server with no peer dialled in. It only means anything when `on` is also
 * true; a stopped connection is just off, however it was left. Amber rather
 * than a third boolean because amber already means exactly this everywhere
 * else in the app (a behaviour running short of its rate, an armed filter) --
 * "armed, but not yet doing the thing it's for".
 */
export function StatusDot({ on, pending, className }) {
  return (
    <span
      className={cx(
        'inline-block h-2 w-2 shrink-0 rounded-full transition-colors',
        // Pending is hollow so it differs from running by shape, not only hue.
        !on
          ? 'bg-slate-600'
          : pending ? 'border-[1.5px] border-amber-400 dot-pending' : 'bg-emerald-400 dot-live',
        className,
      )}
    />
  );
}

const BADGE_TONES = {
  slate: 'bg-slate-800 text-slate-300 ring-slate-700',
  sky: 'bg-sky-500/15 text-sky-300 ring-sky-500/30',
  emerald: 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30',
  rose: 'bg-rose-500/15 text-rose-300 ring-rose-500/30',
  amber: 'bg-amber-500/15 text-amber-300 ring-amber-500/30',
};

export function Badge({ tone = 'slate', className, children }) {
  return (
    <span
      className={cx(
        'inline-flex items-center gap-1 rounded px-1.5 py-px',
        'font-mono text-meta font-medium ring-1 ring-inset',
        BADGE_TONES[tone],
        className,
      )}
    >
      {children}
    </span>
  );
}

/** An on/off switch; `label` is its accessible name. */
export function Switch({ on, label, onClick }) {
  return (
    <button
      type="button" role="switch" aria-checked={on} aria-label={label} onClick={onClick}
      className={cx(
        'relative h-5 w-9 rounded-full border transition-colors',
        on ? 'border-emerald-600 bg-emerald-600/70' : 'border-slate-600 bg-slate-800',
      )}
    >
      <span
        className={cx(
          'absolute top-0.5 h-3.5 w-3.5 rounded-full bg-slate-100 transition-all',
          on ? 'left-[1.1rem]' : 'left-0.5',
        )}
      />
    </button>
  );
}

export function EmptyState({ icon: Icon, children }) {
  return (
    <div className="flex flex-1 flex-col items-center justify-center gap-2 p-6 text-center">
      {Icon && <Icon size={22} className="text-slate-700" />}
      <p className="max-w-[22rem] text-body text-slate-500">{children}</p>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Dense field row                                                     */
/* ------------------------------------------------------------------ */
/**
 * Label on the left, control on the right.
 *
 * `chars` (`controlChars` in lib/schema.js) is the narrowest the control may
 * get. Text and padding step up once the enclosing `@container` is wide. The
 * label's tooltip is its full name and `type`. Must sit inside a `LeafGrid`.
 */
const PAIR_GAP = 12;      // gap-x-3, between a label and its box and between pairs
const ROW_PADDING = 12;   // FieldRow's px-1.5, both sides
const LABEL_MAX = 256;    // the fit-content(16rem) below

/** How wide a row's label and box want to be, whatever the grid gave them. A box
 *  counts its longest option, so picking one never needs more columns' room. */
function naturalWidths(row) {
  const [label, box] = row.children;
  const { minWidth, maxWidth } = getComputedStyle(box);
  const select = box.querySelector('select');
  const texts = select ? Array.from(select.options, (option) => option.text)
    : box.querySelector('input') ? [] : [box.textContent];
  const longest = Math.max(0, ...texts.map((text) => text.length)) * 7.2 + 36;
  const parts = Array.from(label.children, (part) => part.scrollWidth);
  return {
    label: Math.min(LABEL_MAX, parts.reduce((sum, width) => sum + width, 6 * (parts.length - 1))),
    box: Math.min(parseFloat(maxWidth), Math.max(parseFloat(minWidth), longest)),
  };
}

/** The most label/box pairs that fit across `width`, each column as wide as its widest row. */
function pairsThatFit(rows, width) {
  for (let count = rows.length; count > 1; count -= 1) {
    let total = PAIR_GAP * (count - 1);
    for (let column = 0; column < count; column += 1) {
      const cells = rows.filter((_, index) => index % count === column);
      total += Math.max(...cells.map((cell) => cell.label)) + PAIR_GAP
        + Math.max(...cells.map((cell) => cell.box)) + ROW_PADDING;
    }
    if (total <= width) return count;
  }
  return 1;
}

/** The grid `FieldRow`s sit in: as many aligned label/box pairs across as fit.
 *  Recounted when the grid's width changes, never while a value is typed. */
export function LeafGrid({ children }) {
  const ref = React.useRef(null);
  const [pairs, setPairs] = React.useState(1);

  React.useLayoutEffect(() => {
    const grid = ref.current;
    const fit = () => setPairs(pairsThatFit(Array.from(grid.children, naturalWidths), grid.clientWidth));
    fit();
    const observer = new ResizeObserver(fit);
    observer.observe(grid);
    return () => observer.disconnect();
  }, []);

  return (
    <div
      ref={ref}
      className="grid min-w-0 flex-1 justify-start gap-x-3"
      style={{ gridTemplateColumns: `repeat(${pairs}, fit-content(16rem) max-content)` }}
    >
      {children}
    </div>
  );
}

export function FieldRow({
  label, type, hint, htmlFor, chars = 10, children, onPointerEnter, onPointerLeave, active, rowRef,
}) {
  return (
    // Two cells of the enclosing `LeafGrid` (subgrid), so labels and boxes line up
    // and the row is only as wide as its longest label plus its widest box.
    <div
      ref={rowRef}
      onMouseEnter={onPointerEnter}
      onMouseLeave={onPointerLeave}
      className={cx(
        'col-span-2 grid grid-cols-subgrid items-center gap-x-3 rounded-md px-1.5 py-[3px] @4xl:py-1.5',
        'transition-colors duration-75',
        active ? 'bg-sky-500/10' : 'hover:bg-slate-800/40',
      )}
    >
      <label
        htmlFor={htmlFor}
        title={type ? `${label} · ${type}` : label}
        className="flex min-w-0 items-baseline gap-1.5 text-body font-medium text-slate-300"
      >
        {/* The NAME must survive a narrow column, so the hint gives up space first. */}
        <span className="truncate">{label}</span>
        {hint && (
          <span className="shrink-[6] truncate text-meta font-normal text-slate-500">{hint}</span>
        )}
      </label>
      {/* `field-sizing` grows a box only when a long value is typed, up to the cap. */}
      <div className="min-w-0 max-w-[32ch] [&_input]:[field-sizing:content] [&_select]:[field-sizing:content]" style={{ minWidth: `${chars}ch` }}>
        {children}
      </div>
    </div>
  );
}

/**
 * A read-only field's value, as data rather than as a disabled input.
 *
 * Boxed like the compose controls so each value visibly belongs to its label,
 * but without hover/focus styling, since there is nothing to interact with.
 * Shows exactly one representation of the value: the decoded one.
 */
export function ValueCell({ text, title }) {
  return (
    <div
      title={title}
      className="tnum truncate rounded-md border border-slate-700 bg-slate-950/60 px-2 py-1 font-mono text-body text-slate-100 @4xl:py-1.5"
    >
      {text}
    </div>
  );
}
