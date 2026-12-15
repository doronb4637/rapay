/**
 * Create or edit a unit-folder connection: a whole simulated unit that Event Gen
 * runs from its folder (connection.json, GlobalRegistry.xml, Panels/, use cases).
 *
 * Only a name and the folder are asked for; everything else is read from the
 * folder. Saving an existing one is also how a unit is RELOADED after its XML was
 * edited -- the server checks the folder first and leaves the running unit alone
 * if it no longer loads, so the error shows here with every fault listed.
 *
 * Browse uses the desktop app's native folder dialog. In browser mode the in-app
 * picker lists files only, so it picks the unit's connection.json instead and
 * keeps its folder.
 */
import React, { useEffect, useRef, useState } from 'react';
import { AlertCircle, FolderOpen, Loader2, Save, X } from 'lucide-react';
import FilePickerModal from './FilePickerModal';
import { Button, Field, IconButton, Input, PathInput, cx } from './ui';

const canBrowseFolders = () =>
  typeof window !== 'undefined' && !!window.pywebview?.api?.browse_unit_folder;

/** The last path segment: a folder's name, offered as the connection name. */
const lastSegment = (path) => String(path).split(/[\\/]/).filter(Boolean).pop() ?? '';

/** The folder part of a file path. */
const parentOf = (path) => {
  const cut = Math.max(path.lastIndexOf('\\'), path.lastIndexOf('/'));
  return cut > 0 ? path.slice(0, cut) : path;
};

export default function UnitModal({ initial, onSubmit, onClose }) {
  const [name, setName] = useState(initial?.name ?? '');
  const [unitDir, setUnitDir] = useState(initial?.unit_dir ?? '');
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [picking, setPicking] = useState(false);
  const pressStartedOnBackdrop = useRef(false);

  useEffect(() => {
    const onKey = (event) => event.key === 'Escape' && !picking && onClose();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose, picking]);

  const choose = (folder) => {
    setUnitDir(folder);
    if (!name) setName(lastSegment(folder));
  };

  const browse = async () => {
    if (!canBrowseFolders()) return setPicking(true);
    const folder = await window.pywebview.api.browse_unit_folder(unitDir || null);
    if (folder) choose(folder);
  };

  const submit = async (event) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await onSubmit({ name: name.trim(), unit_dir: unitDir.trim(), autostart: true });
      onClose();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-6 backdrop-blur-sm"
      onMouseDown={(event) => {
        pressStartedOnBackdrop.current = event.target === event.currentTarget;
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget && pressStartedOnBackdrop.current) onClose();
      }}
    >
      <div className="flex max-h-[88vh] w-full max-w-xl flex-col overflow-hidden rounded-xl border border-slate-700 bg-slate-900 shadow-2xl shadow-slate-950/70">
        <header className="flex shrink-0 items-center gap-2 border-b border-slate-800 px-4 py-3">
          <h2 className="text-title font-semibold text-slate-100">
            {initial ? 'Edit unit folder' : 'Add unit folder'}
          </h2>
          <IconButton icon={X} title="Close" onClick={onClose} className="ml-auto" />
        </header>

        <form onSubmit={submit} className="flex min-h-0 flex-1 flex-col">
          <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-4">
            <p className="text-body text-slate-400">
              A folder with the unit's <code className="font-mono">connection.json</code>,{' '}
              <code className="font-mono">GlobalRegistry.xml</code>, an optional{' '}
              <code className="font-mono">Panels/</code> folder and one folder of use cases per peer.
              Event Gen runs it; its state and manual use cases show on its panel.
            </p>
            <Field label="Unit folder" htmlFor="u-dir">
              <div className="flex items-end gap-2">
                <PathInput
                  id="u-dir" value={unitDir} required placeholder="C:\path\to\config\Radar"
                  onChange={(e) => setUnitDir(e.target.value)}
                />
                <Button icon={FolderOpen} onClick={browse}>Browse</Button>
              </div>
            </Field>
            <Field label="Name" htmlFor="u-name">
              <Input
                id="u-name" value={name} required placeholder="Defaults to the folder name"
                onChange={(e) => setName(e.target.value)} className="!font-sans"
              />
            </Field>
            {initial && (
              <p className="text-meta text-slate-500">
                Saving reloads the folder, so it is also how XML edits take effect. The
                console history of this connection is cleared.
              </p>
            )}

            {error && (
              <div className="flex items-start gap-2 rounded-lg border border-rose-900/60 bg-rose-950/30 p-2.5">
                <AlertCircle size={14} className="mt-px shrink-0 text-rose-400" />
                <pre className="min-w-0 whitespace-pre-wrap font-mono text-body text-rose-300">
                  {error}
                </pre>
              </div>
            )}
          </div>

          <footer className="flex shrink-0 items-center justify-end gap-2 border-t border-slate-800 bg-slate-900 px-4 py-3">
            <Button onClick={onClose}>Cancel</Button>
            <Button
              type="submit" variant="primary" disabled={busy}
              icon={busy ? Loader2 : Save}
              className={cx(busy && '[&_svg]:animate-spin')}
            >
              {busy ? 'Loading…' : initial ? 'Save and reload' : 'Add unit'}
            </Button>
          </footer>
        </form>
      </div>

      {picking && (
        <FilePickerModal
          mode="open"
          title="Select the unit's connection.json"
          suffix=".json"
          onPick={(path) => {
            choose(parentOf(path));
            setPicking(false);
          }}
          onClose={() => setPicking(false)}
        />
      )}
    </div>
  );
}
