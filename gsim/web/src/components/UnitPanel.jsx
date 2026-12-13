/**
 * The panel of a unit-folder connection: its state as controls, its manual use
 * cases as buttons, and its latest runs.
 *
 * Everything on it comes from the unit folder, not from code: `Panel.xml` (or one
 * control per `GlobalRegistry.xml` variable when there is none) decides the
 * controls, and the use cases with `<Trigger manual="true"/>` are the buttons. So a
 * changed use case needs a reload, never a new simulator.
 *
 * A control writes the unit's global through `PUT /api/units/{name}/state/{var}`;
 * the unit's periodic sends re-read it on their next tick. The value shown always
 * comes back from the server as a `unit.state` event -- also sent when a use case
 * sets the variable itself -- so the panel can never show a value the unit does
 * not have. A rejected write (wrong type, not an enum member) is a toast, and the
 * control snaps back.
 *
 * Props:
 *   connectionName  the unit-folder connection to show
 *   subscribe       (listener) => unsubscribe; receives every `unit.*` event
 *   refreshKey      bumped by App on a WebSocket reconnect, to re-read the panel
 *   onError         (message) => void, for the toast
 *   fill            take the remaining height (when the Links panel is folded)
 */
import React, { useCallback, useEffect, useState } from 'react';
import {
  ChevronDown, ChevronRight, CircleCheck, CircleX, Gauge, Loader2, Play,
} from 'lucide-react';
import { api } from '../api';
import { Badge, Button, Input, Panel, PanelHeader, Select, cx } from './ui';
import { formatTime } from '../lib/format';

const RUNS_SHOWN = 20;

export default function UnitPanel({ connectionName, subscribe, refreshKey, onError, fill }) {
  const [view, setView] = useState(null);
  const [loadError, setLoadError] = useState(null);
  const [starting, setStarting] = useState(() => new Set());

  useEffect(() => {
    let cancelled = false;
    setLoadError(null);
    api.unitView(connectionName).then(
      (next) => !cancelled && setView(next),
      (err) => !cancelled && setLoadError(err.message),
    );
    return () => { cancelled = true; };
  }, [connectionName, refreshKey]);

  useEffect(
    () =>
      subscribe((event) => {
        if (event.connection_name !== connectionName) return;
        if (event.type === 'unit.state') {
          setView((current) =>
            current && { ...current, state: { ...current.state, [event.name]: event.value } });
        } else if (event.type === 'unit.run') {
          setView((current) =>
            current && { ...current, runs: [...current.runs, event.report].slice(-50) });
          setStarting((current) => {
            const next = new Set(current);
            next.delete(event.report.use_case.toLowerCase());
            return next;
          });
        }
      }),
    [subscribe, connectionName],
  );

  const commit = useCallback(
    async (variable, value) => {
      try {
        await api.setUnitState(connectionName, variable, value);
      } catch (err) {
        onError(`${variable}: ${err.message}`);
        // Snap the control back to what the unit really holds.
        setView((current) => current && { ...current, state: { ...current.state } });
      }
    },
    [connectionName, onError],
  );

  const run = async (useCase) => {
    const key = useCase.toLowerCase();
    setStarting((current) => new Set(current).add(key));
    try {
      await api.runUseCase(connectionName, useCase);
    } catch (err) {
      onError(err.message);
      setStarting((current) => {
        const next = new Set(current);
        next.delete(key);
        return next;
      });
    }
  };

  if (loadError) {
    return (
      <Panel className="shrink-0">
        <PanelHeader title="Unit" icon={Gauge} rank="workspace" />
        <p className="p-3 text-body text-rose-300">{loadError}</p>
      </Panel>
    );
  }
  if (!view) return null;

  const runs = view.runs.slice(-RUNS_SHOWN).reverse();
  return (
    <Panel
      // Capped so the Links panel below keeps room; it takes the rest once Links is folded.
      className={cx(fill ? 'min-h-0 flex-1' : 'max-h-[60%] shrink-0', 'overflow-y-auto overflow-x-hidden')}
    >
      <PanelHeader title="Unit" icon={Gauge} rank="workspace">
        <span className="truncate font-mono text-meta text-slate-500" title={view.unit_dir}>
          {view.panel.source}
        </span>
      </PanelHeader>

      <div className="flex flex-col gap-3 p-3">
        {view.panel.groups.map((group) => (
          <section key={group.title}>
            <h3 className="mb-1.5 text-meta font-semibold uppercase tracking-wide text-slate-500">
              {group.title}
            </h3>
            <div className="grid grid-cols-[minmax(6rem,auto)_minmax(0,1fr)] items-center gap-x-3 gap-y-2">
              {group.controls.map((control) => (
                <React.Fragment key={control.var}>
                  <label
                    htmlFor={`unit-${control.var}`}
                    className="truncate text-body text-slate-300"
                    title={`global.${control.var}`}
                  >
                    {control.label}
                  </label>
                  <Control
                    control={control}
                    value={view.state[control.var]}
                    onCommit={(value) => commit(control.var, value)}
                  />
                </React.Fragment>
              ))}
            </div>
          </section>
        ))}

        <section>
          <h3 className="mb-1.5 text-meta font-semibold uppercase tracking-wide text-slate-500">
            Use cases
          </h3>
          {view.manual.length === 0 ? (
            <p className="text-meta text-slate-500">
              No manual use cases. A use case with <code className="font-mono">&lt;Trigger manual="true"/&gt;</code> appears here as a button.
            </p>
          ) : (
            <div className="flex flex-wrap gap-2">
              {view.manual.map((useCase) => {
                const busy = starting.has(useCase.toLowerCase());
                return (
                  <Button
                    key={useCase}
                    icon={busy ? Loader2 : Play}
                    disabled={busy}
                    className={cx(busy && '[&_svg]:animate-spin')}
                    onClick={() => run(useCase)}
                  >
                    {useCase}
                  </Button>
                );
              })}
            </div>
          )}
        </section>

        {runs.length > 0 && (
          <section>
            <h3 className="mb-1.5 text-meta font-semibold uppercase tracking-wide text-slate-500">
              Recent runs
            </h3>
            <ul className="flex flex-col gap-0.5">
              {runs.map((report) => <RunRow key={report.run_id} report={report} />)}
            </ul>
          </section>
        )}
      </div>
    </Panel>
  );
}

