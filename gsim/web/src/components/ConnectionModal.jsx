/**
 * Create / Edit connection.
 *
 * Enforces GSim's stricter contract client-side for immediate feedback (at
 * least one peer, at least one Structures module), but the server is the real
 * gate (`gsim/api/models.py`) and its errors are surfaced verbatim -- a config
 * core rejects should read as "connections 'A' and 'B' both use unitCode 7",
 * not "request failed".
 */
import React, { useEffect, useRef, useState } from 'react';
import { AlertCircle, FolderOpen, Loader2, Plus, Save, Trash2, X } from 'lucide-react';
import { Badge, Button, Field, IconButton, Input, PathInput, Select, Switch, cx, sideLabel } from './ui';
import FilePickerModal from './FilePickerModal';
import DdsTopicsModal from './DdsTopicsModal';
import { api } from '../api';
import { hex } from '../lib/format';

//: Only present inside the pywebview desktop shell -- `--server`/browser mode
//: has no native file dialog, so the Browse button hides rather than errors.
const canBrowseFiles = () => typeof window !== 'undefined' && !!window.pywebview?.api?.browse_structures_file;

// Server-ish side first in each list: it is the default a new connection gets,
// so the listening half of a link is what you build without extra clicks.
const SIDES = {
  tcp: ['server', 'client'],
  udp: ['server', 'client'],
  multicast: ['receiver', 'sender'],
};
// DDS has no side: a node is one unit of a DDS Interface, and what it
// publishes and subscribes is the Interface's to say -- or, in IDL mode, the
// pyIdl files' topics it picks.
const PROTOCOLS = [...Object.keys(SIDES), 'dds'];

// Echo is a point-to-point heartbeat; core arms it per connected peer. It has
// no meaning for the fan-out protocols, so the section is hidden for them
// rather than offered and ignored.
const ECHO_PROTOCOLS = new Set(['tcp', 'udp']);

// A structures file defines the IRS for ONE link, so it belongs to a peer --
// even when there is only one. Multicast is the sole exception core makes:
// one sender fans out to many receivers over a single shared IRS, so a
// connection-level list stays legal there (and only there).
const FANS_OUT = new Set(['multicast']);
const sharedStructures = (form) => FANS_OUT.has(form.protocol);

// core never reads "ip" (the remote address) for a listening endpoint -- a
// TCP/UDP server binds only `local_ip` and learns its peer from whoever
// connects; DDS is data-centric and doesn't use either IP at all. Offering
// the field there is offering a value nothing will ever use. `ip` still goes
// out in the submitted config either way (core requires the key); it is just
// pinned to a harmless default instead of asked of the user.
const remoteIpVisible = (form) => {
  if (form.protocol === 'multicast') return true;   // the group address, needed by both sides
  return form.side === 'client';
};
const remoteIpLabel = (form) => (form.protocol === 'multicast' ? 'Multicast IP' : 'Remote IP');
const HIDDEN_IP_DEFAULT = '0.0.0.0';

const BLANK_PEER = {
  name: '', port: '', unitCode: '', structures: [''],
  // Per-peer echo override -- blank means "inherit the connection's default".
  echo_opcode: '', echo_interval: '', echo_timeout: '',
};

const BLANK = {
  name: '', protocol: 'tcp', side: 'server', ip: '127.0.0.1', local_ip: '127.0.0.1',
  // No default port or unitCode: a silently-accepted 0 is worse than an empty
  // required field, because 0 is a legal value the user never chose.
  unitCode: '', peers: [{ ...BLANK_PEER }], structures: [''],
  echo_opcode: '', echo_interval: '', echo_timeout: '',
  // DDS. Blank domain/QoS are filled with core's defaults once fetched.
  dds_interface: '', unit: '', domain_id: '', qos_file: '',
  // DDS IDL mode: pyIdl files and {topic: 'both'|'publish'|'subscribe'|'off'};
  // null until the first catalogue load fills it.
  dds_mode: 'interface', dds_idl: [''], use_topics: null,
  // DDS auto attributes (GSim only): stamp a blank time, fill a blank A_sourceID.
  stamp_time: true, source_id: { A_platformId: '0', A_systemId: '0', A_moduleId: '0' },
};

// The three `T_Identifier` fields of `A_sourceID`, with their IDL integer ranges.
const SOURCE_ID_FIELDS = [
  ['A_platformId', -(2 ** 31), 2 ** 31 - 1],
  ['A_systemId', -(2 ** 15), 2 ** 15 - 1],
  ['A_moduleId', -(2 ** 15), 2 ** 15 - 1],
];

const canBrowseQos = () => typeof window !== 'undefined' && !!window.pywebview?.api?.browse_qos_file;
const canBrowseIdl = () => typeof window !== 'undefined' && !!window.pywebview?.api?.browse_idl_files;

/**
 * Parse a unit/op code written as decimal ("31") or 0x-prefixed hex ("0x1F").
 * Returns null when it is not a number at all, so the caller can reject it
 * rather than silently sending NaN.
 *
 * Bare hex ("1f") is deliberately NOT accepted: without the prefix there is no
 * way to tell "10" meaning ten from "10" meaning sixteen, and silently picking
 * one would corrupt a unit code.
 */
