/**
 * Inspector -- one panel, two modes.
 *
 *   compose  a message picked in the workspace  -> editable card form
 *   inspect  a log line picked in the console   -> read-only decode
 *
 * Both render through the same recursive `FieldRenderer`, so an inbound message
 * displays with exactly the structure its form would have had -- but its leaves
 * render as VALUES rather than as disabled inputs. Read-only used to mean the
 * compose form with `disabled` on it: greyed-out text boxes one per field, and
 * an enum that kept its dropdown chevron. A decode is a read-out, so it reads
 * as one.
 *
 * Both modes also carry the byte ruler, which is the whole point of the panel:
 * the payload's actual bytes, lighting up with whichever field you are pointing
 * at. See `ByteRuler.jsx`.
 */
import React, { useEffect, useMemo, useState } from 'react';
import {
  AlertCircle, ArrowDownLeft, ArrowUpRight, ChevronDown, ChevronUp, FileJson, Loader2, MousePointerClick,
  Repeat, RotateCcw, Send,
} from 'lucide-react';
import { FieldFocus, FieldList } from './FieldRenderer';
import ByteRuler from './ByteRuler';
import { Badge, Button, EmptyState, IconButton, Panel, PanelHeader, cx } from './ui';
import { countInvalid, defaultPayload } from '../lib/schema';
import { encodePayload } from '../lib/bytes';
import { formatTime, hex, hexTitle } from '../lib/format';
import { readPref, writePref } from '../lib/prefs';
import { api } from '../api';

/**
 * Message header block -- top-left of the panel in both modes.
 *
 * Puts the routing facts (who it goes to / came from) next to the wire facts
 * (unitCode, opCode, length) in one place, so the thing that identifies a
 * message on the wire is visible while you build or read it.
 *
 * Codes show as HEX only. They used to print both bases at once
 * (`0x1003 · 4099`), permanently, in the densest strip on the panel -- but the
 * IRS documents and every log row in the app speak hex, and the decimal is for
 * a lookup that happens rarely. It is one hover away instead.
 *
 * `length` is the payload size only -- the framing header core prepends is
 * separate and not something the user controls, which is also why the ruler
 * below does not draw it.
 */
function HeaderBlock({ title, peer, doc, unitCode, opCode, length, aside, children }) {
  return (
    <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3">
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
            {/* A DDS topic shows its full name here; lists elsewhere show the short label. */}
            <h3 className="text-title font-semibold text-slate-100">{typeof opCode === 'string' ? opCode : title}</h3>
            {peer}
          </div>
          {doc && <p className="mt-0.5 text-body leading-snug text-slate-500">{doc}</p>}
        </div>
        {aside && <div className="flex shrink-0 items-baseline gap-3">{aside}</div>}
      </div>

      {/* A DDS route key is a topic name, already the title; a DDS unit has no
          unit code and its CDR size is Connext's business -- nothing to show. */}
      {typeof opCode !== 'string' && (
        <dl className="mt-2.5 flex flex-wrap items-center gap-x-4 gap-y-1.5 border-t border-slate-800 pt-2.5">
          <HeaderStat label="unitCode" value={hex(unitCode, 2)} title={hexTitle(unitCode, 'unitCode')} />
          <HeaderStat label="opCode" value={hex(opCode)} title={hexTitle(opCode, 'opCode')} />
          {length !== null && (
            <HeaderStat label="Length" value={`${length} B`} title="Payload size, excluding core's framing header" />
          )}
        </dl>
      )}

      {children && <div className="mt-2.5 border-t border-slate-800 pt-2.5">{children}</div>}
    </div>
  );
}

function HeaderStat({ label, value, title }) {
  return (
    <div className="flex items-baseline gap-1.5" title={title}>
      <dt className="text-meta font-medium text-slate-500">{label}</dt>
      <dd className="tnum font-mono text-body text-slate-200">{value}</dd>
    </div>
  );
}

/** A labelled fact in the header block's second row. */
function HeaderFact({ label, value, title, className }) {
  return (
    <div className="flex min-w-0 items-baseline gap-1.5">
      <span className="shrink-0 text-meta font-medium text-slate-500">
        {label}
      </span>
      <span className={cx('truncate font-mono text-body text-slate-200', className)} title={title}>
        {value}
      </span>
    </div>
  );
}

