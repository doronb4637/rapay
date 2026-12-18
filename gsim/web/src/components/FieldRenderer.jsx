/**
 * The recursive heart of the Inspector.
 *
 * One component renders every IRS field kind and renders *itself* for nested
 * structs and array items -- so struct-in-array-in-struct needs no special
 * case, however deep the layout goes.
 *
 * State flows by composition, not by paths: each level takes `value` plus an
 * `onChange(next)` and hands its children a narrowed pair. A leaf edit rebuilds
 * only its own branch, and the root's state *is* the payload dict the API
 * expects -- submitting is `JSON.stringify(value)`, no serialisation step.
 *
 * Two things travel alongside that state, and both are read-only passengers:
 *
 *   path   the dotted name of the field being rendered, assembled on the way
 *          down so a leaf can identify itself to the byte ruler. It is built
 *          with exactly the rules `leafOffsets` uses (`Emitters[0].PowerDbm`),
 *          because the two have to agree for a highlight to point at the right
 *          bytes.
 *   focus  which path is currently lit, in context rather than in props --
 *          it changes on every pointer move and every input focus, and
 *          threading it through six components by hand would put a prop on
 *          every one of them for the benefit of two.
 */
import React from 'react';
import { Braces, Hash, List, Plus, ToggleLeft, Trash2 } from 'lucide-react';
import { Field, FieldRow, IconButton, Input, LEAF_GRID, Select, ValueCell, cx } from './ui';
import {
  counterSource, controlChars, defaultFor, derivedCounters, dominantStruct, maxArrayItems,
  scalarError, splitIndex,
} from '../lib/schema';
import { memberName, shortName } from '../lib/format';

/**
 * Which field the byte ruler is currently lighting, and how to change it.
 *
 * Defaulted to an inert pair so `FieldRenderer` still works anywhere outside a
 * provider -- the highlight simply does nothing, which is the correct
 * behaviour for a form with no ruler above it.
 */
export const FieldFocus = React.createContext({ activePath: null, setActivePath: () => {} });

/** The child path for an array item, matching `leafOffsets`: the index belongs
 *  to the last segment (`Emitters[0]`), not to a segment of its own. */
export function itemPath(path, index) {
  if (path.length === 0) return [`[${index}]`];
  return [...path.slice(0, -1), `${path[path.length - 1]}[${index}]`];
}

export default function FieldRenderer({
  node, value, onChange, readOnly = false, depth = 0, maxItems = null, path = [], split = false,
}) {
  switch (node.kind) {
    case 'enum':
      return <EnumField node={node} value={value} onChange={onChange} readOnly={readOnly} path={path} />;
    case 'struct':
      return <StructField node={node} value={value} onChange={onChange} readOnly={readOnly} depth={depth} path={path} split={split} />;
    case 'bitfield':
      return <BitFieldGroup node={node} value={value} onChange={onChange} readOnly={readOnly} depth={depth} path={path} />;
    case 'array':
      return (
        <ArrayField
          node={node} value={value} onChange={onChange} readOnly={readOnly}
          depth={depth} maxItems={maxItems} path={path}
        />
      );
    case 'scalar':
      return <ScalarField node={node} value={value} onChange={onChange} readOnly={readOnly} path={path} />;
    case 'string':
      return <StringField node={node} value={value} onChange={onChange} readOnly={readOnly} path={path} />;
    case 'bool':
      return <BoolField node={node} value={value} onChange={onChange} readOnly={readOnly} path={path} />;
    default:
      return (
        <Field label={shortName(node.name)} type="unsupported">
          <div className="rounded-md border border-amber-900/60 bg-amber-950/30 px-2.5 py-1.5 text-body text-amber-300">
            No widget for this IRS field type ({node.python_type}).
          </div>
        </Field>
      );
  }
}

/**
 * Wire one leaf to the byte ruler.
 *
 * Hover and focus both light it, because the two ways of reaching a field --
 * pointing at it and tabbing to it -- should read the same. Returns the props a
 * `FieldRow` needs plus whether it is currently the lit one.
 */
