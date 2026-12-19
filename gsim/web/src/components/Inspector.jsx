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
 * The panel's header in both modes: what the message is, and its wire facts.
 *
 * Fixed above the scrolling fields, so the name and the other unit stay in view
 * however long the form is. Codes show as hex; the decimal is in the tooltip.
 * `length` is the payload only, without core's framing header.
 */
function MessageHeader({ name, peer, received, unitCode, opCode, length, connection, children }) {
  // A DDS route key is a topic name: no unit code, and its CDR size is Connext's business.
  const isDds = typeof opCode === 'string';
  return (
    <header className="flex shrink-0 items-start gap-2 border-b border-slate-800 px-3 py-2">
      <FileJson size={14} className="mt-[3px] shrink-0 text-slate-400" />
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-baseline gap-x-2">
          <h2 className="min-w-0 break-words text-title font-semibold text-slate-100">
            {isDds ? opCode : name}
          </h2>
          {peer && (
            <span title={received ? 'Source' : 'Destination'} className="text-body font-medium text-slate-300">
              <span aria-hidden="true" className="text-slate-500">{received ? '←' : '→'} </span>
              <span className="sr-only">{received ? 'from ' : 'to '}</span>
              {peer}
            </span>
          )}
        </div>
        <dl className="flex flex-wrap items-baseline gap-x-4">
          {!isDds && (
            <>
              <HeaderStat label="opCode" value={hex(opCode)} title={hexTitle(opCode, 'opCode')} />
              <HeaderStat label="unitCode" value={hex(unitCode, 2)} title={hexTitle(unitCode, 'unitCode')} />
            </>
          )}
          {!isDds && length !== null && (
            <HeaderStat label="Length" value={`${length} B`} title="Payload size, excluding core's framing header" />
          )}
          {connection && <HeaderStat label="Connection" value={connection} />}
        </dl>
      </div>
      {children && <div className="flex shrink-0 items-center gap-3">{children}</div>}
    </header>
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

/**
 * The byte ruler and the field form share one "which field is lit" value.
 *
 * Held here rather than in either of them because both read and both write it:
 * the form sets it on hover and focus, the ruler sets it on hover, and each has
 * to react to the other's.
 */
function ByteScope({ schema, payload, children }) {
  const [activePath, setActivePath] = useState(null);
  // A field pointed at or focused in the form: the ruler scrolls to its bytes.
  const [shown, setShown] = useState(null);
  // A byte clicked in the ruler: the form scrolls to its field.
  const [picked, setPicked] = useState(null);
  // Collapsed by default; the key is new so that default reaches everyone once.
  const [open, setOpen] = useState(() => readPref('byteView.open', false));
  // A DDS topic travels as CDR, not as the IRS layout `encodePayload`
  // mirrors, so it gets no byte view rather than a wrong one.
  const byteView = schema.byte_view !== false;
  const { bytes, leaves } = useMemo(
    () => (byteView ? encodePayload(schema.fields ?? [], payload ?? {}) : { bytes: null, leaves: null }),
    [byteView, schema.fields, payload],
  );
  const focus = useMemo(() => ({
    activePath,
    light: (path) => {
      setActivePath(path);
      if (path !== null) setShown({ path });
    },
    picked,
    setPicked,
  }), [activePath, picked]);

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
        shown={shown}
        onHoverPath={setActivePath}
        onPickPath={(path) => setPicked({ path })}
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
  // The payload the last Reset wiped, until the next edit.
  const [beforeReset, setBeforeReset] = useState(null);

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

  const edit = (next) => {
    setBeforeReset(null);
    setPayload(next);
  };

  const toggleReset = () => {
    setBeforeReset(beforeReset ? null : payload);
    setPayload(beforeReset ?? defaultPayload(schema));
  };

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
      <form onSubmit={submit} className="flex min-h-0 flex-1 flex-col">
        <ByteScope schema={schema} payload={payload}>
          {({ length, ruler, rulerToggle }) => (
            <>
              <MessageHeader
                name={schema.name}
                // A DDS sample goes to every subscriber, not to one unit.
                peer={typeof opCode === 'string' ? undefined : unitName}
                unitCode={schema.unit_code}
                opCode={opCode}
                length={length}
              />

              <div className="min-h-0 flex-1 overflow-y-auto p-3">
                <div className="flex flex-col gap-2.5">
                  {schema.doc && <p className="text-body text-slate-500">{schema.doc}</p>}

                  <div className="flex flex-col rounded-lg border border-slate-800 bg-slate-900/60 p-2">
                    <FieldList fields={schema.fields} value={payload} onChange={edit} split={split} />
                  </div>
                </div>
              </div>

              {ruler}

              {error && (
                <div
                  role="alert"
                  className="mx-3 mb-2 flex max-h-32 shrink-0 items-start gap-2 overflow-y-auto rounded-lg border border-rose-900/60 bg-rose-950/30 p-2.5"
                >
                  <AlertCircle size={14} className="mt-px shrink-0 text-rose-400" />
                  <pre className="min-w-0 whitespace-pre-wrap font-mono text-body text-rose-300">
                    {error}
                  </pre>
                </div>
              )}

              {/* Wraps, because at a narrow window the row used to break the
                  Send button's own label onto two lines. Send leads on the
                  left; Reset wipes the draft, so it sits apart at the far end
                  as a ghost. */}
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
                    onClick={toggleReset}
                  >
                    {beforeReset ? 'Undo reset' : 'Reset'}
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
  const header = (length) => (
    <MessageHeader
      name={entry.message_name}
      peer={entry.peer_name}
      received={!isSent}
      unitCode={entry.unit_code}
      opCode={entry.op_code}
      length={length}
      connection={isDds ? entry.connection_name : undefined}
    >
      <span className="tnum font-mono text-meta text-slate-500">{formatTime(entry.timestamp)}</span>
      <Badge tone={isSent ? 'sky' : 'emerald'}>
        {isSent ? <ArrowUpRight size={10} /> : <ArrowDownLeft size={10} />}
        {isSent ? 'sent' : 'received'}
      </Badge>
    </MessageHeader>
  );

  const error = entry.error && (
    <div className="m-3 mb-0 flex shrink-0 items-start gap-2 rounded-lg border border-rose-900/60 bg-rose-950/30 p-2.5">
      <AlertCircle size={14} className="mt-px shrink-0 text-rose-400" />
      <span className="font-mono text-body text-rose-300">{entry.error}</span>
    </div>
  );

  return (
    <Panel className="min-w-0 flex-1">
      {schema && entry.payload ? (
        <ByteScope schema={schema} payload={entry.payload}>
          {({ length, ruler, rulerToggle }) => (
            <>
              {header(length)}
              {error}
              <div className="flex min-h-0 flex-1 flex-col gap-2.5 overflow-y-auto p-3">
                {schema.doc && <p className="text-body text-slate-500">{schema.doc}</p>}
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
        <>
          {header(null)}
          {error}
          <div className="flex min-h-0 flex-1 flex-col gap-2.5 overflow-y-auto p-3">
            <pre className="shrink-0 overflow-x-auto rounded-lg border border-slate-800 bg-slate-950/60 p-3 font-mono text-body text-slate-300">
              {JSON.stringify(entry.payload, null, 2)}
            </pre>
          </div>
        </>
      )}
    </Panel>
  );
}
