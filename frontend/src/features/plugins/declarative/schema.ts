/**
 * The renderer's own guard over what the server sent.
 *
 * The server already validated the schema (`scripts/plugins/ui.py`). This is
 * belt and braces at the last step before the DOM: an unknown block type is
 * dropped, every value that reaches the page is a primitive coerced to a
 * string, and nothing is ever passed to `dangerouslySetInnerHTML`, `href`,
 * `src` or an event prop. React escapes text, so a `<script>` in a plugin's
 * string shows up as those characters.
 */
import type {
  ActionRef,
  Block,
  Field,
  FieldType,
  ListItem,
  Page,
  Row,
  RunResult,
  Scalar,
  Tone,
} from "./types";

const FIELD_TYPES: FieldType[] = ["text", "textarea", "number", "checkbox", "select", "date", "email"];
const TONES: Tone[] = ["default", "info", "success", "warning", "error"];
const MAX = 8000;

type Obj = Record<string, unknown>;

const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v);

export function str(v: unknown, max = MAX): string {
  if (v === null || v === undefined) return "";
  if (typeof v === "string") return v.slice(0, max);
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  return "";
}

export function scalar(v: unknown): Scalar {
  if (v === null || typeof v === "boolean") return v;
  if (typeof v === "number") return Number.isFinite(v) ? v : null;
  if (typeof v === "string") return v.slice(0, MAX);
  return null;
}

function oneOf<T extends string>(v: unknown, allowed: readonly T[], fallback: T): T {
  return allowed.includes(v as T) ? (v as T) : fallback;
}

function idOrNull(v: unknown): string | null {
  return typeof v === "string" && /^[a-z0-9][a-z0-9_-]{0,63}$/.test(v) ? v : null;
}

export function cleanRow(v: unknown): Row {
  if (!isObj(v)) return {};
  const out: Row = {};
  for (const [k, val] of Object.entries(v)) out[k.slice(0, 64)] = scalar(val);
  return out;
}

export function cleanRows(v: unknown): Row[] {
  return Array.isArray(v) ? v.slice(0, 500).map(cleanRow) : [];
}

export function cleanItems(v: unknown): ListItem[] {
  if (!Array.isArray(v)) return [];
  return v.slice(0, 500).map((it) =>
    isObj(it) ? { text: str(it.text), secondary: str(it.secondary) } : { text: str(it), secondary: "" },
  );
}

function actionRef(v: unknown): ActionRef | null {
  if (!isObj(v) || !idOrNull(v.action)) return null;
  return { action: v.action as string, label: str(v.label, 200) || "Submit", confirm: str(v.confirm, 200) };
}

function field(v: unknown): Field | null {
  if (!isObj(v) || typeof v.name !== "string" || !/^[A-Za-z_][A-Za-z0-9_]{0,63}$/.test(v.name)) return null;
  const num = (x: unknown) => (typeof x === "number" && Number.isFinite(x) ? x : null);
  return {
    name: v.name,
    label: str(v.label, 200) || v.name,
    type: oneOf(v.type, FIELD_TYPES, "text"),
    required: v.required === true,
    placeholder: str(v.placeholder, 200),
    help: str(v.help, 200),
    max_length: num(v.max_length) ?? 4000,
    min: num(v.min),
    max: num(v.max),
    options: Array.isArray(v.options)
      ? v.options.filter(isObj).map((o) => ({ value: str(o.value), label: str(o.label, 200) || str(o.value) }))
      : [],
    default: scalar(v.default),
  };
}

export function cleanBlock(v: unknown): Block | null {
  if (!isObj(v)) return null;
  const base = {
    id: idOrNull(v.id),
    title: str(v.title, 200),
    available: v.available !== false,
    unavailable: str(v.unavailable, 500),
  };
  switch (v.type) {
    case "text":
      return {
        ...base,
        type: "text",
        text: str(v.text),
        variant: oneOf(v.variant, ["body", "heading", "caption", "code"] as const, "body"),
        tone: oneOf(v.tone, TONES, "default"),
        source: idOrNull(v.source),
      };
    case "form": {
      const fields = Array.isArray(v.fields) ? v.fields.map(field).filter((f): f is Field => !!f) : [];
      const submit = actionRef(v.submit);
      if (!fields.length || !submit || !base.id) return null;
      return { ...base, type: "form", fields, submit, values: idOrNull(v.values) };
    }
    case "table": {
      const columns = Array.isArray(v.columns)
        ? v.columns.filter(isObj).map((c) => ({ key: str(c.key, 64), label: str(c.label, 200) || str(c.key, 64) }))
        : [];
      if (!columns.length) return null;
      return {
        ...base,
        type: "table",
        columns,
        rows: cleanRows(v.rows),
        source: idOrNull(v.source),
        row_action: actionRef(v.row_action),
        empty: str(v.empty, 200) || "Nothing here yet.",
      };
    }
    case "list":
      return {
        ...base,
        type: "list",
        items: cleanItems(v.items),
        source: idOrNull(v.source),
        empty: str(v.empty, 200) || "Nothing here yet.",
      };
    case "button": {
      const action = idOrNull(v.action);
      if (!action || !base.id) return null;
      return {
        ...base,
        type: "button",
        label: str(v.label, 200) || action,
        action,
        confirm: str(v.confirm, 200),
        variant: oneOf(v.variant, ["contained", "outlined", "text"] as const, "contained"),
        tone: v.tone === "danger" ? "danger" : "default",
      };
    }
    default:
      return null; // an unknown block never renders
  }
}

export function cleanPage(v: unknown): Page | null {
  if (!isObj(v)) return null;
  const id = idOrNull(v.id);
  if (!id) return null;
  const blocks = Array.isArray(v.blocks) ? v.blocks.map(cleanBlock).filter((b): b is Block => !!b) : [];
  return { id, title: str(v.title, 200) || id, description: str(v.description, 200), blocks };
}

export function cleanPages(v: unknown): Page[] {
  return Array.isArray(v) ? v.map(cleanPage).filter((p): p is Page => !!p) : [];
}

export function cleanResult(v: unknown): RunResult {
  if (!isObj(v)) return { ok: false, error: "the plugin answered nothing readable" };
  const out: RunResult = { ok: v.ok !== false };
  if (v.error !== undefined) out.error = str(v.error);
  if (v.message !== undefined) out.message = str(v.message);
  if (v.text !== undefined) out.text = str(v.text);
  if (v.rows !== undefined) out.rows = cleanRows(v.rows);
  if (v.items !== undefined) out.items = cleanItems(v.items);
  if (v.values !== undefined) out.values = cleanRow(v.values);
  if (v.refresh === true) out.refresh = true;
  return out;
}

/** A form's starting values: each field's default, typed for its input. */
export function initialValues(fields: Field[], given: Row = {}): Record<string, Scalar> {
  const out: Record<string, Scalar> = {};
  for (const f of fields) {
    const v = f.name in given ? given[f.name] : f.default;
    out[f.name] = f.type === "checkbox" ? v === true : v === null || v === undefined ? "" : v;
  }
  return out;
}