function useFieldFocus(path) {
  const { activePath, setActivePath } = React.useContext(FieldFocus);
  const key = path.join('.');
  return {
    active: key !== '' && activePath === key,
    rowProps: {
      onPointerEnter: () => setActivePath(key || null),
      onPointerLeave: () => setActivePath(null),
    },
    focusProps: {
      onFocus: () => setActivePath(key || null),
      onBlur: () => setActivePath(null),
    },
  };
}

/* ------------------------------------------------------------------ */
/* Nesting container                                                   */
/* ------------------------------------------------------------------ */
/**
 * A struct/bitfield/array field renders as ONE of these. At depth 0 (a direct
 * child of the message card) it is a full bordered card, worth marking as its
 * own thing. Any deeper and it renders flat instead -- a header row plus a
 * left indent guide, no border/background/padding of its own -- so it fills
 * the space inside whichever card it already lives in rather than stacking a
 * new box on top of it. Without this, three levels of nesting was three
 * levels of border+padding, and the actual fields drowned in chrome.
 */
function Group({ icon: Icon, name, type, meta, depth, children, actions, badge }) {
  if (depth > 0) {
    return (
      <div className="flex min-w-0 flex-col gap-1">
        <div className="flex items-center gap-2 border-b border-slate-800/70 pb-1">
          {badge}
          {Icon && <Icon size={11} className="shrink-0 text-slate-500" />}
          {name && <span title={type} className="truncate text-body font-semibold text-slate-300">{name}</span>}
          {meta && <span className="truncate text-meta text-slate-500">{meta}</span>}
          <div className="ml-auto flex shrink-0 items-center gap-1">{actions}</div>
        </div>
        <div className="flex flex-col border-l border-slate-800/60 pl-2">
          {children}
        </div>
      </div>
    );
  }

  return (
    <div className="rounded-lg border border-slate-700/70 bg-slate-900/40">
      <div className="flex items-center gap-2 border-b border-slate-800/80 px-2.5 py-1">
        {badge}
        {Icon && <Icon size={12} className="shrink-0 text-slate-500" />}
        {name && <span title={type} className="truncate text-body font-semibold text-slate-200">{name}</span>}
        {meta && <span className="truncate text-meta text-slate-500">{meta}</span>}
        <div className="ml-auto flex shrink-0 items-center gap-1">{actions}</div>
      </div>
      <div className="flex flex-col p-1.5">{children}</div>
    </div>
  );
}

/** Small "#N" chip -- an array item's position, shown in its merged header. */
function IndexBadge({ index }) {
  return (
    <span className="inline-flex shrink-0 items-center gap-0.5 rounded bg-slate-800 px-1 py-px font-mono text-meta text-slate-400">
      <Hash size={9} className="text-slate-600" />
      {index}
    </span>
  );
}

/* ------------------------------------------------------------------ */
/* Scalars                                                             */
/* ------------------------------------------------------------------ */
/** Text size and padding of every control inside a `FieldRow`. */
const ROW_CONTROL = '!px-2 !py-1 @4xl:!py-1.5';

/** A number input that says what is wrong with its value as it is typed. */
function NumberInput({ node, value, onChange, className, ...rest }) {
  const error = scalarError(node, value);
  return (
    <div className="flex min-w-0 flex-col gap-0.5">
      <Input
        type="number"
        value={Number.isNaN(value) ? '' : value ?? ''}
        min={node.min}
        max={node.max}
        step={node.numeric === 'float' ? 'any' : 1}
        placeholder="0"
        aria-invalid={error !== null}
        className={cx(
          className,
          error && '!border-rose-400 focus:!ring-rose-400/40',
        )}
        {...rest}
        // Not onChange: React skips it when blank becomes "-", since both
        // read back as ''.
        onInput={(event) => {
          const { value: raw, validity } = event.target;
          if (validity.badInput) onChange(NaN);
          else onChange(raw === '' ? '' : Number(raw));
        }}
      />
      {/* contain: the message wraps to the box instead of widening it. */}
      {error && <span role="alert" className="text-meta text-rose-400 [contain:inline-size]">{error}</span>}
    </div>
  );
}