function parseCode(raw) {
  const text = String(raw ?? '').trim();
  if (text === '') return null;
  if (/^0[xX][0-9a-fA-F]+$/.test(text)) return parseInt(text.slice(2), 16);
  if (/^\d+$/.test(text)) return parseInt(text, 10);
  return null;
}

/**
 * Input mask for code fields: only characters that can appear in a decimal or
 * 0x-hex literal survive keystroke-by-keystroke, so an unparseable value can
 * never be typed in the first place.
 *
 * `x` is allowed only as the second character of a leading `0`, and the
 * hex letters a-f only once that prefix exists.
 */
function maskCode(raw) {
  const text = String(raw ?? '').replace(/\s+/g, '');
  if (/^0[xX]/.test(text)) {
    return `0x${text.slice(2).replace(/[^0-9a-fA-F]/g, '').toUpperCase()}`;
  }
  // Permit the moment mid-typing where the user has just entered "0" and is
  // about to type "x"; everything else collapses to digits.
  const digits = text.replace(/[^0-9xX]/g, '');
  if (/^0[xX]$/.test(digits)) return '0x';
  return digits.replace(/[^0-9]/g, '');
}

const codeInvalid = (raw, max) => {
  const value = parseCode(raw);
  return value === null || value < 0 || value > max;
};

/**
 * IPv4 input mask: digits only, auto-dotted after each 3-digit octet, capped
 * at four octets of <= 255.
 *
 * Typed dots are honoured too, so "10.0.0.1" (octets shorter than 3 digits)
 * still works -- auto-dotting alone could never produce it, since it only
 * fires when an octet fills up.
 */
function maskIp(raw, previous) {
  // Backspacing over an auto-inserted dot must stick, not be re-added.
  if (previous && previous.endsWith('.') && raw === previous.slice(0, -1)) return raw;

  const octets = [];
  let current = '';
  let openSeparator = false;   // last thing consumed ended an octet

  for (const char of raw) {
    if (octets.length === 4) break;
    if (char === '.') {
      if (current !== '') { octets.push(current); current = ''; openSeparator = true; }
      continue;
    }
    if (!/\d/.test(char)) continue;
    current += char;
    openSeparator = false;
    if (current.length === 3) { octets.push(current); current = ''; openSeparator = true; }
  }

  const parts = octets.map((octet) => String(Math.min(255, parseInt(octet, 10))));
  if (current !== '') parts.push(current);

  // Emit the implied dot so the caret lands in the next octet on its own.
  return parts.join('.') + (openSeparator && parts.length < 4 ? '.' : '');
}

