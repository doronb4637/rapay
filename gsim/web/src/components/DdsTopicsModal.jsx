/**
 * The topics of a `dds_idl` connection: one row per `C_*` topic of its pyIdl
 * files, with a Subscribe and a Publish switch each.
 *
 * Rows are grouped under the file that defines them. Edits a local copy of `value` ({class name: 'both' | 'publish' | 'subscribe'
 * | 'off'}); Done hands it back, Cancel drops it. Nothing reaches the server
 * until the connection modal's own Save.
 */
import React, { useState } from 'react';
import { X } from 'lucide-react';
import { Button, IconButton, Input, cx } from './ui';
import { shortName } from '../lib/format';

const DIRECTION = {
  both: { subscribe: true, publish: true },
  subscribe: { subscribe: true, publish: false },
  publish: { subscribe: false, publish: true },
  off: { subscribe: false, publish: false },
};

/** {subscribe, publish} -> the direction it spells. */
const directionOf = ({ subscribe, publish }) =>
  (subscribe && publish ? 'both' : subscribe ? 'subscribe' : publish ? 'publish' : 'off');

export default function DdsTopicsModal({ topics, value, onDone, onClose }) {
  const [draft, setDraft] = useState(value);
  const [filter, setFilter] = useState('');
  const needle = filter.trim().toLowerCase();
  const shown = topics.filter((topic) => topic.name.toLowerCase().includes(needle));

  const flip = (name, key) => setDraft((d) => {
    const current = DIRECTION[d[name] ?? 'off'];
    return { ...d, [name]: directionOf({ ...current, [key]: !current[key] }) };
  });

  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-slate-950/80 p-6 backdrop-blur-sm">
      <div className="flex max-h-[80vh] w-full max-w-lg flex-col overflow-hidden rounded-xl border border-slate-700 bg-slate-900 shadow-2xl shadow-slate-950/70">
        <header className="flex shrink-0 items-center gap-2 border-b border-slate-800 px-4 py-3">
          <h2 className="text-title font-semibold text-slate-100">Topics</h2>
          <IconButton icon={X} title="Cancel" onClick={onClose} className="ml-auto" />
        </header>
        <div className="shrink-0 border-b border-slate-800 px-4 py-2">
          <Input
            value={filter} placeholder="Filter topics" autoFocus className="!font-sans"
            onChange={(e) => setFilter(e.target.value)}
          />
        </div>
        <div className="grid shrink-0 grid-cols-[1fr_5rem_5rem] px-4 pt-2 text-meta font-medium text-slate-500">
          <span>Topic</span>
          <span className="text-center">Subscribe</span>
          <span className="text-center">Publish</span>
        </div>
        <ul className="min-h-0 flex-1 overflow-y-auto px-4 py-1">
          {shown.map((topic, index) => {
            const direction = DIRECTION[draft[topic.name] ?? 'off'];
            const firstOfFile = index === 0 || shown[index - 1].file !== topic.file;
            return (
              <React.Fragment key={topic.name}>
              {firstOfFile && (
                <li className="mt-1 border-b border-slate-800 pb-1 pt-2 font-mono text-meta font-semibold text-slate-400">
                  {topic.file}
                </li>
              )}
              <li className="grid grid-cols-[1fr_5rem_5rem] items-center py-1.5">
                <span className="truncate font-mono text-body text-slate-200" title={topic.type_name}>
                  {shortName(topic.name)}
                </span>
                {['subscribe', 'publish'].map((key) => (
                  <span key={key} className="flex justify-center">
                    <Switch
                      on={direction[key]}
                      label={`${key} ${shortName(topic.name)}`}
                      onClick={() => flip(topic.name, key)}
                    />
                  </span>
                ))}
              </li>
              </React.Fragment>
            );
          })}
          {shown.length === 0 && (
            <li className="py-3 text-center text-body text-slate-500">No topic matches.</li>
          )}
        </ul>
        <footer className="flex shrink-0 items-center justify-end gap-2 border-t border-slate-800 px-4 py-3">
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={() => onDone(draft)}>Done</Button>
        </footer>
      </div>
    </div>
  );
}

function Switch({ on, label, onClick }) {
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