/**
 * The byte ruler and the field form share one "which field is lit" value.
 *
 * Held here rather than in either of them because both read and both write it:
 * the form sets it on hover and focus, the ruler sets it on hover, and each has
 * to react to the other's.
 */
function ByteScope({ schema, payload, children }) {
  const [activePath, setActivePath] = useState(null);
  // Collapsed by default; the key is new so that default reaches everyone once.
  const [open, setOpen] = useState(() => readPref('byteView.open', false));
  // A DDS topic travels as CDR, not as the IRS layout `encodePayload`
  // mirrors, so it gets no byte view rather than a wrong one.
  const byteView = schema.byte_view !== false;
  const { bytes, leaves } = useMemo(
    () => (byteView ? encodePayload(schema.fields ?? [], payload ?? {}) : { bytes: null, leaves: null }),
    [byteView, schema.fields, payload],
  );
  const focus = useMemo(() => ({ activePath, setActivePath }), [activePath]);

  const toggle = () => {
    writePref('byteView.open', !open);
    setOpen(!open);
  };

  // Both are handed back for the caller to place: the ruler docks between the
  // scrolling fields and the footer, the toggle sits inside that footer.
  const ruler = byteView && open && (
    <div className="shrink-0 border-t border-slate-800 bg-slate-950/40 px-3 py-2">
      <ByteRuler
        bytes={bytes}
        leaves={leaves}
        activePath={activePath}
        onHoverPath={setActivePath}
      />
    </div>
  );
  const rulerToggle = byteView && (
    <IconButton
      icon={open ? ChevronDown : ChevronUp}
      title={open ? 'Hide buffer preview' : 'Show buffer preview'}
      aria-expanded={open}
      onClick={toggle}
    />
  );

  return (
    <FieldFocus.Provider value={focus}>
      {children({ length: bytes ? bytes.length : null, ruler, rulerToggle })}
    </FieldFocus.Provider>
  );
}

export default function Inspector({
  connectionName, selection, peers, destination, peerConnected, onSent, onBehaviour, behaviour,
  draftKey, drafts, split, children,
}) {
  if (!selection) {
    // The resting state of the app's largest panel. `children` is the link
    // overview App hands down -- see LinkOverview.jsx for why an empty 45% of
    // the window was worth spending on.
    return children ?? (
      <Panel className="min-w-0 flex-1">
        <PanelHeader title="Inspector" icon={FileJson} rank="workspace" />
        <EmptyState icon={MousePointerClick}>
          Pick a message to compose one, or a console entry to inspect it.
        </EmptyState>
      </Panel>
    );
  }
  return selection.mode === 'compose' ? (
    <ComposeForm
      // Destination is part of the identity: it selects the layout, so
      // switching peers must rebuild the form, not reuse the old schema.
      key={`${connectionName}:${destination}:${selection.opCode}`}
      connectionName={connectionName}
      opCode={selection.opCode}
      peers={peers}
      destination={destination}
      peerConnected={peerConnected}
      onSent={onSent}
      onBehaviour={onBehaviour}
      behaviour={behaviour}
      draftKey={draftKey}
      drafts={drafts}
      split={split}
    />
  ) : (
    <LogDetails key={selection.entry.seq} entry={selection.entry} />
  );
}