/** One global, drawn as the control `Panel.xml` chose for it. */
function Control({ control, value, onCommit }) {
  const { kind, type } = control;

  if (kind === 'Dropdown') {
    return (
      <Select id={`unit-${control.var}`} value={value ?? ''} onChange={(e) => onCommit(e.target.value)}>
        {value == null && <option value="">—</option>}
        {control.choices.map((choice) => <option key={choice} value={choice}>{choice}</option>)}
      </Select>
    );
  }
  if (kind === 'Toggle') {
    return (
      <button
        id={`unit-${control.var}`}
        type="button"
        role="switch"
        aria-checked={Boolean(value)}
        onClick={() => onCommit(!value)}
        className={cx(
          'relative h-5 w-9 rounded-full border transition-colors',
          value ? 'border-emerald-600 bg-emerald-600/70' : 'border-slate-600 bg-slate-800',
        )}
      >
        <span
          className={cx(
            'absolute top-0.5 h-3.5 w-3.5 rounded-full bg-slate-100 transition-all',
            value ? 'left-[1.1rem]' : 'left-0.5',
          )}
        />
      </button>
    );
  }
  if (kind === 'Slider') return <SliderControl control={control} value={value} onCommit={onCommit} />;
  if (kind === 'Number' || kind === 'Text') {
    return <TypedControl control={control} value={value} onCommit={onCommit} />;
  }
  // Readout: shown, never written.
  const text = value == null ? '—' : typeof value === 'object' ? JSON.stringify(value) : String(value);
  return (
    <span id={`unit-${control.var}`} className="truncate font-mono text-body text-slate-200" title={text}>
      {text}{control.units && value != null ? ` ${control.units}` : ''}
      <span className="ml-2 text-meta text-slate-600">{type}</span>
    </span>
  );
}