function ScalarField({ node, value, onChange, readOnly, hint, path = [] }) {
  const type = node.dtype ?? (node.bits ? `${node.bits} bit` : undefined);
  const { active, rowProps, focusProps } = useFieldFocus(path);
  const id = `f-${path.join('-') || node.name}`;

  return (
    <FieldRow
      label={shortName(node.name)}
      type={type}
      hint={hint}
      htmlFor={readOnly ? undefined : id}
      chars={controlChars(node)}
      active={active}
      {...rowProps}
    >
      {readOnly ? (
        <ValueCell
          text={value === '' || value === null || value === undefined ? '—' : String(value)}
          title={type}
        />
      ) : (
        <NumberInput
          id={id}
          node={node}
          value={value}
          onChange={onChange}
          className={ROW_CONTROL}
          {...focusProps}
        />
      )}
    </FieldRow>
  );
}

/** A DDS string, or `sequence<char>` text. `max_length` is the IDL bound; an
 *  unbounded string has none. */
function StringField({ node, value, onChange, readOnly, path = [] }) {
  const { active, rowProps, focusProps } = useFieldFocus(path);
  const id = `f-${path.join('-') || node.name}`;
  const type = node.max_length ? `string<${node.max_length}>` : 'string';

  return (
    <FieldRow
      label={shortName(node.name)}
      type={type}
      htmlFor={readOnly ? undefined : id}
      chars={16}
      active={active}
      {...rowProps}
    >
      {readOnly ? (
        <ValueCell text={value ? String(value) : '—'} title={type} />
      ) : (
        <Input
          id={id}
          value={value ?? ''}
          maxLength={node.max_length}
          placeholder="—"
          className={cx(ROW_CONTROL, '!font-sans')}
          {...focusProps}
          onChange={(event) => onChange(event.target.value)}
        />
      )}
    </FieldRow>
  );
}

/** A DDS boolean. */
function BoolField({ node, value, onChange, readOnly, path = [] }) {
  const { active, rowProps, focusProps } = useFieldFocus(path);
  const id = `f-${path.join('-') || node.name}`;

  return (
    <FieldRow
      label={shortName(node.name)}
      type="bool"
      htmlFor={readOnly ? undefined : id}
      chars={6}
      active={active}
      {...rowProps}
    >
      {readOnly ? (
        <ValueCell text={value ? 'true' : 'false'} title="bool" />
      ) : (
        <input
          id={id}
          type="checkbox"
          checked={Boolean(value)}
          {...focusProps}
          onChange={(event) => onChange(event.target.checked)}
          className="h-3.5 w-3.5 cursor-pointer accent-sky-500"
        />
      )}
    </FieldRow>
  );
}

/**
 * An enum reaches us as a NUMBER when composing (our own default/edit) but as
 * the member NAME when inspecting a received message -- IRS's
 * `EnumField.to_dict` returns `value.name`, and `BitField.to_dict` does the
 * same for its enum bits. A name string matches none of the numeric <option>
 * values, so the browser would silently fall back to showing the first option
 * (typically the 0/UNKNOWN member) and misreport the message. Normalise both
 * forms to the option's numeric value -- shared by the full `EnumField` and
 * the compact array-item select, which face the same two input shapes.
 */
function resolveEnumValue(value, options) {
  if (value === null || value === undefined || value === '') return '';
  if (typeof value === 'number') return value;
  const byName = options.find((option) => option.name === value);
  if (byName) return byName.value;
  const asNumber = Number(value);
  return Number.isFinite(asNumber) ? asNumber : '';
}

