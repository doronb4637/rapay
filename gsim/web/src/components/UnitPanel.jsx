/**
 * The panel of a unit-folder connection: its state as controls, grouped into named
 * panels shown as tabs, and its manual use cases as buttons.
 *
 * Everything on it comes from the unit folder, not from code: `Panels/*.xml` (or one
 * control per `GlobalRegistry.xml` variable when there is none) decides the tabs and
 * controls, and the use cases with `<Trigger manual="true"/>` are the buttons. So a
 * changed use case needs a reload, never a new simulator.
 *
 * A control writes the unit's global through `PUT /api/units/{name}/state/{var}`;
 * the unit's periodic sends re-read it on their next tick. The value shown always
 * comes back from the server as a `unit.state` event -- also sent when a use case
 * sets the variable itself -- so the panel can never show a value the unit does
 * not have. A rejected write (wrong type, not an enum member) is a toast, and the
 * control snaps back. A `Struct` control writes its whole struct on every field edit.
 * A manual run that fails is a toast too; its steps are in the console.
 *
 * Props:
 *   connectionName  the unit-folder connection to show
 *   subscribe       (listener) => unsubscribe; receives every `unit.*` event
 *   refreshKey      bumped by App on a WebSocket reconnect, to re-read the panel
 *   onError         (message) => void, for the toast
 *   fill            take the remaining height (when the Links panel is folded)
 */
import React, { useCallback, useEffect, useState } from 'react';
import { Gauge, Loader2, Play } from 'lucide-react';
import { api } from '../api';
import { Button, Input, Panel, PanelHeader, Select, cx } from './ui';

export default function UnitPanel({ connectionName, subscribe, refreshKey, onError, fill }) {
  const [view, setView] = useState(null);
  const [loadError, setLoadError] = useState(null);
  const [starting, setStarting] = useState(() => new Set());
  const [tab, setTab] = useState(null);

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
          const { report } = event;
          if (report.status !== 'PASSED' && report.status !== 'SKIPPED') {
            onError(`${report.use_case}: ${report.status}${report.error ? ` -- ${report.error}` : ''}`);
          }
          setStarting((current) => {
            const next = new Set(current);
            next.delete(report.use_case.toLowerCase());
            return next;
          });
        }
      }),
    [subscribe, connectionName, onError],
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

  // A reload can drop the open tab; fall back to the first.
  const panel = view.panels.find((candidate) => candidate.name === tab) ?? view.panels[0];
  return (
    <Panel
      // Capped so the Links panel below keeps room; it takes the rest once Links is folded.
      className={cx(fill ? 'min-h-0 flex-1' : 'max-h-[60%] shrink-0', 'overflow-y-auto overflow-x-hidden')}
    >
      <PanelHeader title="Unit" icon={Gauge} rank="workspace" />

      <div className="flex flex-col gap-3 p-3">
        {view.panels.length > 1 && (
          <div role="tablist" className="flex flex-wrap gap-2">
            {view.panels.map((candidate) => {
              const selected = candidate === panel;
              return (
                <button
                  key={candidate.name}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  onClick={() => setTab(candidate.name)}
                  className={cx(
                    'rounded-md border px-3 py-1.5 text-body font-medium transition-colors',
                    'focus:outline-none focus-visible:ring-2 focus-visible:ring-sky-500/70',
                    selected
                      ? 'border-sky-500 bg-sky-500/15 text-sky-200'
                      : 'border-slate-700 bg-slate-900/40 text-slate-400 hover:border-slate-500 hover:text-slate-200',
                  )}
                >
                  {candidate.name}
                </button>
              );
            })}
          </div>
        )}

        {panel?.groups.map((group) => (
          <section key={group.title}>
            <h3 className="mb-1.5 text-meta font-semibold uppercase tracking-wide text-slate-500">
              {group.title}
            </h3>
            <div className="grid grid-cols-[minmax(6rem,auto)_minmax(0,1fr)] items-center gap-x-3 gap-y-2">
              {group.controls.map((control) =>
                control.kind === 'Struct' ? (
                  <StructFields
                    key={control.var}
                    id={`unit-${control.var}`}
                    fields={control.fields}
                    value={view.state[control.var] ?? {}}
                    onCommit={(value) => commit(control.var, value)}
                  />
                ) : (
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
                ),
              )}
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
      </div>
    </Panel>
  );
}

/**
 * The fields of a struct global, one row each, in the grid of the group around it;
 * a nested struct is an indented sub-heading. Every edit commits the whole struct.
 */
function StructFields({ id, fields, value, onCommit }) {
  return fields.map((field) => {
    const fieldId = `${id}-${field.name}`;
    const write = (next) => onCommit({ ...value, [field.name]: next });
    if (field.kind === 'struct') {
      return (
        <div key={field.name} className="col-span-2 border-l border-slate-700 pl-3">
          <h4 className="mb-1.5 text-meta font-semibold text-slate-400">{field.name}</h4>
          <div className="grid grid-cols-[minmax(6rem,auto)_minmax(0,1fr)] items-center gap-x-3 gap-y-2">
            <StructFields id={fieldId} fields={field.fields} value={value[field.name] ?? {}} onCommit={write} />
          </div>
        </div>
      );
    }
    const current = value[field.name];
    let input;
    if (field.kind === 'enum') {
      input = (
        <Select id={fieldId} value={current ?? ''} onChange={(e) => write(e.target.value)}>
          {current == null && <option value="">—</option>}
          {field.choices.map((choice) => <option key={choice} value={choice}>{choice}</option>)}
        </Select>
      );
    } else if (field.kind === 'int' || field.kind === 'float') {
      input = (
        <TypedControl
          control={{ kind: 'Number', var: fieldId.slice('unit-'.length), step: field.kind === 'int' ? 1 : null, units: '' }}
          value={current}
          onCommit={write}
        />
      );
    } else {
      // An array: shown, not edited.
      input = <span id={fieldId} className="truncate font-mono text-body text-slate-200">{JSON.stringify(current)}</span>;
    }
    return (
      <React.Fragment key={field.name}>
        <label htmlFor={fieldId} className="truncate text-body text-slate-300">{field.name}</label>
        {input}
      </React.Fragment>
    );
  });
}

/** One global, drawn as the control its panel file chose for it. */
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
