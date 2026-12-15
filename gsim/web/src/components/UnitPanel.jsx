/**
 * The panel of a unit-folder connection: its state as controls, grouped into named
 * panels shown as tabs, and a last "Use Cases" tab with every manual use case.
 *
 * Everything on it comes from the unit folder, not from code: `Panels/*.xml` (or one
 * control per `GlobalRegistry.xml` variable when there is none) decides the tabs,
 * their rows of groups and the controls, and the use cases with
 * `<Trigger manual="true"/>` fill the Use Cases tab; a `<UseCase>` control puts one
 * of them on a panel too. So a changed use case needs a reload, never a new simulator.
 *
 * A control writes the unit's global through `PUT /api/units/{name}/state/{var}`;
 * the unit's periodic sends re-read it on their next tick. The value shown always
 * comes back from the server as a `unit.state` event -- also sent when a use case
 * sets the variable itself -- so the panel can never show a value the unit does
 * not have. A rejected write (wrong type, not an enum member, outside its min/max)
 * is a toast, and the control snaps back. A number shows its range; the server
 * enforces it. A `Struct` control writes its whole struct on every field edit.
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

  // Resolves false when refused, so a field whose value did not change can put its draft back.
  const commit = useCallback(
    async (variable, value) => {
      try {
        await api.setUnitState(connectionName, variable, value);
        return true;
      } catch (err) {
        onError(`${variable}: ${err.message}`);
        // Snap the control back to what the unit really holds.
        setView((current) => current && { ...current, state: { ...current.state } });
        return false;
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

  // The last tab lists every manual use case; its name is reserved by eventgen.panel.
  const tabs = [...view.panels.map((candidate) => candidate.name), view.use_cases_tab];
  // A reload can drop the open tab; fall back to the first.
  const selected = tabs.includes(tab) ? tab : tabs[0];
  const panel = view.panels.find((candidate) => candidate.name === selected);
  const useCaseButton = (useCase, label = useCase) => (
    <UseCaseButton
      key={useCase}
      label={label}
      busy={starting.has(useCase.toLowerCase())}
      onClick={() => run(useCase)}
    />
  );
  return (
    <Panel
      // Capped so the Links panel below keeps room; it takes the rest once Links is folded.
      className={cx(fill ? 'min-h-0 flex-1' : 'max-h-[60%] shrink-0', 'overflow-y-auto overflow-x-hidden')}
    >
      <PanelHeader title="Unit" icon={Gauge} rank="workspace" />

      <div className="flex flex-col gap-3 p-3">
        <div role="tablist" className="flex flex-wrap gap-2">
          {tabs.map((name) => (
            <button
              key={name}
              type="button"
              role="tab"
              aria-selected={name === selected}
              onClick={() => setTab(name)}
              className={cx(
                'rounded-md border px-3 py-1.5 text-body font-medium transition-colors',
                'focus:outline-none focus-visible:ring-2 focus-visible:ring-sky-500/70',
                name === selected
                  ? 'border-sky-500 bg-sky-500/15 text-sky-200'
                  : 'border-slate-700 bg-slate-900/40 text-slate-400 hover:border-slate-500 hover:text-slate-200',
              )}
            >
              {name}
            </button>
          ))}
        </div>

        {panel ? (
          panel.rows.map((row, index) => (
            <div
              key={index}
              className="grid gap-x-6 gap-y-3"
              style={{ gridTemplateColumns: `repeat(${row.length}, minmax(0, 1fr))` }}
            >
              {row.map((group, column) => (
                <section key={column} className="min-w-0">
                  <h3 className="mb-1.5 text-meta font-semibold uppercase tracking-wide text-slate-500">
                    {group.title}
                  </h3>
                  <div className="grid grid-cols-[minmax(6rem,auto)_minmax(0,1fr)] items-center gap-x-3 gap-y-2">
                    {group.controls.map((control) => {
                      if (control.kind === 'UseCase') {
                        return (
                          <div key={`use-case-${control.use_case}`} className="col-span-2">
                            {useCaseButton(control.use_case, control.label)}
                          </div>
                        );
                      }
                      if (control.kind === 'Struct') {
                        return (
                          <StructFields
                            key={control.var}
                            id={`unit-${control.var}`}
                            fields={control.fields}
                            value={view.state[control.var] ?? {}}
                            onCommit={(value) => commit(control.var, value)}
                          />
                        );
                      }
                      return (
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
                      );
                    })}
                  </div>
                </section>
              ))}
            </div>
          ))
        ) : view.manual.length === 0 ? (
          <p className="text-meta text-slate-500">
            No manual use cases. A use case with <code className="font-mono">&lt;Trigger manual="true"/&gt;</code> appears here as a button.
          </p>
        ) : (
          <div className="flex flex-wrap gap-2">{view.manual.map((useCase) => useCaseButton(useCase))}</div>
        )}
      </div>
    </Panel>
  );
}

/** Starts a manual use case; spins until its `unit.run` arrives. */
function UseCaseButton({ label, busy, onClick }) {
  return (
    <Button icon={busy ? Loader2 : Play} disabled={busy} className={cx(busy && '[&_svg]:animate-spin')} onClick={onClick}>
      {label}
    </Button>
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
          control={{
            kind: 'Number',
            var: fieldId.slice('unit-'.length),
            step: field.kind === 'int' ? 1 : null,
            minimum: field.minimum,
            maximum: field.maximum,
            units: '',
          }}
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

/**
 * A Number or Text field that writes on Enter or when it loses focus. A number shows
 * its min/max; a value outside them goes to the server, whose refusal is the toast.
 */
function TypedControl({ control, value, onCommit }) {
  const shown = value == null ? '' : String(value);
  const [draft, setDraft] = useState(shown);
  useEffect(() => setDraft(shown), [shown]);
  const numeric = control.kind === 'Number';
  const write = async () => {
    if (draft === shown) return;
    const parsed = numeric ? Number(draft) : draft;
    // An unparseable number is put back rather than sent; the server would refuse it.
    if (numeric && (draft.trim() === '' || Number.isNaN(parsed))) return setDraft(shown);
    if ((await onCommit(parsed)) === false) setDraft(shown);
  };
  const range = numeric && (control.minimum != null || control.maximum != null)
    ? `${control.minimum ?? ''}–${control.maximum ?? ''}`
    : '';
  return (
    <div className="flex items-center gap-2">
      <Input
        id={`unit-${control.var}`}
        type={numeric ? 'number' : 'text'}
        step={numeric ? control.step ?? 'any' : undefined}
        min={numeric ? control.minimum ?? undefined : undefined}
        max={numeric ? control.maximum ?? undefined : undefined}
        title={range ? `allowed ${range}` : undefined}
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={write}
        onKeyDown={(e) => e.key === 'Enter' && write()}
      />
      {range && <span className="shrink-0 font-mono text-meta text-slate-500">{range}</span>}
      {control.units && <span className="shrink-0 text-meta text-slate-500">{control.units}</span>}
    </div>
  );
}
