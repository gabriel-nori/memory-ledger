import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { DeclarativeRenderer } from "./DeclarativeRenderer";
import type { RunRequest, RunResult } from "./types";

const PAGES = [
  {
    id: "main",
    title: "Main",
    description: "A demo",
    blocks: [
      { type: "text", id: null, title: "", text: "<script>window.pwned=1</script>", variant: "heading", tone: "default", source: null },
      { type: "text", id: "status", title: "Status", text: "…", variant: "body", tone: "default", source: "status" },
      {
        type: "form",
        id: "add",
        title: "Add",
        fields: [
          { name: "title", label: "Title", type: "text", required: true, placeholder: "", help: "", max_length: 50, min: null, max: null, options: [], default: null },
          { name: "urgent", label: "Urgent", type: "checkbox", required: false, placeholder: "", help: "", max_length: 4000, min: null, max: null, options: [], default: false },
        ],
        submit: { action: "add", label: "Add it", confirm: "" },
        values: null,
      },
      {
        type: "table",
        id: "rows",
        title: "Rows",
        columns: [{ key: "name", label: "Name" }],
        rows: [],
        source: "rows",
        row_action: { action: "done", label: "Done", confirm: "" },
        empty: "No rows.",
      },
      { type: "list", id: "items", title: "Items", items: [{ text: "one", secondary: "first" }], source: null, empty: "" },
      { type: "button", id: "go", title: "", label: "Go", action: "go", confirm: "Really go?", variant: "contained", tone: "danger" },
      { type: "button", id: "ghost", title: "", label: "Ghost", action: "ghost", confirm: "", variant: "outlined", tone: "default", available: false, unavailable: "not registered: ghost" },
    ],
  },
  { id: "second", title: "Second", description: "", blocks: [{ type: "text", text: "on page two" }] },
];

function runner() {
  const calls: RunRequest[] = [];
  const run = vi.fn(async (req: RunRequest): Promise<RunResult> => {
    calls.push(req);
    if (req.role === "source" && req.block === "status") return { ok: true, text: "all good" };
    if (req.role === "source" && req.block === "rows")
      return { ok: true, rows: [{ name: "<img src=x onerror=alert(1)>" }] };
    if (req.role === "submit") return { ok: true, message: "added", refresh: true };
    if (req.role === "row") return { ok: true, message: "row done" };
    if (req.role === "click") return { ok: false, error: "plugin demo: task.write blocked" };
    return { ok: true };
  });
  return { run, calls };
}

describe("DeclarativeRenderer", () => {
  it("renders plugin strings as text, never as markup", async () => {
    const { run } = runner();
    const { container } = render(<DeclarativeRenderer pages={PAGES} run={run} />);
    expect(screen.getByText("<script>window.pwned=1</script>")).toBeInTheDocument();
    expect(await screen.findByText("<img src=x onerror=alert(1)>")).toBeInTheDocument();
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    expect((window as unknown as { pwned?: number }).pwned).toBeUndefined();
  });

  it("loads sources by block and role, never by action name", async () => {
    const { run, calls } = runner();
    render(<DeclarativeRenderer pages={PAGES} run={run} />);
    expect(await screen.findByText("all good")).toBeInTheDocument();
    expect(calls).toEqual(
      expect.arrayContaining([
        { page: "main", block: "status", role: "source" },
        { page: "main", block: "rows", role: "source" },
      ]),
    );
    expect(calls.some((c) => "action" in c)).toBe(false);
  });

  it("submits a form's values and refreshes the sources", async () => {
    const { run, calls } = runner();
    const user = userEvent.setup();
    render(<DeclarativeRenderer pages={PAGES} run={run} />);
    await screen.findByText("all good");
    const before = calls.length;
    await user.type(screen.getByLabelText(/Title/), "buy milk");
    await user.click(screen.getByLabelText("Urgent"));
    await user.click(screen.getByRole("button", { name: "Add it" }));
    expect(await screen.findByText("added")).toBeInTheDocument();
    expect(calls).toContainEqual({ page: "main", block: "add", role: "submit", values: { title: "buy milk", urgent: true } });
    await waitFor(() => expect(calls.slice(before).filter((c) => c.role === "source")).toHaveLength(2));
  });

  it("runs a table row's action with that row", async () => {
    const { run, calls } = runner();
    const user = userEvent.setup();
    render(<DeclarativeRenderer pages={PAGES} run={run} />);
    await screen.findByText("<img src=x onerror=alert(1)>");
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(await screen.findByText("row done")).toBeInTheDocument();
    expect(calls).toContainEqual({ page: "main", block: "rows", role: "row", row: { name: "<img src=x onerror=alert(1)>" } });
  });

  it("asks before a button with confirm and shows a refusal", async () => {
    const { run, calls } = runner();
    const user = userEvent.setup();
    render(<DeclarativeRenderer pages={PAGES} run={run} />);
    await user.click(screen.getByRole("button", { name: "Go" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Really go?")).toBeInTheDocument();
    expect(calls.some((c) => c.role === "click")).toBe(false);
    await user.click(within(dialog).getByRole("button", { name: "Go" }));
    expect(await screen.findByText("plugin demo: task.write blocked")).toBeInTheDocument();
    expect(calls).toContainEqual({ page: "main", block: "go", role: "click" });
  });

  it("disables a block whose action is not available", () => {
    const { run } = runner();
    render(<DeclarativeRenderer pages={PAGES} run={run} />);
    expect(screen.getByRole("button", { name: "Ghost" })).toBeDisabled();
    expect(screen.getByText(/not registered: ghost/)).toBeInTheDocument();
  });

  it("shows pages as tabs", async () => {
    const { run } = runner();
    const user = userEvent.setup();
    render(<DeclarativeRenderer pages={PAGES} run={run} />);
    await user.click(screen.getByRole("tab", { name: "Second" }));
    expect(screen.getByText("on page two")).toBeInTheDocument();
  });
});
