/**
 * The declarative plugin UI as `GET /api/plugin-ui/{plugin}` serves it, after
 * `scripts/plugins/ui.py` validated it. The renderer re-checks the shape
 * (`schema.ts`) and renders every string as text: a plugin never ships markup.
 */
import type { Envelope } from "@/api/types";

export type Scalar = string | number | boolean | null;
export type Row = Record<string, Scalar>;

export type Tone = "default" | "info" | "success" | "warning" | "error";
export type FieldType = "text" | "textarea" | "number" | "checkbox" | "select" | "date" | "email";
export type Role = "source" | "values" | "submit" | "row" | "click";

interface BlockBase {
  id: string | null;
  title: string;
  /** False when an action the block needs is not registered (or the plugin is not loaded). */
  available?: boolean;
  unavailable?: string;
}

export interface ActionRef {
  action: string;
  label: string;
  confirm: string;
}

export interface TextBlock extends BlockBase {
  type: "text";
  text: string;
  variant: "body" | "heading" | "caption" | "code";
  tone: Tone;
  source: string | null;
}

export interface Field {
  name: string;
  label: string;
  type: FieldType;
  required: boolean;
  placeholder: string;
  help: string;
  max_length: number;
  min: number | null;
  max: number | null;
  options: { value: string; label: string }[];
  default: Scalar;
}

export interface FormBlock extends BlockBase {
  type: "form";
  fields: Field[];
  submit: ActionRef;
  values: string | null;
}

export interface TableBlock extends BlockBase {
  type: "table";
  columns: { key: string; label: string }[];
  rows: Row[];
  source: string | null;
  row_action: ActionRef | null;
  empty: string;
}

export interface ListItem {
  text: string;
  secondary: string;
}

export interface ListBlock extends BlockBase {
  type: "list";
  items: ListItem[];
  source: string | null;
  empty: string;
}

export interface ButtonBlock extends BlockBase {
  type: "button";
  label: string;
  action: string;
  confirm: string;
  variant: "contained" | "outlined" | "text";
  tone: "default" | "danger";
}

export type Block = TextBlock | FormBlock | TableBlock | ListBlock | ButtonBlock;

export interface Page {
  id: string;
  title: string;
  description: string;
  blocks: Block[];
}

export interface PluginUIPayload extends Envelope {
  plugin: { id: string; name: string; version: string; status: string; loaded: boolean };
  pages: Page[];
  errors: string[];
}

export interface PluginUISummary {
  id: string;
  name: string;
  status: string;
  pages: { id: string; title: string }[];
  errors: number;
}

export interface RunRequest {
  page: string;
  block: string;
  role: Role;
  values?: Record<string, Scalar>;
  row?: Row;
}

/** What an action answers (`ui.normalize_result`). */
export interface RunResult extends Envelope {
  message?: string;
  rows?: Row[];
  items?: ListItem[];
  text?: string;
  values?: Row;
  refresh?: boolean;
  blocked?: { perm: string; scope: string | null };
}