/**
 * Whether "unset" is a real choice for this enum -- true when it declares no 0
 * member. IRS's `EnumField.fill()` leaves such a field `None` rather than
 * nominating a member the specification never did, and writes it to the wire as
 * 0; without an option for it the dropdown could show the state but never
 * return to it.
 */
function hasUnsetOption(options = []) {
  return !options.some((option) => option.value === 0);
}

/** A <select>'s string value back to a payload value; '' is the unset option. */
function enumChoice(raw) {
  return raw === '' ? null : parseInt(raw, 10);
}

/* ------------------------------------------------------------------ */
/* Enums -> styled <select>                                            */
/* ------------------------------------------------------------------ */
function EnumField({ node, value, onChange, readOnly, path = [] }) {
  const resolved = React.useMemo(
    () => resolveEnumValue(value, node.options),
    [value, node.options],
  );
  const { active, rowProps, focusProps } = useFieldFocus(path);
  const id = `f-${path.join('-') || node.name}`;
  const member = node.options.find((option) => option.value === resolved);

  // Emits the numeric value: the canonical wire form, matching the defaults on
  // both sides. (IRS also accepts the member NAME as a string.)
  return (
    <FieldRow
      label={shortName(node.name)}
      type={node.enum}
      htmlFor={readOnly ? undefined : id}
      chars={controlChars(node)}
      active={active}
      {...rowProps}
    >
      {readOnly ? (
        // A disabled <select> keeps a chevron that promises an interaction.
        <ValueCell text={member ? memberName(member.name, node.enum) : String(value ?? '—')} title={node.enum} />
      ) : (
        <Select
          id={id}
          value={resolved}
          className={ROW_CONTROL}
          {...focusProps}
          onChange={(event) => onChange(enumChoice(event.target.value))}
        >
          {hasUnsetOption(node.options) && <option value="">— unset —</option>}
          {node.options.map((option) => (
            <option key={option.value} value={option.value}>
              {memberName(option.name, node.enum)}
            </option>
          ))}
        </Select>
      )}
    </FieldRow>
  );
}

/* ------------------------------------------------------------------ */
/* Nested structs                                                      */
/* ------------------------------------------------------------------ */
function StructField({
  node, value, onChange, readOnly, depth, indexBadge, extraActions, path = [], split = false,
}) {
  return (
    <Group
      icon={Braces}
      name={shortName(node.name)}
      type={node.struct}
      depth={depth}
      badge={indexBadge}
      actions={extraActions}
    >
      <FieldList
        fields={node.fields}
        value={value ?? {}}
        onChange={onChange}
        readOnly={readOnly}
        depth={depth + 1}
        path={path}
        split={split}
      />
    </Group>
  );
}

/**
 * A list of sibling fields -- shared by the struct renderer and the form root.
 *
 * This is the level that knows about counted arrays, because an array's length
 * field is its SIBLING, not its child.
 *
 * `split` lays the fields out in two halves side by side when there is room,
 * and stacks them in the same order when there is not. A struct that dominates
 * the form keeps the full width and is split inside instead.
 */
/** A field that renders as one label-and-control row, rather than as a section
 *  with a header and children of its own. Only these pair up two-across. */
const isLeaf = (field) => ['scalar', 'enum', 'string', 'bool'].includes(field.kind);