/** A range that writes on release, not per pixel: one request per gesture. */
function SliderControl({ control, value, onCommit }) {
  const [draft, setDraft] = useState(value ?? control.minimum);
  useEffect(() => setDraft(value ?? control.minimum), [value, control.minimum]);
  const parse = (raw) => (control.type === 'int' ? parseInt(raw, 10) : parseFloat(raw));
  const release = () => {
    if (draft !== value) onCommit(draft);
  };
  return (
    <div className="flex items-center gap-3">
      <input
        id={`unit-${control.var}`}
        type="range"
        className="min-w-0 flex-1 accent-sky-500"
        min={control.minimum}
        max={control.maximum}
        step={control.step ?? (control.type === 'int' ? 1 : 'any')}
        value={draft}
        onChange={(e) => setDraft(parse(e.target.value))}
        onPointerUp={release}
        onKeyUp={release}
      />
      <span className="w-20 shrink-0 text-right font-mono text-body tabular-nums text-slate-200">
        {draft}{control.units ? ` ${control.units}` : ''}
      </span>
    </div>
  );
}

/** A Number or Text field that writes on Enter or when it loses focus. */
function TypedControl({ control, value, onCommit }) {
  const [draft, setDraft] = useState(value == null ? '' : String(value));
  useEffect(() => setDraft(value == null ? '' : String(value)), [value]);
  const numeric = control.kind === 'Number';
  const write = () => {
    if (draft === (value == null ? '' : String(value))) return;
    if (!numeric) return onCommit(draft);
    const parsed = Number(draft);
    // An unparseable number is put back rather than sent; the server would refuse it.
    if (draft.trim() === '' || Number.isNaN(parsed)) return setDraft(value == null ? '' : String(value));
    onCommit(parsed);
  };
  return (
    <div className="flex items-center gap-2">
      <Input
        id={`unit-${control.var}`}
        type={numeric ? 'number' : 'text'}
        step={numeric ? control.step ?? 'any' : undefined}
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={write}
        onKeyDown={(e) => e.key === 'Enter' && write()}
      />
      {control.units && <span className="shrink-0 text-meta text-slate-500">{control.units}</span>}
    </div>
  );
}

/** One finished run; expands to its step timeline, which is what a failure is read from. */
function RunRow({ report }) {
  const [open, setOpen] = useState(false);
  const passed = report.status === 'PASSED' || report.status === 'SKIPPED';
  return (
    <li className="rounded-md border border-slate-800 bg-slate-950/40">
      <button
        type="button"
        onClick={() => setOpen((current) => !current)}
        className="flex w-full items-center gap-2 px-2 py-1 text-left"
      >
        {open ? <ChevronDown size={12} className="text-slate-500" /> : <ChevronRight size={12} className="text-slate-500" />}
        {passed
          ? <CircleCheck size={13} className="shrink-0 text-emerald-400" />
          : <CircleX size={13} className="shrink-0 text-rose-400" />}
        <span className="min-w-0 flex-1 truncate text-body text-slate-200">{report.use_case}</span>
        <Badge tone={passed ? 'emerald' : 'rose'}>{report.status}</Badge>
        <span className="w-16 shrink-0 text-right font-mono text-meta tabular-nums text-slate-500">
          {(report.duration * 1000).toFixed(0)} ms
        </span>
        <span className="shrink-0 font-mono text-meta text-slate-600">{formatTime(report.finished_at)}</span>
      </button>
      {open && (
        <div className="border-t border-slate-800 px-2 py-1.5 font-mono text-meta">
          {report.steps.map((step, index) => (
            <div key={index} className={cx('flex flex-wrap gap-x-2', step.error ? 'text-rose-300' : 'text-slate-400')}>
              <span className="w-8 shrink-0">{step.error ? 'FAIL' : 'ok'}</span>
              <span className="w-24 shrink-0 truncate">{step.action}</span>
              <span className="min-w-0 flex-1 truncate" title={step.step_id}>{step.step_id}</span>
              <span className="shrink-0 tabular-nums">{(step.duration * 1000).toFixed(2)} ms</span>
              {step.error && <span className="basis-full pl-10 whitespace-pre-wrap">{step.error}</span>}
            </div>
          ))}
          {report.error && <div className="mt-1 whitespace-pre-wrap text-rose-300">error: {report.error}</div>}
        </div>
      )}
    </li>
  );
}