/* ------------------------------------------------------------------ */
/* Compose                                                             */
/* ------------------------------------------------------------------ */
function ComposeForm({
  connectionName, opCode, peers, destination, peerConnected, onSent, onBehaviour, behaviour,
  draftKey, drafts, split,
}) {
  const [schema, setSchema] = useState(null);
  const [payload, setPayloadState] = useState({});
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [flash, setFlash] = useState(false);

  // The destination is chosen in the Messages panel, because it selects which
  // messages exist at all -- see MessagesTable's docstring.
  const unitName = destination ?? '';

  // Every payload change is mirrored into the caller's draft store, which
  // outlives this component. This form is remounted whenever the route changes
  // (the schema differs per route, so reusing the old state would render the
  // wrong fields), and clicking a log entry unmounts it entirely -- without an
  // external store, a half-filled message was lost on any of those.
  const setPayload = (next) => {
    setPayloadState((current) => {
      const resolved = typeof next === 'function' ? next(current) : next;
      if (drafts && draftKey) drafts.set(draftKey, resolved);
      return resolved;
    });
  };

  useEffect(() => {
    let cancelled = false;
    setSchema(null);
    setError(null);
    api.messageSchema(connectionName, opCode, unitName).then(
      (next) => {
        if (cancelled) return;
        setSchema(next);
        // Restore an in-progress draft for this exact route if there is one;
        // otherwise start fully populated, so every input is controlled from
        // first render and the zeros that will be sent are visible up front.
        const saved = drafts && draftKey ? drafts.get(draftKey) : undefined;
        setPayloadState(saved ?? defaultPayload(next));
      },
      (err) => !cancelled && setError(err.message),
    );
    return () => { cancelled = true; };
  }, [connectionName, opCode, unitName, draftKey]);

  const submit = async (event) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const entry = await api.send(connectionName, { unit_name: unitName, op_code: opCode, payload });
      onSent?.(entry);
      setFlash(true);
      setTimeout(() => setFlash(false), 1200);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  if (!schema) {
    return (
      <Panel className="min-w-0 flex-1">
        <PanelHeader title="Inspector" icon={FileJson} rank="workspace" />
        {error ? (
          <EmptyState icon={AlertCircle}>{error}</EmptyState>
        ) : (
          <div className="flex flex-1 items-center justify-center gap-2 text-body text-slate-500">
            <Loader2 size={14} className="animate-spin" />
            Loading schema…
          </div>
        )}
      </Panel>
    );
  }

  const invalid = countInvalid({ kind: 'struct', fields: schema.fields }, payload);

  return (
    <Panel className="min-w-0 flex-1">
      <PanelHeader title="Compose" icon={FileJson} rank="workspace" />

      <form onSubmit={submit} className="flex min-h-0 flex-1 flex-col">
        <ByteScope schema={schema} payload={payload}>
          {({ length, ruler, rulerToggle }) => (
            <>
              <div className="min-h-0 flex-1 overflow-y-auto p-3">
                <div className="flex flex-col gap-2.5">
                  <HeaderBlock
                    title={schema.name}
                    doc={schema.doc}
                    unitCode={schema.unit_code}
                    opCode={opCode}
                    length={length}
                  />

                  <div className="flex flex-col rounded-lg border border-slate-800 bg-slate-900/60 p-2">
                    <FieldList fields={schema.fields} value={payload} onChange={setPayload} split={split} />
                  </div>

                  {error && (
                    <div className="flex items-start gap-2 rounded-lg border border-rose-900/60 bg-rose-950/30 p-2.5">
                      <AlertCircle size={14} className="mt-px shrink-0 text-rose-400" />
                      <pre className="min-w-0 whitespace-pre-wrap font-mono text-body text-rose-300">
                        {error}
                      </pre>
                    </div>
                  )}
                </div>
              </div>

              {ruler}

              {/* Wraps, because at a narrow window the row used to break the
                  Send button's own label onto two lines. Send leads on the
                  left; Reset wipes the draft with no undo, so it sits apart at
                  the far end as a ghost. */}
              <footer className="flex shrink-0 flex-wrap items-center gap-2 border-t border-slate-800 bg-slate-900 px-3 py-2">
                {/* "Send", not "Send Message": the panel is already called
                    Compose and the message is named at the top of it. */}
                <Button
                  type="submit"
                  variant="primary"
                  icon={busy ? Loader2 : Send}
                  disabled={busy || !unitName || !peerConnected || invalid > 0}
                  title={peerConnected ? undefined : `${unitName || 'Peer'} is not connected`}
                  className={cx('whitespace-nowrap', busy && '[&_svg]:animate-spin')}
                >
                  {busy ? 'Sending…' : 'Send'}
                </Button>
                {/* Beside Send: sending automatically is a variation on
                    sending, and it carries the payload in this form. Absent on a
                    unit folder, whose use cases are its behaviour. */}
                {onBehaviour && <Button
                  icon={Repeat}
                  disabled={!unitName || invalid > 0}
                  onClick={() => onBehaviour?.({ opCode, payload, messageName: schema.name })}
                  className={cx(behaviour?.active && '!border-emerald-700 !text-emerald-300')}
                >
                  Behaviour
                  {behaviour && (
                    <span className="ml-0.5 font-mono text-meta opacity-70">
                      {behaviour.interval}s
                    </span>
                  )}
                </Button>}
                {flash && (
                  <span className="ml-1 text-body font-medium text-emerald-400">Sent ✓</span>
                )}
                {invalid > 0 && (
                  <span className="ml-1 text-body font-medium text-rose-400">
                    {invalid === 1 ? '1 invalid field' : `${invalid} invalid fields`}
                  </span>
                )}
                <div className="ml-auto flex items-center gap-2">
                  <Button
                    variant="ghost"
                    icon={RotateCcw}
                    onClick={() => setPayload(defaultPayload(schema))}
                  >
                    Reset
                  </Button>
                  {rulerToggle}
                </div>
              </footer>
            </>
          )}
        </ByteScope>
      </form>
    </Panel>
  );
}

