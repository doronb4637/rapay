/**
 * Client-side mirror of IRS's own `fill()` (core/IRS: `Field.fill`,
 * `EnumField.fill`, `ArrayField.fill`, `Structure.fill`), which is what the
 * server defaults a payload with -- see gsim/core_gateway/payloads.py.
 *
 * The server re-normalises every payload before encoding, so this is not a
 * trust boundary -- it exists so the form starts out fully populated (every
 * input controlled from first render) and so the user can see exactly what
 * will be sent. The two must agree on defaults; if they ever drift, `fill()`
 * is the authority.
 */

/** The zero value for one schema node. */
export function defaultFor(node) {
  switch (node.kind) {
    case 'scalar':
      return node.numeric === 'float' ? 0.0 : 0;
    case 'enum': {
      const options = node.options ?? [];
      // The member whose value is 0 (the conventional UNKNOWN/unset member), or
      // null when the enum declares none -- matching `EnumField.fill()`, which
      // leaves it explicitly UNSET rather than guessing at a member the spec
      // never nominated. It reaches the wire as 0 either way.
      const zero = options.find((option) => option.value === 0);
      return zero ? zero.value : null;
    }
    case 'struct':
      return Object.fromEntries(node.fields.map((f) => [f.name, defaultFor(f)]));
    case 'bitfield':
      return Object.fromEntries(node.bits.map((b) => [b.name, defaultFor(b)]));
    case 'array':
      return node.length === 'fixed'
        ? Array.from({ length: node.size ?? 0 }, () => defaultFor(node.item))
        : [];
    // DDS only: IRS has no string or bool field.
    case 'string':
      return '';
    case 'bool':
      return false;
    default:
      return 0;
  }
}

/** Initial form state for a whole message schema. */
export function defaultPayload(schema) {
  return Object.fromEntries(schema.fields.map((f) => [f.name, defaultFor(f)]));
}

/**
 * Names of scalar fields that are really an array's length counter.
 *
 * IRS does NOT write these itself -- `ArrayField.to_bytes` just iterates the
 * list, while `from_bytes` reads exactly `getattr(instance, count_field)`
 * items. So the count is derived from the list, and the UI renders it
 * read-only rather than letting the user desync the wire format by hand.
 */
export function derivedCounters(fields) {
  return new Set(
    fields
      .filter((f) => f.kind === 'array' && f.length === 'counted' && f.count_field)
      .map((f) => f.count_field),
  );
}

/** The array a given counter field belongs to, for the read-only display. */
export function counterSource(fields, counterName) {
  return fields.find(
    (f) => f.kind === 'array' && f.length === 'counted' && f.count_field === counterName,
  );
}

//: The framing header's DataLength is uint16 (`struct.Struct("<BHH")` in
//: core/connections/framing.py), so no payload can exceed this many bytes --
//: the ceiling on a dynamic array that has no counter to bound it.
const MAX_PAYLOAD_BYTES = 0xffff;

/**
 * How many items a growable array may hold, or `null` when nothing bounds it.
 *
 * Two different ceilings, because the two array kinds are limited by different
 * things:
 *
 *   counted  its length travels in a SIBLING scalar, so the array can never be
 *            longer than that field can count -- a UInt8 counter caps it at
 *            255 no matter how much frame is left. Going past that does not
 *            error, it silently truncates on the receiving side, which is the
 *            worst possible failure mode.
 *   dynamic  no counter exists (it fills the rest of the frame), so the only
 *            real bound is what the uint16 DataLength can describe.
 *
 * `fields` is the array's SIBLING list -- the counter is a sibling, not a
 * child, so this cannot be derived from the array node alone.
 */
export function maxArrayItems(node, fields) {
  if (node.kind !== 'array' || node.length === 'fixed') return null;
  // A DDS sequence is bounded by its IDL bound (or nothing), never by a frame.
  if (node.sequence) return node.max_items ?? null;

  if (node.length === 'counted') {
    const counter = (fields ?? []).find((f) => f.name === node.count_field);
    if (typeof counter?.max === 'number') return counter.max;
  }

  const itemBytes = sizeOf(node.item, defaultFor(node.item));
  if (itemBytes > 0) return Math.floor(MAX_PAYLOAD_BYTES / itemBytes);
  return null;
}

/**
 * Wire size in bytes of one field given its current value.
 *
 * Computed from the payload rather than the schema alone because a message's
 * length is not fixed: dynamic and counted arrays contribute
 * `items x item size`, so the total only exists once you know how many items
 * there are. Scalars/enums carry `byte_size` from the struct format char, and
 * a bitfield carries the width of its packed integer (its @baseType), which is
 * not the sum of its bit widths.
 */
function sizeOf(node, value) {
  switch (node.kind) {
    case 'scalar':
    case 'enum':
      return node.byte_size ?? 0;
    case 'bitfield':
      return node.byte_size ?? 0;
    case 'struct':
      return node.fields.reduce((sum, f) => sum + sizeOf(f, value?.[f.name]), 0);
    case 'array': {
      const items = Array.isArray(value) ? value : [];
      return items.reduce((sum, item) => sum + sizeOf(node.item, item), 0);
    }
    default:
      return 0;
  }
}

/** Total payload size for a message, excluding the framing header. */
export function payloadSize(fields, payload) {
  return fields.reduce((sum, field) => sum + sizeOf(field, payload?.[field.name]), 0);
}

