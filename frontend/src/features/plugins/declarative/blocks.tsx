/**
 * One MUI component per block type. Every plugin string is a React text child
 * or a plain prop (label, placeholder): React escapes it, and nothing here
 * takes markup, a URL or a handler from the plugin.
 */
import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import Alert from "@mui/material/Alert";
import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Checkbox from "@mui/material/Checkbox";
import Dialog from "@mui/material/Dialog";
import DialogActions from "@mui/material/DialogActions";
import DialogContent from "@mui/material/DialogContent";
import DialogContentText from "@mui/material/DialogContentText";
import FormControlLabel from "@mui/material/FormControlLabel";
import List from "@mui/material/List";
import ListItem from "@mui/material/ListItem";
import ListItemText from "@mui/material/ListItemText";
import MenuItem from "@mui/material/MenuItem";
import Paper from "@mui/material/Paper";
import Stack from "@mui/material/Stack";
import Table from "@mui/material/Table";
import TableBody from "@mui/material/TableBody";
import TableCell from "@mui/material/TableCell";
import TableContainer from "@mui/material/TableContainer";
import TableHead from "@mui/material/TableHead";
import TableRow from "@mui/material/TableRow";
import TextField from "@mui/material/TextField";
import Typography from "@mui/material/Typography";
import type {
  ButtonBlock,
  Field,
  FormBlock,
  ListBlock,
  ListItem as Item,
  Row,
  Scalar,
  TableBlock,
  TextBlock,
} from "./types";
import { initialValues, str } from "./schema";

/** Asks before an action whose block declared `confirm`. */
export function ConfirmButton({
  label,
  confirm,
  disabled,
  onConfirm,
  variant = "contained",
  color = "primary",
  size,
  type = "button",
}: {
  label: string;
  confirm: string;
  disabled?: boolean;
  onConfirm: () => void;
  variant?: "contained" | "outlined" | "text";
  color?: "primary" | "error";
  size?: "small" | "medium";
  type?: "button" | "submit";
}) {
  const [open, setOpen] = useState(false);
  const go = () => (confirm ? setOpen(true) : onConfirm());
  return (
    <>
      <Button
        type={type === "submit" && !confirm ? "submit" : "button"}
        variant={variant}
        color={color}
        size={size}
        disabled={disabled}
        onClick={type === "submit" && !confirm ? undefined : go}
      >
        {label}
      </Button>
      <Dialog open={open} onClose={() => setOpen(false)} fullWidth maxWidth="xs">
        <DialogContent>
          <DialogContentText>{confirm}</DialogContentText>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setOpen(false)}>Cancel</Button>
          <Button
            variant="contained"
            color={color}
            onClick={() => {
              setOpen(false);
              onConfirm();
            }}
          >
            {label}
          </Button>
        </DialogActions>
      </Dialog>
    </>
  );
}

const TEXT_VARIANT = { body: "body1", heading: "h6", caption: "caption" } as const;