/* ------------------------------------------------------------------ */
/* Inspect                                                             */
/* ------------------------------------------------------------------ */
function LogDetails({ entry }) {
  const [schema, setSchema] = useState(null);
  const isSent = entry.direction === 'sent';

  useEffect(() => {
    let cancelled = false;
    setSchema(null);
    // A received message decodes with the SENDER's unit code, so the entry
    // carries the code its layout is registered under -- ours on send, the
    // peer's on receive. The wrong one finds the wrong layout, or none.
    // `namespace` pins the exact layout this entry was decoded with --
    // (unit_code, op_code) alone stopped being unique once structures became
    // per-link, so without it an inspected message could render against the
    // other link's fields.
    api.schemaByUnit(entry.unit_code, entry.op_code, entry.namespace).then(
      (next) => !cancelled && setSchema(next),
      () => {},
    );
    return () => { cancelled = true; };
  }, [entry.unit_code, entry.op_code, entry.namespace]);

  // A DDS route key is a topic name; an IRS one is an opcode int.
  const isDds = typeof entry.op_code === 'string';
  const peerFact = <HeaderFact label={isSent ? 'Destination' : 'Source'} value={entry.peer_name} />;
  const time = (
    <span className="tnum font-mono text-meta text-slate-500">{formatTime(entry.timestamp)}</span>
  );

  const header = (length) => (
    <HeaderBlock
      title={entry.message_name}
      peer={peerFact}
      doc={schema?.doc}
      unitCode={entry.unit_code}
      opCode={entry.op_code}
      length={length}
      aside={time}
    >
      {isDds && (
        <HeaderFact label="Connection" value={entry.connection_name} className="!text-slate-300" />
      )}
    </HeaderBlock>
  );

  return (
    <Panel className="min-w-0 flex-1">
      <PanelHeader title="Inspector" icon={FileJson} rank="workspace">
        <Badge tone={isSent ? 'sky' : 'emerald'}>
          {isSent ? <ArrowUpRight size={10} /> : <ArrowDownLeft size={10} />}
          {isSent ? 'sent' : 'received'}
        </Badge>
      </PanelHeader>

      {entry.error && (
        <div className="m-3 mb-0 flex shrink-0 items-start gap-2 rounded-lg border border-rose-900/60 bg-rose-950/30 p-2.5">
          <AlertCircle size={14} className="mt-px shrink-0 text-rose-400" />
          <span className="font-mono text-body text-rose-300">{entry.error}</span>
        </div>
      )}

      {schema && entry.payload ? (
        <ByteScope schema={schema} payload={entry.payload}>
          {({ length, ruler, rulerToggle }) => (
            <>
              <div className="flex min-h-0 flex-1 flex-col gap-2.5 overflow-y-auto p-3">
                {header(length)}
                <div className="shrink-0 rounded-lg border border-slate-800 bg-slate-900/60 p-2">
                  <FieldList
                    fields={schema.fields}
                    value={entry.payload}
                    onChange={() => {}}
                    readOnly
                  />
                </div>
              </div>
              {ruler}
              {rulerToggle && (
                <footer className="flex shrink-0 items-center justify-end border-t border-slate-800 bg-slate-900 px-3 py-2">
                  {rulerToggle}
                </footer>
              )}
            </>
          )}
        </ByteScope>
      ) : (
        <div className="flex min-h-0 flex-1 flex-col gap-2.5 overflow-y-auto p-3">
          {header(null)}
          <pre className="shrink-0 overflow-x-auto rounded-lg border border-slate-800 bg-slate-950/60 p-3 font-mono text-body text-slate-300">
            {JSON.stringify(entry.payload, null, 2)}
          </pre>
        </div>
      )}
    </Panel>
  );
}