export default function ConnectionModal({ initial, onSubmit, onClose }) {
  const [form, setForm] = useState(() => ({ ...BLANK, ...(initial ?? {}) }));
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  // pywebview injects `window.pywebview` asynchronously (its own
  // `pywebviewready` event, after our own mount), so a plain one-shot check
  // at render time would miss it if the modal opens early.
  const [canBrowse, setCanBrowse] = useState(canBrowseFiles);
  // Where the current click STARTED. A click event fires on the nearest common
  // ancestor of mousedown and mouseup, so selecting text inside the dialog and
  // releasing over the backdrop would otherwise register as a backdrop click
  // and discard the form mid-edit.
  const pressStartedOnBackdrop = useRef(false);

  const isDds = form.protocol === 'dds';
  // DDS only: 'connection' or 'auto' (the Auto attributes tab).
  const [tab, setTab] = useState('connection');
  const showEcho = ECHO_PROTOCOLS.has(form.protocol);
  const showSharedStructures = sharedStructures(form);

  // DDS: the units the chosen Interface defines, fetched whenever its path
  // changes, so the unit is picked from a list rather than typed.
  const [ddsUnits, setDdsUnits] = useState(null);
  const [ddsError, setDdsError] = useState(null);
  const [ddsLoading, setDdsLoading] = useState(false);

  useEffect(() => {
    if (!isDds) return undefined;
    let cancelled = false;
    api.ddsDefaults().then(
      (defaults) => !cancelled && setForm((f) => ({
        ...f,
        domain_id: f.domain_id === '' ? defaults.domain_id : f.domain_id,
        qos_file: f.qos_file === '' ? defaults.qos_file : f.qos_file,
      })),
      (err) => !cancelled && setError(err.message),
    );
    return () => { cancelled = true; };
  }, [isDds]);

  const ddsInterface = form.dds_interface.trim();
  useEffect(() => {
    if (!isDds || !ddsInterface) {
      setDdsUnits(null);
      setDdsError(null);
      return undefined;
    }
    let cancelled = false;
    // Debounced: the path is usually typed or pasted, and each lookup imports
    // the Interface (and Connext with it).
    const timer = setTimeout(() => {
      setDdsLoading(true);
      api.ddsUnits(ddsInterface).then(
        (result) => {
          if (cancelled) return;
          setDdsUnits(result);
          setDdsError(null);
          // Keep a still-valid choice (Edit); otherwise start on the first unit.
          setForm((f) => (result.units.some((u) => u.name === f.unit)
            ? f
            : { ...f, unit: result.units[0]?.name ?? '' }));
        },
        (err) => {
          if (cancelled) return;
          setDdsUnits(null);
          setDdsError(err.message);
        },
      ).finally(() => !cancelled && setDdsLoading(false));
    }, 300);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [isDds, ddsInterface]);
  const chosenUnit = ddsUnits?.units.find((u) => u.name === form.unit) ?? null;

  // DDS IDL mode: every topic of the pyIdl files, refetched when the list changes.
  const isIdl = isDds && form.dds_mode === 'idl';
  const [idlTopics, setIdlTopics] = useState(null);
  const [idlError, setIdlError] = useState(null);
  const [idlLoading, setIdlLoading] = useState(false);
  const [topicsOpen, setTopicsOpen] = useState(false);
  // A saved map (Edit) leaves out topics that were off; after the first load
  // a missing topic is a new one, which starts on both.
  const idlSeeded = useRef(false);
  const idlFiles = form.dds_idl.map((file) => file.trim()).filter(Boolean);
  const idlKey = idlFiles.join('\n');
  useEffect(() => {
    if (!isIdl || !idlFiles.length) {
      setIdlTopics(null);
      setIdlError(null);
      return undefined;
    }
    let cancelled = false;
    const timer = setTimeout(() => {
      setIdlLoading(true);
      api.ddsTopics(idlFiles).then(
        (result) => {
          if (cancelled) return;
          setIdlTopics(result.topics);
          setIdlError(null);
          setForm((f) => {
            const missing = !idlSeeded.current && f.use_topics ? 'off' : 'both';
            idlSeeded.current = true;
            const next = {};
            for (const topic of result.topics) next[topic.name] = f.use_topics?.[topic.name] ?? missing;
            return { ...f, use_topics: next };
          });
        },
        (err) => {
          if (cancelled) return;
          setIdlTopics(null);
          setIdlError(err.message);
        },
      ).finally(() => !cancelled && setIdlLoading(false));
    }, 300);
    return () => { cancelled = true; clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isIdl, idlKey]);
  const idlCounts = Object.values(form.use_topics ?? {}).reduce(
    (counts, direction) => ({
      publish: counts.publish + (direction === 'both' || direction === 'publish'),
      subscribe: counts.subscribe + (direction === 'both' || direction === 'subscribe'),
    }),
    { publish: 0, subscribe: 0 },
  );

  useEffect(() => {
    const onKey = (event) => event.key === 'Escape' && onClose();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  useEffect(() => {
    if (canBrowse) return;
    const onReady = () => setCanBrowse(canBrowseFiles());
    window.addEventListener('pywebviewready', onReady);
    return () => window.removeEventListener('pywebviewready', onReady);
  }, [canBrowse]);

  /** Where a picked path should be written back. `peerIndex === null` targets
   *  the connection-level list; `field` targets a single DDS path field. Held
   *  in state while the in-app picker is open, since that modal reports its
   *  result asynchronously. */
  const [picking, setPicking] = useState(null);

  const applyStructurePath = (path, { index, peerIndex, field }) => {
    if (field === 'dds_idl') {
      set('dds_idl', form.dds_idl.map((s, i) => (i === index ? path : s)));
    } else if (field) {
      set(field, path);
    } else if (peerIndex === null) {
      set('structures', form.structures.map((s, i) => (i === index ? path : s)));
    } else {
      setPeerStructures(peerIndex, (list) => list.map((s, i) => (i === index ? path : s)));
    }
  };

  /** Native dialog in the desktop shell, in-app picker in a browser tab. The
   *  button is offered EITHER WAY -- previously it only appeared under
   *  pywebview, so `--server` mode had no way to browse at all. */
  const browseForStructureFile = async (index, peerIndex = null, startPath = null) => {
    if (!canBrowse) return setPicking({ index, peerIndex, startPath });
    try {
      const path = await window.pywebview.api.browse_structures_file();
      if (path) applyStructurePath(path, { index, peerIndex });
    } catch (err) {
      setError(err.message ?? String(err));
    }
  };

  /** The DDS Interface is a `.py` like a structures file; the QoS file is XML. */
  const browseForDdsFile = async (field, index = null) => {
    const isQos = field === 'qos_file';
    const startPath = directoryOf(index === null ? form[field] : form[field][index]);
    try {
      if (isQos && canBrowseQos()) {
        const path = await window.pywebview.api.browse_qos_file(form.qos_file || null);
        if (path) set(field, path);
      } else if (field === 'dds_idl' && canBrowseIdl()) {
        const paths = await window.pywebview.api.browse_idl_files();
        if (!paths.length) return;
        // The picked files take this row's place; blanks and repeats are dropped.
        const next = form.dds_idl.flatMap((s, i) => (i === index ? paths : [s]));
        const unique = [...new Set(next.map((s) => s.trim()).filter(Boolean))];
        set('dds_idl', unique.length ? unique : ['']);
      } else if (!isQos && canBrowse) {
        const path = await window.pywebview.api.browse_structures_file();
        if (path) applyStructurePath(path, { index, field });
      } else {
        setPicking({
          field, index, suffix: isQos ? '.xml' : '.py',
          startPath: isQos ? (await api.fileRoots()).qos ?? startPath : startPath,
          title: isQos ? 'Select a DDS QoS file'
            : field === 'dds_idl' ? 'Select a pyIdl file' : 'Select a DDS Interface',
        });
      }
    } catch (err) {
      setError(err.message ?? String(err));
    }
  };

  const setPeerStructures = (peerIndex, update) =>
    setForm((f) => ({
      ...f,
      peers: f.peers.map((peer, i) =>
        i === peerIndex ? { ...peer, structures: update(peer.structures ?? ['']) } : peer,
      ),
    }));

  const set = (key, value) => setForm((f) => ({ ...f, [key]: value }));
  const setPeer = (index, key, value) =>
    setForm((f) => ({
      ...f,
      peers: f.peers.map((peer, i) => (i === index ? { ...peer, [key]: value } : peer)),
    }));

  const submitDds = async () => {
    if (!isIdl && !form.unit) {
      return setError(ddsError ?? 'Pick a DDS Interface, then the unit this connection is.');
    }
    const useTopics = Object.fromEntries(
      Object.entries(form.use_topics ?? {}).filter(([, direction]) => direction !== 'off'));
    if (isIdl && !idlTopics) {
      return setError(idlError ?? 'Add a pyIdl file and wait for its topics to load.');
    }
    if (isIdl && !Object.keys(useTopics).length) {
      return setError('Pick at least one topic to publish or subscribe.');
    }
    const domain = String(form.domain_id).trim();
    if (domain !== '' && !/^\d+$/.test(domain)) {
      return setError('Domain ID must be a non-negative whole number.');
    }
    const badSource = SOURCE_ID_FIELDS.find(([key, min, max]) => {
      const text = String(form.source_id[key]).trim();
      return !/^-?\d+$/.test(text) || Number(text) < min || Number(text) > max;
    });
    if (badSource) {
      return setError(`Auto attributes: ${badSource[0]} must be a whole number from ${badSource[1]} to ${badSource[2]}.`);
    }
    setBusy(true);
    setError(null);
    try {
      await onSubmit({
        name: form.name,
        protocol: 'dds',
        ...(isIdl
          ? { dds_idl: idlFiles, use_topics: useTopics }
          : { dds_interface: ddsInterface, unit: form.unit }),
        domain_id: domain === '' ? null : Number(domain),
        qos_file: String(form.qos_file ?? '').trim() || null,
        auto_attributes: {
          stamp_time: form.stamp_time,
          source_id: Object.fromEntries(
            SOURCE_ID_FIELDS.map(([key]) => [key, Number(String(form.source_id[key]).trim())])),
        },
      });
      onClose();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const submit = async (event) => {
    event.preventDefault();
    if (isDds) return submitDds();

    // Codes accept hex, so they are text inputs -- `required` alone cannot
    // catch "0xZZ". Validate before we let anything reach the API.
    if (codeInvalid(form.unitCode, 0xff)) {
      return setError("Our unitCode must be 0-255 (decimal, or hex like 0x1F).");
    }
    const badPeer = form.peers.find((peer) => codeInvalid(peer.unitCode, 0xff));
    if (badPeer) {
      return setError(`Connected unit "${badPeer.name || '—'}": unitCode must be 0-255 (or hex like 0x1F).`);
    }
    if (showEcho && form.echo_opcode !== '' && codeInvalid(form.echo_opcode, 0xffff)) {
      return setError('Echo opCode must be 0-65535 (decimal, or hex like 0x003C).');
    }
    if (showEcho) {
      const badEchoPeer = form.peers.find(
        (peer) => peer.echo_opcode !== '' && codeInvalid(peer.echo_opcode, 0xffff),
      );
      if (badEchoPeer) {
        return setError(
          `Connected unit "${badEchoPeer.name || '—'}": echo opCode must be 0-65535 (decimal, or hex like 0x003C).`,
        );
      }
      const mistimedPeer = form.peers.find(
        (peer) =>
          peer.echo_interval !== '' && peer.echo_timeout !== '' &&
          Number(peer.echo_timeout) <= Number(peer.echo_interval),
      );
      if (mistimedPeer) {
        return setError(`Connected unit "${mistimedPeer.name || '—'}": echo timeout must exceed interval.`);
      }
    }

    // Mirror the server's rule so the reason is visible before a round trip.
    const clean = (list) => (list ?? []).filter((s) => s.trim());
    if (!showSharedStructures) {
      const bare = form.peers.filter((peer) => clean(peer.structures).length === 0);
      if (bare.length) {
        return setError(
          `Connected unit${bare.length > 1 ? 's' : ''} ` +
          `${bare.map((p) => `"${p.name || '—'}"`).join(', ')}: ` +
          'each unit needs its own IRS structures. A structures file defines the messages ' +
          'for one link, so with several connected units there is no shared list to fall back on.',
        );
      }
    }

    // The form state carries the DDS fields too; IrsConnectionCreate forbids extra keys.
    const {
      dds_interface, unit, domain_id, qos_file, dds_mode, dds_idl, use_topics,
      stamp_time, source_id, ...irsForm
    } = form;
    setBusy(true);
    setError(null);
    try {
      await onSubmit({
        ...irsForm,
        // Pinned rather than asked for once the field is hidden -- core still
        // requires the key, it just never reads it for a listening endpoint.
        ip: remoteIpVisible(form) ? form.ip : HIDDEN_IP_DEFAULT,
        unitCode: parseCode(form.unitCode),
        peers: form.peers.map((peer) => ({
          ...peer,
          port: Number(peer.port),
          unitCode: parseCode(peer.unitCode),
          structures: showSharedStructures ? null : clean(peer.structures),
          // Same reasoning as the connection-level echo keys below: never
          // submit a value for a protocol/peer that can no longer see it.
          echo_opcode: !showEcho || peer.echo_opcode === '' ? null : parseCode(peer.echo_opcode),
          echo_interval: !showEcho || peer.echo_interval === '' ? null : Number(peer.echo_interval),
          echo_timeout: !showEcho || peer.echo_timeout === '' ? null : Number(peer.echo_timeout),
        })),
        // Never submit a connection-level list when it is not legal -- a value
        // left behind by adding a peer would be rejected by core, same
        // defensive strip the echo keys get below.
        structures: showSharedStructures ? clean(form.structures) : [],
        // Never submit echo keys for a protocol that does not offer them --
        // otherwise a value left behind by switching protocol would arm a
        // heartbeat the user can no longer see or edit.
        echo_opcode: !showEcho || form.echo_opcode === '' ? null : parseCode(form.echo_opcode),
        echo_interval: !showEcho || form.echo_interval === '' ? null : Number(form.echo_interval),
        echo_timeout: !showEcho || form.echo_timeout === '' ? null : Number(form.echo_timeout),
      });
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
        // Close only when the press both STARTED and ENDED on the backdrop.
        if (event.target === event.currentTarget && pressStartedOnBackdrop.current) onClose();
      }}
    >
      <div
        onMouseDown={(event) => event.stopPropagation()}
        className="flex max-h-[88vh] w-full max-w-2xl flex-col overflow-hidden rounded-xl border border-slate-700 bg-slate-900 shadow-2xl shadow-slate-950/70"
      >
        <header className="flex shrink-0 items-center gap-2 border-b border-slate-800 px-4 py-3">
          <h2 className="text-title font-semibold text-slate-100">
            {initial ? 'Edit Connection' : 'New Connection'}
          </h2>
          <IconButton icon={X} title="Close" onClick={onClose} className="ml-auto" />
        </header>

        {isDds && (
          <nav role="tablist" className="flex shrink-0 gap-1 border-b border-slate-800 px-4">
            {[['connection', 'Connection'], ['auto', 'Auto attributes']].map(([key, label]) => (
              <button
                key={key} type="button" role="tab" aria-selected={tab === key}
                onClick={() => setTab(key)}
                className={cx(
                  '-mb-px border-b-2 px-2.5 py-2 text-body font-medium transition-colors',
                  tab === key ? 'border-sky-500 text-slate-100' : 'border-transparent text-slate-400 hover:text-slate-200',
                )}
              >
                {label}
              </button>
            ))}
          </nav>
        )}

        <form onSubmit={submit} className="flex min-h-0 flex-1 flex-col">
          <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4">
            {isDds && tab === 'auto' ? <AutoAttributes form={form} set={set} /> : (<>
            <Section title="Identity">
              <Field label="Name" htmlFor="c-name">
                <Input
                  id="c-name" value={form.name} required
                  placeholder="Insert simulated unit name"
                  onChange={(e) => set('name', e.target.value)} className="!font-sans"
                />
              </Field>
              <div className="flex gap-3">
                <Field label="Protocol">
                  <Select
                    value={form.protocol}
                    onChange={(e) => {
                      set('protocol', e.target.value);
                      if (SIDES[e.target.value]) set('side', SIDES[e.target.value][0]);
                    }}
                  >
                    {PROTOCOLS.map((p) => <option key={p} value={p}>{p}</option>)}
                  </Select>
                </Field>
                {!isDds && (<>
                <Field label="Side">
                  <Select value={form.side} onChange={(e) => set('side', e.target.value)}>
                    {SIDES[form.protocol].map((s) => (
                      <option key={s} value={s}>{sideLabel(form.protocol, s)}</option>
                    ))}
                  </Select>
                </Field>
                {/* Text, not number, so "0x1F" can be typed. */}
                <Field label="Our unitCode" hint="decimal or 0x hex">
                  <Input
                    value={form.unitCode} required inputMode="text" placeholder="0x00"
                    onChange={(e) => set('unitCode', maskCode(e.target.value))}
                  />
                </Field>
                </>)}
              </div>
              {!isDds && (
              <div className="flex gap-3">
                {/* Hidden for a listening endpoint (tcp/udp server, any DDS
                    side): core never reads this address for one, it only
                    binds `local_ip` and learns its peer from who connects.
                    Multicast keeps it always, relabeled -- the group address
                    is needed by senders and receivers alike. */}
                {remoteIpVisible(form) && (
                  <Field label={remoteIpLabel(form)}>
                    <Input
                      value={form.ip} required inputMode="numeric" placeholder="0.0.0.0"
                      onChange={(e) => set('ip', maskIp(e.target.value, form.ip))}
                    />
                  </Field>
                )}
                <Field label="Local IP">
                  <Input
                    value={form.local_ip} inputMode="numeric" placeholder="0.0.0.0"
                    onChange={(e) => set('local_ip', maskIp(e.target.value, form.local_ip))}
                  />
                </Field>
              </div>
              )}
            </Section>

            {isDds && (
              <Section
                title="DDS"
                hint={isIdl
                  ? 'no Interface: pick the pyIdl files and the topics this node uses'
                  : 'the Interface decides our unit code, our peers and our topics'}
              >
                <ModeSwitch value={form.dds_mode} onChange={(mode) => set('dds_mode', mode)} />
                {isIdl ? (<>
                <div className="flex flex-col gap-1.5">
                  <span className="text-meta font-medium text-slate-500">pyIdl files</span>
                  {form.dds_idl.map((entry, index) => (
                    <div key={index} className="flex items-end gap-2">
                      <Field>
                        <PathInput
                          aria-label={`pyIdl file ${index + 1}`}
                          value={entry} required placeholder="C:\path\to\pyIdl\Radar_PSM.py"
                          onChange={(e) => set('dds_idl', form.dds_idl.map((s, i) => (i === index ? e.target.value : s)))}
                        />
                      </Field>
                      <IconButton
                        icon={FolderOpen} title="Browse for a pyIdl file"
                        onClick={() => browseForDdsFile('dds_idl', index)}
                      />
                      <IconButton
                        icon={Trash2} title="Remove file" variant="danger"
                        disabled={form.dds_idl.length === 1}
                        onClick={() => set('dds_idl', form.dds_idl.filter((_, i) => i !== index))}
                      />
                    </div>
                  ))}
                  <div>
                    <AddButton onClick={() => set('dds_idl', [...form.dds_idl, ''])}>Add IDL file</AddButton>
                  </div>
                </div>
                {idlError && (
                  <p className="font-mono text-body text-rose-300">{idlError}</p>
                )}
                <div className="flex items-center gap-3">
                  <span className="font-mono text-meta text-slate-500">
                    {idlLoading ? 'loading…'
                      : idlTopics ? `${idlTopics.length} topics · ${idlCounts.publish} publish · ${idlCounts.subscribe} subscribe`
                        : 'no topics yet'}
                  </span>
                  <Button
                    className="ml-auto" disabled={!idlTopics || idlLoading}
                    onClick={() => setTopicsOpen(true)}
                  >
                    Topics…
                  </Button>
                </div>
                </>) : (<>
                <div className="flex items-end gap-2">
                  <Field label="DDS Interface">
                    <PathInput
                      value={form.dds_interface} required placeholder="C:\path\to\dds_interface.py"
                      onChange={(e) => set('dds_interface', e.target.value)}
                    />
                  </Field>
                  <IconButton
                    icon={FolderOpen} title="Browse for a DDS Interface"
                    onClick={() => browseForDdsFile('dds_interface')}
                  />
                </div>
                <Field
                  label="Unit"
                  hint={ddsLoading ? 'loading…' : ddsUnits?.system}
                >
                  <Select
                    value={form.unit}
                    disabled={!ddsUnits}
                    onChange={(e) => set('unit', e.target.value)}
                  >
                    {!ddsUnits && <option value="">— pick an Interface first —</option>}
                    {ddsUnits?.units.map((u) => (
                      <option key={u.name} value={u.name}>{u.name} ({hex(u.unit_code, 2)})</option>
                    ))}
                  </Select>
                </Field>
                {ddsError && (
                  <p className="font-mono text-body text-rose-300">{ddsError}</p>
                )}
                {chosenUnit && (
                  <p className="font-mono text-meta leading-relaxed text-slate-500">
                    publishes {chosenUnit.publish.join(', ') || '—'}
                    <br />
                    subscribes {chosenUnit.subscribe.join(', ') || '—'}
                  </p>
                )}
                </>)}
                <div className="flex items-end gap-2">
                  <Field label="Domain ID" className="max-w-24">
                    <Input
                      value={form.domain_id} inputMode="numeric" placeholder="—"
                      onChange={(e) => set('domain_id', e.target.value.replace(/[^0-9]/g, ''))}
                    />
                  </Field>
                  <Field label="QoS file">
                    <PathInput
                      value={form.qos_file} placeholder="core's default"
                      onChange={(e) => set('qos_file', e.target.value)}
                    />
                  </Field>
                  <IconButton
                    icon={FolderOpen} title="Browse for a QoS XML file"
                    onClick={() => browseForDdsFile('qos_file')}
                  />
                </div>
              </Section>
            )}

            {!isDds && (
            <Section
              title="Connected units"
              hint={
                showSharedStructures
                  ? "each unit's own unitCode selects its parse layout"
                  : "each unit's own unitCode selects its parse layout — and its own IRS structures"
              }
              action={
                <AddButton
                  onClick={() => set('peers', [...form.peers, { ...BLANK_PEER }])}
                >
                  Add connected unit
                </AddButton>
              }
            >
              {form.peers.map((peer, index) => (
                // A unit with its own structures is a GROUP of related fields,
                // not a card: it already sits inside the section's fieldset, so
                // a border and a fill here stacked modal -> fieldset -> card ->
                // echo block, four nested boxes deep, and the fields drowned in
                // chrome. `FieldRenderer` solved exactly this for nested structs
                // -- depth 0 gets a card, deeper levels get a rule and an indent
                // guide -- and the same rule applies here.
                <div
                  key={index}
                  className={cx(
                    'flex flex-col gap-2',
                    !showSharedStructures &&
                      'border-l-2 border-slate-800 pl-2.5 pt-0.5',
                    !showSharedStructures && index > 0 && 'mt-1',
                  )}
                >
                  <div className="flex items-end gap-2">
                    <Field label={index === 0 || !showSharedStructures ? 'Name' : undefined}>
                      <Input
                        aria-label="Name" value={peer.name} required placeholder="Insert connected unit name"
                        onChange={(e) => setPeer(index, 'name', e.target.value)}
                        className="!font-sans"
                      />
                    </Field>
                    <Field
                      label={index === 0 || !showSharedStructures ? 'Port' : undefined}
                      className="max-w-24"
                    >
                      <Input
                        type="number" min={0} max={65535} value={peer.port} required placeholder="—"
                        aria-label="Port"
                        onChange={(e) => setPeer(index, 'port', e.target.value)}
                      />
                    </Field>
                    <Field
                      label={index === 0 || !showSharedStructures ? 'unitCode' : undefined}
                      className="max-w-24"
                    >
                      <Input
                        aria-label="unitCode" value={peer.unitCode} required placeholder="0x00"
                        onChange={(e) => setPeer(index, 'unitCode', maskCode(e.target.value))}
                      />
                    </Field>
                    <IconButton
                      icon={Trash2} title="Remove connected unit" variant="danger"
                      disabled={form.peers.length === 1}
                      onClick={() => set('peers', form.peers.filter((_, i) => i !== index))}
                      className="mb-px"
                    />
                  </div>

                  {!showSharedStructures && (
                    <StructureList
                      label="IRS structures for this link"
                      entries={peer.structures ?? ['']}
                      onChange={(update) => setPeerStructures(index, update)}
                      onBrowse={(entryIndex, startPath) =>
                        browseForStructureFile(entryIndex, index, startPath)}
                    />
                  )}

                  {showEcho && (
                    <PeerEchoFields peer={peer} onChange={(key, value) => setPeer(index, key, value)} />
                  )}
                </div>
              ))}
            </Section>
            )}

            {/* Only shown when ONE list can honestly describe the whole
                connection: a single link, or multicast where one sender fans
                out to many receivers over a shared IRS. With several
                point-to-point units each declares its own, above. */}
            {showSharedStructures && (
              <Section
                title="IRS structures"
                badge={<Badge tone="amber">required</Badge>}
                hint={
                  FANS_OUT.has(form.protocol) && form.peers.length > 1
                    ? 'shared by every receiver — pick a .py structures file from anywhere on this machine'
                    : 'pick a .py structures file from anywhere on this machine'
                }
                action={
                  <AddButton onClick={() => set('structures', [...form.structures, ''])}>
                    Add module
                  </AddButton>
                }
              >
                <StructureList
                  entries={form.structures}
                  onChange={(update) => set('structures', update(form.structures))}
                  onBrowse={(index, startPath) =>
                    browseForStructureFile(index, null, startPath)}
                />
              </Section>
            )}

            {/* Point-to-point heartbeat only: hidden for multicast/DDS. */}
            {showEcho && (
              <Section title="Echo settings" hint="optional — timeout must exceed interval">
                <div className="flex gap-3">
                  <Field label="echo opCode" hint="decimal or 0x hex">
                    <Input value={form.echo_opcode} placeholder="—"
                           onChange={(e) => set('echo_opcode', maskCode(e.target.value))} />
                  </Field>
                  <Field label="interval (s)">
                    <Input type="number" step="any" value={form.echo_interval} placeholder="1.0"
                           onChange={(e) => set('echo_interval', e.target.value)} />
                  </Field>
                  <Field label="timeout (s)">
                    <Input type="number" step="any" value={form.echo_timeout} placeholder="5.0"
                           onChange={(e) => set('echo_timeout', e.target.value)} />
                  </Field>
                </div>
              </Section>
            )}
            </>)}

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
              {busy ? 'Working…' : initial ? 'Save changes' : 'Create connection'}
            </Button>
          </footer>
        </form>
      </div>

      {/* Browser-mode fallback for Browse. Rendered inside this modal so it
          layers above it; the desktop shell never reaches here. */}
      {topicsOpen && (
        <DdsTopicsModal
          topics={idlTopics}
          value={form.use_topics}
          onDone={(next) => { set('use_topics', next); setTopicsOpen(false); }}
          onClose={() => setTopicsOpen(false)}
        />
      )}
      {picking && (
        <FilePickerModal
          mode="open"
          title={picking.title ?? 'Select an IRS structures file'}
          suffix={picking.suffix ?? '.py'}
          startPath={picking.startPath}
          onPick={(path) => applyStructurePath(path, picking)}
          onClose={() => setPicking(null)}
        />
      )}
    </div>
  );
}

/** The Auto attributes tab: what GSim fills into every sample a DDS connection sends. */
function AutoAttributes({ form, set }) {
  return (
    <Section title="Auto attributes" hint="filled into every message this connection sends, unless the message sets its own">
      <div className="flex items-center gap-2.5">
        <Switch
          on={form.stamp_time} label="Set message time automatically"
          onClick={() => set('stamp_time', !form.stamp_time)}
        />
        <span className="text-body text-slate-300">Set message time automatically</span>
        <span className="font-mono text-meta text-slate-500">A_timeOfDataGeneration</span>
      </div>
      <div className="flex flex-col gap-1.5">
        <span className="text-meta font-medium text-slate-500">Default source ID · A_sourceID</span>
        <div className="flex gap-3">
          {SOURCE_ID_FIELDS.map(([key]) => (
            <Field key={key} label={key}>
              <Input
                value={form.source_id[key]} inputMode="numeric" placeholder="0"
                onChange={(e) => set('source_id', { ...form.source_id, [key]: e.target.value.replace(/[^0-9-]/g, '') })}
              />
            </Field>
          ))}
        </div>
      </div>
    </Section>
  );
}

/** The DDS Interface | IDL segmented switch. */
function ModeSwitch({ value, onChange }) {
  return (
    <div className="inline-flex self-start rounded-md border border-slate-700 bg-slate-950/60 p-0.5">
      {[['interface', 'Interface'], ['idl', 'IDL']].map(([mode, label]) => (
        <button
          key={mode} type="button" aria-pressed={value === mode}
          onClick={() => onChange(mode)}
          className={cx(
            'rounded px-3 py-1 text-meta font-medium transition-colors',
            value === mode ? 'bg-slate-700 text-slate-100' : 'text-slate-400 hover:text-slate-200',
          )}
        >
          {label}
        </button>
      ))}
    </div>
  );
}

function Section({ title, hint, badge, action, children }) {
  return (
    <fieldset className="rounded-lg border border-slate-800 bg-slate-950/40 p-3">
      <legend className="flex items-center gap-2 px-1 text-body font-semibold text-slate-400">
        {title}
        {badge}
      </legend>
      {hint && <p className="mb-2 text-meta text-slate-500">{hint}</p>}
      <div className="flex flex-col gap-2.5">{children}</div>
      {action && <div className="mt-2.5">{action}</div>}
    </fieldset>
  );
}

/**
 * The editable list of IRS structures modules, used at both levels: once per
 * peer when each link has its own, or once for the connection when a single
 * list legitimately covers it.
 */
/** The directory part of a path entry, so re-browsing an already-filled row
 *  opens where that file lives rather than back at the last-used default.
 *  Returns null for a dotted module name, which has no directory. */
function directoryOf(entry) {
  const cut = Math.max(String(entry ?? '').lastIndexOf('\\'), String(entry ?? '').lastIndexOf('/'));
  return cut > 0 ? entry.slice(0, cut) : null;
}

function StructureList({ label, entries, onChange, onBrowse }) {
  const rows = entries.length ? entries : [''];
  return (
    <div className="flex flex-col gap-1.5">
      {label && (
        <div className="flex items-center justify-between">
          <span className="text-meta font-medium text-slate-500">
            {label}
          </span>
          <AddButton onClick={() => onChange((list) => [...list, ''])}>Add module</AddButton>
        </div>
      )}
      {rows.map((entry, index) => (
        <div key={index} className="flex items-end gap-2">
          <Field>
            {/* Abbreviated while idle so a browsed absolute path does not push
                its only meaningful part out of view; focusing reveals the real
                value, which is what gets submitted. */}
            <PathInput
              aria-label={`IRS structures file ${index + 1}`}
              value={entry} required placeholder="C:\path\to\messages.py"
              onChange={(e) =>
                onChange((list) => list.map((s, i) => (i === index ? e.target.value : s)))
              }
            />
          </Field>
          {/* Always offered: with no pywebview the click opens the in-app
              picker instead, rather than the button vanishing. */}
          <IconButton
            icon={FolderOpen} title="Browse for a structures file"
            onClick={() => onBrowse(index, directoryOf(entry))}
          />
          <IconButton
            icon={Trash2} title="Remove module" variant="danger"
            disabled={rows.length === 1}
            onClick={() => onChange((list) => list.filter((_, i) => i !== index))}
          />
        </div>
      ))}
    </div>
  );
}

/**
 * One peer's echo override -- the same three keys as the connection-level
 * Echo settings section, just scoped to this link. Blank fields fall back to
 * the connection's default (`EchoSettings.resolve`, core/connections/config.py);
 * a peer may override just one key (e.g. only the opcode) and still inherit
 * the rest.
 */
function PeerEchoFields({ peer, onChange }) {
  return (
    // One labelled ROW rather than a titled sub-block: the label sits beside
    // its three fields instead of above them, which removes a level of visual
    // nesting and a line of vertical space per unit. The "decimal or 0x hex"
    // hint is dropped here because the connection-level Echo settings section
    // below already carries it on the identical field -- saying it twice on one
    // screen taught nothing the second time.
    <div className="flex items-end gap-2 border-t border-slate-800/70 pt-2">
      <span
        className="mb-1.5 w-24 shrink-0 text-meta font-medium leading-tight text-slate-500"
        title="Blank inherits this connection's Echo settings"
      >
        Echo override
      </span>
      <Field label="opCode">
        <Input
          value={peer.echo_opcode ?? ''} placeholder="—"
          onChange={(e) => onChange('echo_opcode', maskCode(e.target.value))}
        />
      </Field>
      <Field label="interval (s)">
        <Input
          type="number" step="any" value={peer.echo_interval ?? ''} placeholder="—"
          onChange={(e) => onChange('echo_interval', e.target.value)}
        />
      </Field>
      <Field label="timeout (s)">
        <Input
          type="number" step="any" value={peer.echo_timeout ?? ''} placeholder="—"
          onChange={(e) => onChange('echo_timeout', e.target.value)}
        />
      </Field>
    </div>
  );
}

function AddButton({ onClick, children }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-800/60 px-2 py-1 text-meta font-medium text-slate-300 transition-colors hover:border-slate-600 hover:bg-slate-800 hover:text-slate-100 focus:outline-none focus-visible:ring-1 focus-visible:ring-sky-500"
    >
      <Plus size={11} />
      {children}
    </button>
  );
}