/**
 * The narrowest a field's input may get, in `ch`, from the digits its range
 * needs. Inputs stretch past this when there is room.
 */
export function controlChars(node) {
  if (node.kind === 'enum') return 16;
  if (node.numeric === 'float') return 16;
  if (typeof node.max === 'number') {
    const digits = String(node.max).length;
    const sign = typeof node.min === 'number' && node.min < 0 ? 1 : 0;
    return Math.min(16, Math.max(6, digits + sign + 2));
  }
  if (typeof node.bits === 'number') return Math.max(6, String((1 << node.bits) - 1).length + 2);
  return 10;
}

/** Roughly how many lines a field takes on screen, headers included. */
function lineCount(node) {
  switch (node.kind) {
    case 'struct': return 1 + sumLines(node.fields);
    case 'bitfield': return 1 + node.bits.length;
    case 'array': return 1 + (node.length === 'fixed' ? node.size : 1) * lineCount(node.item);
    default: return 1;
  }
}

const sumLines = (fields) => fields.reduce((sum, field) => sum + lineCount(field), 0);

/** The struct holding over two thirds of the form, which would leave one half nearly empty. */
export function dominantStruct(fields) {
  const total = sumLines(fields);
  return fields.find((field) => field.kind === 'struct' && lineCount(field) * 3 > total * 2);
}

/**
 * Where to cut `fields` so the two halves are about equally tall, in order.
 * Reads the schema and never the value, so no field changes side while editing.
 */
export function splitIndex(fields) {
  const total = sumLines(fields);
  let left = 0;
  let best = { index: fields.length, height: total };
  fields.forEach((field, index) => {
    left += lineCount(field);
    const height = Math.max(left, total - left);
    if (height < best.height) best = { index: index + 1, height };
  });
  return best.index;
}

/**
 * Why a scalar's value cannot be sent, or `null` when it can. Blank is valid:
 * the server sends it as 0. `NaN` is what the form stores for unparseable text.
 */
export function scalarError(node, value) {
  if (value === '' || value === null || value === undefined) return null;
  if (Number.isNaN(value)) return 'Not a number';
  if (node.numeric === 'float') {
    return node.byte_size === 4 && !Number.isFinite(Math.fround(value))
      ? `Too large for ${node.dtype}`
      : null;
  }
  if (!Number.isInteger(value)) return 'Whole numbers only';

  // JS rounds a 64-bit max up by one, so the value equal to it is already over.
  const exactMax = Number.isSafeInteger(node.max);
  if (!exactMax && value === node.max) return `Too close to the ${node.dtype} limit to send exactly`;
  if (value < node.min || value > node.max) {
    return `Must be ${BigInt(node.min)} to ${exactMax ? node.max : BigInt(node.max) - 1n}`;
  }
  return null;
}

/** How many scalars anywhere in this node's value cannot be sent. */
export function countInvalid(node, value) {
  switch (node.kind) {
    case 'scalar':
      return scalarError(node, value) ? 1 : 0;
    case 'struct':
      return node.fields.reduce((sum, f) => sum + countInvalid(f, value?.[f.name]), 0);
    case 'bitfield':
      return node.bits.reduce((sum, b) => sum + countInvalid(b, value?.[b.name]), 0);
    case 'array':
      return (value ?? []).reduce((sum, item) => sum + countInvalid(node.item, item), 0);
    default:
      return 0;
  }
}

/**
 * Byte offsets for every leaf in a message, flattened in wire order.
 *
 * The byte ruler needs to map a field to a byte range and back, and that map is
 * pure arithmetic over the schema plus the current payload -- `sizeOf` above
 * already computes each node's width, so walking the tree in `_fields_` order
 * and accumulating gives the offset of every leaf. It depends on the payload
 * because a message's length is not fixed: a counted or dynamic array
 * contributes `items x item size`, so nothing after one has a knowable offset
 * until you know how many items there are.
 *
 * `path` is the dotted name shown to the user (`Position.Latitude`,
 * `Emitters[0].PowerDbm`); `key` is the same path as an array, which is what
 * the renderer compares against to know whether a given field is the one lit.
 */
export function leafOffsets(fields, payload) {
  const out = [];
  let offset = 0;

  const walk = (node, value, path) => {
    switch (node.kind) {
      case 'struct':
        for (const child of node.fields) {
          walk(child, value?.[child.name], [...path, child.name]);
        }
        return;
      case 'array': {
        const items = Array.isArray(value) ? value : [];
        items.forEach((item, index) => {
          // The index belongs to the LAST segment, not a segment of its own --
          // `Emitters[0]`, so the label reads the way the field is written.
          const head = path.slice(0, -1);
          const tail = `${path[path.length - 1]}[${index}]`;
          walk(node.item, item, [...head, tail]);
        });
        return;
      }
      case 'bitfield':
      case 'scalar':
      case 'enum': {
        const size = sizeOf(node, value);
        out.push({
          path: path.join('.'),
          key: path.join('.'),
          kind: node.kind,
          node,
          value,
          offset,
          size,
        });
        offset += size;
        return;
      }
      default:
        return;
    }
  };

  for (const field of fields) walk(field, payload?.[field.name], [field.name]);
  return out;
}