export function FieldList({ fields, value, onChange, readOnly, depth = 0, path = [], split = false }) {
  const counters = derivedCounters(fields);
  const dominant = split ? dominantStruct(fields) : undefined;

  const renderOne = (field) => {
    const setField = (next) => onChange({ ...value, [field.name]: next });
    const childPath = [...path, field.name];

    if (counters.has(field.name) && field.kind === 'scalar') {
      // Derived: show the live list length, read-only. The server recomputes
      // it on send regardless, so a typed value would only silently lose.
      const source = counterSource(fields, field.name);
      return (
        <ScalarField
          key={field.name}
          node={field}
          value={(value[source.name] ?? []).length}
          onChange={() => {}}
          readOnly
          hint={`auto — counts ${source.name}`}
          path={childPath}
        />
      );
    }

    return (
      <FieldRenderer
        key={field.name}
        node={field}
        value={value[field.name]}
        onChange={setField}
        readOnly={readOnly}
        depth={depth}
        path={childPath}
        // Derived HERE because a counted array's limit lives in a sibling
        // field -- the array node alone cannot see it.
        maxItems={maxArrayItems(field, fields)}
        split={field === dominant}
      />
    );
  };

  /* Consecutive single-row fields pair up two-across; anything that renders as
     a section of its own (struct, array, bitfield) breaks the run and spans the
     full width.

     `@container` rather than a viewport breakpoint because the workspace is
     resizable: what matters is how wide THIS card is, not the window.

     Runs are grouped rather than every field being a grid cell, because a
     struct dropped into a two-column grid would either be squeezed into half
     the width or need a span rule -- and the run boundary is exactly where the
     visual break belongs anyway. */
  const renderColumn = (columnFields) => {
    const runs = [];
    for (const field of columnFields) {
      const leaf = isLeaf(field);
      const last = runs[runs.length - 1];
      if (leaf && last?.leaf) last.fields.push(field);
      else runs.push({ leaf, fields: [field] });
    }

    return (
      <div className="@container flex min-w-0 flex-col">
        {runs.map((run, index) =>
          run.leaf ? (
            <div key={index} className={LEAF_GRID}>
              {run.fields.map(renderOne)}
            </div>
          ) : (
            <div key={index} className="flex flex-col py-1">
              {run.fields.map(renderOne)}
            </div>
          ),
        )}
      </div>
    );
  };

  const renderHalves = (halvesFields) => {
    const cut = splitIndex(halvesFields);
    if (cut === halvesFields.length) return renderColumn(halvesFields);
    return (
      <div className="@container">
        <div className="grid items-start gap-x-3 @4xl:grid-cols-2">
          {renderColumn(halvesFields.slice(0, cut))}
          {renderColumn(halvesFields.slice(cut))}
        </div>
      </div>
    );
  };

  if (!split) return renderColumn(fields);
  if (!dominant) return renderHalves(fields);

  const at = fields.indexOf(dominant);
  return (
    <div className="flex flex-col">
      {renderHalves(fields.slice(0, at))}
      {renderColumn([dominant])}
      {renderHalves(fields.slice(at + 1))}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Bitfields                                                           */
/* ------------------------------------------------------------------ */
function BitFieldGroup({ node, value, onChange, readOnly, depth, indexBadge, extraActions, path = [] }) {
  const current = value ?? {};

  return (
    <Group
      icon={ToggleLeft}
      name={shortName(node.name)}
      type={node.struct}
      meta={node.byte_size ? `${node.byte_size} B packed` : undefined}
      depth={depth}
      badge={indexBadge}
      actions={extraActions}
    >
      <div className="@container">
        <div className={LEAF_GRID}>
          {node.bits.map((bit) => (
            <FieldRenderer
              key={bit.name}
              node={bit}
              value={current[bit.name]}
              onChange={(next) => onChange({ ...current, [bit.name]: next })}
              readOnly={readOnly}
              depth={depth + 1}
              // Every bit reports the BITFIELD's path, not its own: the bits
              // share one packed integer on the wire, so lighting any of them
              // should light that whole value. There are no separate bytes to
              // point at.
              path={path}
            />
          ))}
        </div>
      </div>
    </Group>
  );
}

/* ------------------------------------------------------------------ */
/* Arrays -- the "+ Add <Struct>" case                                 */
/* ------------------------------------------------------------------ */
function ArrayField({ node, value, onChange, readOnly, depth, maxItems = null, path = [] }) {
  const items = value ?? [];
  const growable = node.length !== 'fixed' && !readOnly;
  // At the ceiling the array cannot take another item -- for a counted array
  // that is its counter's width (a UInt8 count stops at 255), and going past it
  // does not raise, it silently truncates on the receiving side. Blocking the
  // button is the only place that failure is visible.
  const full = maxItems !== null && items.length >= maxItems;

  // "Increments the internal array size variable by 1 and dynamically adds a
  // new set of fields": appending a fully-defaulted item does both -- the
  // rendered fields follow from the item's presence, and a counted array's
  // sibling counter is derived from this length.
  const addItem = () => {
    if (full) return;
    onChange([...items, defaultFor(node.item)]);
  };
  const removeItem = (index) => onChange(items.filter((_, i) => i !== index));
  const setItem = (index, next) => onChange(items.map((item, i) => (i === index ? next : item)));

  return (
    <Group
      icon={List}
      name={shortName(node.name)}
      type={`${node.item.enum ?? node.item_label}[${items.length}]`}
      depth={depth}
      actions={
        growable && (
          <button
            type="button"
            onClick={addItem}
            disabled={full}
            title={
              full
                ? node.length === 'counted'
                  ? `Limit reached — ${node.count_field} can only count ${maxItems} items`
                  : node.sequence
                    ? `Limit reached — the sequence is bounded at ${maxItems}`
                    : `Limit reached — ${maxItems} items fill the maximum frame`
                : undefined
            }
            className={cx(
              'inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-meta font-medium transition-colors',
              'focus:outline-none focus-visible:ring-1 focus-visible:ring-sky-500',
              full
                ? 'cursor-not-allowed border-slate-700 bg-slate-800/60 text-slate-500'
                : 'border-sky-800/70 bg-sky-950/50 text-sky-300 hover:border-sky-600 hover:bg-sky-900/60 hover:text-sky-200',
            )}
          >
            <Plus size={11} />
            {full ? `Max ${maxItems}` : `Add ${node.item_label}`}
          </button>
        )
      }
    >
      {items.length === 0 ? (
        <p className="px-1 py-1.5 text-center text-body text-slate-500">
          {growable ? `Empty — use “Add ${node.item_label}”.` : 'Empty.'}
        </p>
      ) : node.item.kind === 'struct' || node.item.kind === 'bitfield' ? (
        // A struct/bitfield item already renders its own header+indent (see
        // `Group`) -- wrapping it in a second bordered box would just stack a
        // duplicate header on top of it. Instead its index and remove button
        // are handed to that same header via `indexBadge`/`extraActions`, so
        // one item is one section, not two.
        <div className="flex flex-col gap-2">
          {items.map((item, index) => {
            const ItemComponent = node.item.kind === 'struct' ? StructField : BitFieldGroup;
            return (
              <ItemComponent
                key={index}
                node={{ ...node.item, name: null }}
                value={item}
                onChange={(next) => setItem(index, next)}
                readOnly={readOnly}
                depth={depth + 1}
                path={itemPath(path, index)}
                indexBadge={<IndexBadge index={index} />}
                extraActions={
                  growable && (
                    <IconButton
                      icon={Trash2}
                      title={`Remove ${node.item_label} ${index}`}
                      variant="danger"
                      onClick={() => removeItem(index)}
                      className="!h-5 !w-5"
                    />
                  )
                }
              />
            );
          })}
        </div>
      ) : node.item.kind === 'scalar' || node.item.kind === 'enum' ? (
        // A plain number/enum needs no box of its own -- a whole bordered
        // card per byte was most of what made a 9-item array feel heavy. A
        // wrapped row of small chips shows the same values in a fraction of
        // the height.
        <div className="flex flex-wrap gap-x-3 gap-y-1.5 py-0.5">
          {items.map((item, index) => (
            <CompactArrayItem
              key={index}
              node={node.item}
              value={item}
              onChange={(next) => setItem(index, next)}
              onRemove={growable ? () => removeItem(index) : null}
              readOnly={readOnly}
              index={index}
              path={itemPath(path, index)}
            />
          ))}
        </div>
      ) : (
        // The item's own label already carries its index (`name[0]`), so no
        // header of its own -- just the field and its remove button.
        items.map((item, index) => (
          <div key={index} className="animate-row-in flex items-start gap-1">
            <div className={isLeaf(node.item) ? LEAF_GRID : 'flex min-w-0 flex-1 flex-col'}>
              <FieldRenderer
                node={{ ...node.item, name: `${node.name}[${index}]` }}
                value={item}
                onChange={(next) => setItem(index, next)}
                readOnly={readOnly}
                depth={depth + 1}
                path={itemPath(path, index)}
              />
            </div>
            {growable && (
              <IconButton
                icon={Trash2}
                title={`Remove ${node.item_label} ${index}`}
                variant="danger"
                onClick={() => removeItem(index)}
                className="mt-1 !h-5 !w-5 shrink-0"
              />
            )}
          </div>
        ))
      )}
    </Group>
  );
}

/**
 * One item of an array of plain scalars/enums -- a small chip instead of a
 * full field card, so an N-byte array reads as one dense row instead of N
 * stacked boxes. Mirrors `ScalarField`/`EnumField`'s value handling, just
 * without the label/hint chrome those carry (the array's own header already
 * says what these are; only the index is per-item information).
 */
// One fixed box for every item, so a row of values stays a grid instead of
// each box resizing with what it shows.
const ITEM_BOX = 'w-36 h-10 shrink-0';

function CompactArrayItem({ node, value, onChange, onRemove, readOnly, index, path = [] }) {
  const isEnum = node.kind === 'enum';
  const resolved = React.useMemo(
    () => (isEnum ? resolveEnumValue(value, node.options) : value),
    [isEnum, value, node.options],
  );
  const { active, rowProps, focusProps } = useFieldFocus(path);
  const member = isEnum ? node.options.find((option) => option.value === resolved) : null;
  const text = isEnum ? (member ? memberName(member.name, node.enum) : String(value ?? '—')) : String(value ?? '—');

  return (
    // The index sits outside the value box so it never reads as part of the value.
    <div {...rowProps} className="flex items-center gap-1">
      <span className={cx('font-mono text-meta', active ? 'text-sky-400' : 'text-slate-500')}>{index}</span>
      {readOnly ? (
        <span
          title={text}
          className={cx(
            ITEM_BOX, 'tnum truncate rounded border px-1.5 py-1 text-center font-mono text-body text-slate-100 transition-colors',
            active ? 'border-sky-600/70 bg-sky-500/10' : 'border-slate-700 bg-slate-950/60',
          )}
        >
          {text}
        </span>
      ) : isEnum ? (
        <select
          value={resolved}
          title={node.enum}
          {...focusProps}
          onChange={(event) => onChange(enumChoice(event.target.value))}
          className={cx(
            ITEM_BOX, 'truncate rounded border border-slate-700 bg-slate-950/60 py-1 pl-1.5 pr-5 text-body text-slate-100',
            'cursor-pointer appearance-none transition-colors hover:border-slate-600',
            'focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500/40',
          )}
        >
          {hasUnsetOption(node.options) && <option value="">—</option>}
          {node.options.map((option) => (
            <option key={option.value} value={option.value}>
              {memberName(option.name, node.enum)}
            </option>
          ))}
        </select>
      ) : (
        <NumberInput
          node={node}
          value={value}
          onChange={onChange}
          title={node.dtype}
          className={cx(ITEM_BOX, 'tnum !px-1 !py-1 text-center text-body')}
          {...focusProps}
        />
      )}
      {onRemove && (
        <button
          type="button"
          onClick={onRemove}
          title={`Remove item ${index}`}
          aria-label={`Remove item ${index}`}
          className="grid h-4 w-4 shrink-0 place-items-center rounded text-slate-500 transition-colors hover:bg-rose-950/60 hover:text-rose-300 focus:outline-none focus-visible:ring-1 focus-visible:ring-sky-500"
        >
          <Trash2 size={9} />
        </button>
      )}
    </div>
  );
}
