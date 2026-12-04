import { describe, expect, it } from "vitest";
import { cleanBlock, cleanPages, cleanResult, initialValues } from "./schema";
import type { FormBlock } from "./types";

describe("the renderer's schema guard", () => {
  it("drops block types it does not know", () => {
    expect(cleanBlock({ type: "html", html: "<script>x</script>" })).toBeNull();
    expect(cleanBlock({ type: "iframe", src: "https://x" })).toBeNull();
    expect(cleanBlock("text")).toBeNull();
  });

  it("keeps only primitives, as text, and never a handler", () => {
    const b = cleanBlock({
      type: "text",
      text: { __html: "<b>x</b>" },
      onClick: "alert(1)",
      variant: "marquee",
      tone: "pink",
    });
    expect(b).toEqual({
      id: null,
      title: "",
      available: true,
      unavailable: "",
      type: "text",
      text: "",
      variant: "body",
      tone: "default",
      source: null,
    });
  });

  it("refuses an action block without a valid id or action", () => {
    expect(cleanBlock({ type: "button", label: "x", action: "go" })).toBeNull();
    expect(cleanBlock({ type: "button", id: "b", label: "x", action: "javascript:alert(1)" })).toBeNull();
    expect(cleanBlock({ type: "form", id: "f", fields: [], submit: { action: "s" } })).toBeNull();
  });

  it("coerces table cells to primitives", () => {
    const t = cleanBlock({
      type: "table",
      columns: [{ key: "a" }],
      rows: [{ a: { nested: 1 } }, { a: Infinity }, { a: "ok" }],
    });
    expect(t && t.type === "table" && t.rows).toEqual([{ a: null }, { a: null }, { a: "ok" }]);
  });

  it("keeps valid pages and their order", () => {
    const pages = cleanPages([
      { id: "a", blocks: [{ type: "text", text: "1" }, { type: "nope" }] },
      { id: "Bad Id", blocks: [] },
      "junk",
    ]);
    expect(pages.map((p) => p.id)).toEqual(["a"]);
    expect(pages[0].blocks).toHaveLength(1);
  });

  it("shapes an action's result", () => {
    expect(cleanResult(null)).toEqual({ ok: false, error: "the plugin answered nothing readable" });
    expect(cleanResult({ ok: true, message: 3, rows: [{ a: [1] }], refresh: "yes" })).toEqual({
      ok: true,
      message: "3",
      rows: [{ a: null }],
    });
  });

  it("starts a form from defaults, then from given values", () => {
    const form = cleanBlock({
      type: "form",
      id: "f",
      fields: [
        { name: "a", default: "x" },
        { name: "n", type: "number" },
        { name: "c", type: "checkbox", default: true },
      ],
      submit: { action: "s" },
    }) as FormBlock;
    expect(initialValues(form.fields)).toEqual({ a: "x", n: "", c: true });
    expect(initialValues(form.fields, { a: "y", c: false })).toEqual({ a: "y", n: "", c: false });
  });
});