export function TextView({ block, text }: { block: TextBlock; text: string }) {
  if (block.tone !== "default") {
    return <Alert severity={block.tone}>{text}</Alert>;
  }
  if (block.variant === "code") {
    return (
      <Box
        component="pre"
        sx={{ m: 0, p: 1.5, bgcolor: "action.hover", borderRadius: 1, overflowX: "auto", fontFamily: "monospace", whiteSpace: "pre-wrap", wordBreak: "break-word" }}
      >
        {text}
      </Box>
    );
  }
  return (
    <Typography variant={TEXT_VARIANT[block.variant]} sx={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
      {text}
    </Typography>
  );
}

function FieldInput({
  field,
  value,
  onChange,
  disabled,
}: {
  field: Field;
  value: Scalar;
  onChange: (v: Scalar) => void;
  disabled: boolean;
}) {
  if (field.type === "checkbox") {
    return (
      <FormControlLabel
        control={<Checkbox checked={value === true} onChange={(e) => onChange(e.target.checked)} disabled={disabled} />}
        label={field.label}
      />
    );
  }
  const common = {
    label: field.label,
    required: field.required,
    placeholder: field.placeholder || undefined,
    helperText: field.help || undefined,
    disabled,
    value: str(value),
    onChange: (e: { target: { value: string } }) => onChange(e.target.value),
    inputProps: { maxLength: field.max_length } as Record<string, unknown>,
  };
  if (field.type === "select") {
    return (
      <TextField {...common} select>
        {!field.required && <MenuItem value="">—</MenuItem>}
        {field.options.map((o) => (
          <MenuItem key={o.value} value={o.value}>
            {o.label}
          </MenuItem>
        ))}
      </TextField>
    );
  }
  if (field.type === "number") {
    common.inputProps = { min: field.min ?? undefined, max: field.max ?? undefined, inputMode: "decimal" };
  }
  return (
    <TextField
      {...common}
      type={field.type === "textarea" ? "text" : field.type}
      multiline={field.type === "textarea"}
      minRows={field.type === "textarea" ? 3 : undefined}
      InputLabelProps={field.type === "date" ? { shrink: true } : undefined}
    />
  );
}

export function FormView({
  block,
  given,
  disabled,
  onSubmit,
}: {
  block: FormBlock;
  given?: Row;
  disabled: boolean;
  onSubmit: (values: Record<string, Scalar>) => void;
}) {
  const [values, setValues] = useState(() => initialValues(block.fields, given));
  useEffect(() => {
    if (given) setValues(initialValues(block.fields, given));
  }, [given, block.fields]);
  const submit = (e?: FormEvent) => {
    e?.preventDefault();
    onSubmit(values);
  };
  return (
    <Box component="form" noValidate onSubmit={submit}>
      <Stack spacing={2}>
        {block.fields.map((f) => (
          <FieldInput
            key={f.name}
            field={f}
            value={values[f.name]}
            disabled={disabled}
            onChange={(v) => setValues((cur) => ({ ...cur, [f.name]: v }))}
          />
        ))}
        <Box>
          <ConfirmButton
            type="submit"
            label={block.submit.label}
            confirm={block.submit.confirm}
            disabled={disabled}
            onConfirm={() => submit()}
          />
        </Box>
      </Stack>
    </Box>
  );
}

export function TableView({
  block,
  rows,
  disabled,
  onRow,
}: {
  block: TableBlock;
  rows: Row[];
  disabled: boolean;
  onRow: (row: Row) => void;
}) {
  if (!rows.length) {
    return (
      <Typography variant="body2" color="text.secondary">
        {block.empty}
      </Typography>
    );
  }
  const ra = block.row_action;
  return (
    <TableContainer component={Paper} variant="outlined" sx={{ overflowX: "auto" }}>
      <Table size="small">
        <TableHead>
          <TableRow>
            {block.columns.map((c) => (
              <TableCell key={c.key}>{c.label}</TableCell>
            ))}
            {ra && <TableCell aria-label="actions" />}
          </TableRow>
        </TableHead>
        <TableBody>
          {rows.map((row, i) => (
            <TableRow key={i}>
              {block.columns.map((c) => (
                <TableCell key={c.key} sx={{ overflowWrap: "anywhere" }}>
                  {str(row[c.key])}
                </TableCell>
              ))}
              {ra && (
                <TableCell align="right">
                  <ConfirmButton
                    size="small"
                    variant="outlined"
                    label={ra.label}
                    confirm={ra.confirm}
                    disabled={disabled}
                    onConfirm={() => onRow(row)}
                  />
                </TableCell>
              )}
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </TableContainer>
  );
}

export function ListView({ block, items }: { block: ListBlock; items: Item[] }) {
  if (!items.length) {
    return (
      <Typography variant="body2" color="text.secondary">
        {block.empty}
      </Typography>
    );
  }
  return (
    <List dense disablePadding>
      {items.map((it, i) => (
        <ListItem key={i} divider={i < items.length - 1}>
          <ListItemText primary={it.text} secondary={it.secondary || undefined} sx={{ overflowWrap: "anywhere" }} />
        </ListItem>
      ))}
    </List>
  );
}

export function ButtonView({
  block,
  disabled,
  onClick,
}: {
  block: ButtonBlock;
  disabled: boolean;
  onClick: () => void;
}) {
  return (
    <Box sx={{ "& > button": { width: { xs: "100%", sm: "auto" } } }}>
      <ConfirmButton
        label={block.label}
        confirm={block.confirm}
        variant={block.variant}
        color={block.tone === "danger" ? "error" : "primary"}
        disabled={disabled}
        onConfirm={onClick}
      />
    </Box>
  );
}
