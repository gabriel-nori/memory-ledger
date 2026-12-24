import { beforeEach, describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { Route, Routes } from "react-router-dom";
import { renderApp } from "@/test/utils";
import { resetWrites, server, writes } from "@/test/server";
import { PermissionPromptHost } from "./PermissionPromptHost";
import { PluginsSection } from "./PluginsSection";
import { PluginPage } from "./PluginPage";
import { describePermission, secondsLeft } from "./describe";
import type { PendingRequest, PluginDetail, PluginList } from "./types";

beforeEach(resetWrites);

const inAMinute = () => new Date(Date.now() + 60_000).toISOString();

const request = (over: Partial<PendingRequest> = {}): PendingRequest => ({
  id: "p-1",
  plugin: "slack-digest",
  name: "Slack digest",
  perm: "net",
  scope: "api.slack.com",
  permission: "net:api.slack.com",
  ts: "2026-11-24T10:00:00+00:00",
  context: "GET https://api.slack.com/conversations.history",
  decision: null,
  expires_at: inAMinute(),
  expired: false,
  ...over,
});

const list: PluginList = {
  ok: true,
  pending: 1,
  plugins_off: false,
  plugins: [
    {
      id: "slack-digest",
      name: "Slack digest",
      version: "0.1.0",
      description: "Daily digest",
      status: "enabled",
      risk: "medium",
      permissions: [
        { permission: "net:api.slack.com", declared: true, state: "allow_always" },
        { permission: "task.write", declared: true, state: "undecided" },
      ],
      pending: 1,
    },
    {
      id: "broken",
      name: "Broken",
      status: "failed",
      error: "RuntimeError: boom",
      risk: "high",
      permissions: [],
      pending: 0,
    },
  ],
};

const detail = (over: Partial<PluginDetail> = {}): PluginDetail => ({
  ok: true,
  plugin: { ...list.plugins[0], api: 1, entry: "main.py", source: "/src/slack-digest" },
  config: { channel: "general" },
  permissions: list.plugins[0].permissions,
  report: {
    id: "slack-digest",
    version: "0.1.0",
    risk: "medium",
    findings: [
      { file: "main.py", line: 3, kind: "open", severity: "medium", detail: "open() outside ctx.fs" },
    ],
    declared: ["net:api.slack.com", "task.write"],
    detected: [
      { perm: "net", scope: "api.slack.com", via: "ctx" },
      { perm: "fs.read", scope: null, via: "direct" },
    ],
    files: [{ path: "main.py" }, { path: "plugin.yaml" }],
    sha256: "abcdef0123456789abcdef",
    ts: "2026-11-23T10:00:00+00:00",
  },
  pending: [request({ id: "p-9", plugin: "slack-digest", perm: "task.write", scope: null, permission: "task.write" })],
  audit: [
    {
      ts: "2026-11-24T09:00:00+00:00",
      plugin: "slack-digest",
      perm: "net",
      scope: "api.slack.com",
      decision: "allow",
      event: "check",
      reason: "net:api.slack.com",
    },
  ],
  backups: [{ name: "0.0.9", removed: false, at: "2026-11-20T10:00:00+00:00" }],
  plugins_off: false,
  ...over,
});

function pendingIs(items: PendingRequest[]) {
  server.use(
    http.get("/api/plugins/pending", () =>
      HttpResponse.json({ ok: true, pending: items, count: items.filter((i) => !i.expired).length }),
    ),
  );
}

function answers() {
  server.use(
    http.post("/api/plugins/pending/:id", async ({ request: req, params }) => {
      const body = await req.json();
      writes.push({ path: `/api/plugins/pending/${String(params.id)}`, body });
      return HttpResponse.json({ ok: true, decision: (body as { decision: string }).decision });
    }),
  );
}

describe("describe", () => {
  it("says what a permission does, with or without a scope", () => {
    expect(describePermission("net", "api.x.com")).toBe("access the internet at api.x.com");
    expect(describePermission("net", null)).toBe("access any address on the internet");
    expect(describePermission("weird", "x")).toBe("weird (x)");
  });

  it("counts down and never below zero", () => {
    expect(secondsLeft("2026-01-01T00:01:00Z", Date.parse("2026-01-01T00:00:00Z"))).toBe(60);
    expect(secondsLeft("2026-01-01T00:00:00Z", Date.parse("2026-01-01T00:05:00Z"))).toBe(0);
    expect(secondsLeft(null)).toBeNull();
  });
});

describe("PermissionPromptHost", () => {
  it("shows nothing when no plugin is waiting", async () => {
    renderApp(<PermissionPromptHost />);
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("opens the popup with the four answers for a waiting request", async () => {
    pendingIs([request()]);
    renderApp(<PermissionPromptHost />);
    const dialog = await screen.findByRole("dialog", { name: "Slack digest asks for permission" });
    expect(within(dialog).getByText("net:api.slack.com")).toBeInTheDocument();
    expect(within(dialog).getByText(/access the internet at api.slack.com/)).toBeInTheDocument();
    expect(within(dialog).getByText(/conversations.history/)).toBeInTheDocument();
    expect(within(dialog).getByText(/The call waits \d+ s/)).toBeInTheDocument();
    for (const name of ["Allow this time", "Allow always", "Block this time", "Block always"]) {
      expect(within(dialog).getByRole("button", { name })).toBeEnabled();
    }
  });

  it.each([
    ["Allow this time", "allow_once"],
    ["Allow always", "allow_always"],
    ["Block this time", "block_once"],
    ["Block always", "block_always"],
  ])("%s answers %s and moves on to the next request", async (label, decision) => {
    pendingIs([request(), request({ id: "p-2", name: "Other", plugin: "other", ts: "2026-11-24T10:00:05+00:00" })]);
    answers();
    const { user } = renderApp(<PermissionPromptHost />);
    const dialog = await screen.findByRole("dialog", { name: "Slack digest asks for permission" });
    expect(within(dialog).getByText("mais 1 pedido(s) na fila")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: label }));
    await waitFor(() =>
      expect(writes.find((w) => w.path === "/api/plugins/pending/p-1")?.body).toEqual({ decision }),
    );
    expect(await screen.findByRole("dialog", { name: "Other asks for permission" })).toBeInTheDocument();
  });

  it("closing without answering hides it here only", async () => {
    pendingIs([request()]);
    answers();
    const { user } = renderApp(<PermissionPromptHost />);
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "close" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(writes.some((w) => w.path.startsWith("/api/plugins/pending/"))).toBe(false);
  });

  it("skips expired and already-answered requests", async () => {
    pendingIs([request({ expired: true }), request({ id: "p-3", decision: "allow_once" })]);
    renderApp(<PermissionPromptHost />);
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("disables the answers on a read-only server and names the CLI", async () => {
    server.use(
      http.get("/api/meta", async () => {
        const { metaFixture } = await import("@/test/fixtures");
        return HttpResponse.json({ ...metaFixture, writable: false });
      }),
    );
    pendingIs([request()]);
    renderApp(<PermissionPromptHost />);
    const dialog = await screen.findByRole("dialog");
    await waitFor(() => expect(within(dialog).getByRole("button", { name: "Allow always" })).toBeDisabled());
    expect(within(dialog).getByText(/plugin.py permit --pending p-1/)).toBeInTheDocument();
  });
});

describe("PluginsSection", () => {
  it("lists plugins with status, risk and permission counts", async () => {
    server.use(http.get("/api/plugins", () => HttpResponse.json(list)));
    renderApp(<PluginsSection />, { route: "/plugins" });
    expect(await screen.findByText("Slack digest")).toBeInTheDocument();
    expect(screen.getByText("enabled")).toBeInTheDocument();
    expect(screen.getByText("risk medium")).toBeInTheDocument();
    expect(screen.getByText("1 allowed")).toBeInTheDocument();
    expect(screen.getByText("1 undecided")).toBeInTheDocument();
    expect(screen.getByText("1 waiting")).toBeInTheDocument();
    expect(screen.getByText("RuntimeError: boom")).toBeInTheDocument();
    expect(screen.getByText(/not a\s+sandbox/)).toBeInTheDocument();
  });

  it("says how to install when there is nothing", async () => {
    renderApp(<PluginsSection />, { route: "/plugins" });
    expect(await screen.findByText("No plugins installed")).toBeInTheDocument();
    expect(screen.getByText(/Use .Install plugin. to add one/)).toBeInTheDocument();
  });
});

function renderPage() {
  return renderApp(
    <Routes>
      <Route path="/plugins" element={<p>the list</p>} />
      <Route path="/plugins/:id" element={<PluginPage />} />
    </Routes>,
    { route: "/plugins/slack-digest" },
  );
}

describe("PluginPage", () => {
  it("shows permissions, the evaluation, waiting requests, audit and backups", async () => {
    server.use(http.get("/api/plugin", () => HttpResponse.json(detail())));
    renderPage();
    expect(await screen.findByRole("heading", { name: "Slack digest" })).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "net:api.slack.com decision" })).toHaveValue("allow_always");
    expect(screen.getByRole("combobox", { name: "task.write decision" })).toHaveValue("undecided");
    expect(screen.getByText("open() outside ctx.fs")).toBeInTheDocument();
    expect(screen.getByText("fs.read")).toBeInTheDocument(); // goes around ctx
    expect(screen.getByText("Waiting for you")).toBeInTheDocument();
    expect(screen.getByRole("table", { name: "audit" })).toBeInTheDocument();
    expect(screen.getByText("0.0.9")).toBeInTheDocument();
    expect(screen.getByText('"general"')).toBeInTheDocument();
  });

  it("decides, revokes, answers and disables", async () => {
    server.use(http.get("/api/plugin", () => HttpResponse.json(detail())));
    answers();
    const { user } = renderPage();
    await user.selectOptions(await screen.findByRole("combobox", { name: "task.write decision" }), "block_always");
    await waitFor(() =>
      expect(writes.find((w) => w.path === "/api/plugin-permission")?.body).toEqual({
        id: "slack-digest",
        permission: "task.write",
        state: "block_always",
      }),
    );
    await user.selectOptions(screen.getByRole("combobox", { name: "net:api.slack.com decision" }), "undecided");
    await waitFor(() =>
      expect(writes.find((w) => w.path === "/api/plugin-revoke")?.body).toEqual({
        id: "slack-digest",
        permission: "net:api.slack.com",
      }),
    );
    await user.click(screen.getByRole("button", { name: "Block this time" }));
    await waitFor(() =>
      expect(writes.find((w) => w.path === "/api/plugins/pending/p-9")?.body).toEqual({ decision: "block_once" }),
    );
    await user.click(screen.getByRole("checkbox", { name: "Slack digest enabled" }));
    await waitFor(() =>
      expect(writes.find((w) => w.path === "/api/plugin-enable")?.body).toEqual({
        id: "slack-digest",
        enabled: false,
      }),
    );
  });

  it("removes after confirming, and goes back to the list", async () => {
    server.use(http.get("/api/plugin", () => HttpResponse.json(detail())));
    const { user } = renderPage();
    await user.click(await screen.findByRole("button", { name: "Remove" }));
    const dialog = await screen.findByRole("dialog", { name: "Remove Slack digest?" });
    await user.click(within(dialog).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(writes.find((w) => w.path === "/api/plugin-remove")?.body).toEqual({ id: "slack-digest" }));
    expect(await screen.findByText("the list")).toBeInTheDocument();
  });

  it("says so when the plugin is not there", async () => {
    server.use(
      http.get("/api/plugin", () => HttpResponse.json({ ok: false, error: "no plugin slack-digest" }, { status: 404 })),
    );
    renderPage();
    expect(await screen.findByText("no plugin slack-digest")).toBeInTheDocument();
  });
});

describe("InstallPlugin", () => {
  const check = (id: string, level: "error" | "warning" | "info", ok: boolean, message: string) => ({
    id,
    level,
    ok,
    message,
  });
  const cand = (id: string, name: string, over: Record<string, unknown> = {}) => ({
    subdir: `plugins/${id}`,
    id,
    name,
    version: "0.1.0",
    description: "",
    valid: true,
    blocked: false,
    error: "",
    checks: [check("manifest", "error", true, "manifest valid")],
    report: {
      id,
      version: "0.1.0",
      risk: "low",
      findings: [],
      declared: ["task.write"],
      detected: [],
      file_count: 2,
      sha256: `sha-${id}`,
      ts: "",
    },
    action: "install",
    installed: null,
    ...over,
  });
  const session = {
    ok: true,
    session: "tok",
    kind: "git",
    source: "https://example.com/plugins",
    commit: "0123456789abcdef",
    ref: "",
    expires_in_s: 1800,
    candidates: [
      cand("alpha", "Alpha (autor em português: Olá)"),
      cand("beta", "Beta"),
      cand("gamma", "Gamma", {
        blocked: true,
        checks: [check("entry", "error", false, "main.py must define a top-level register(ctx)")],
      }),
    ],
  };

  it("lists every plugin of a repository and installs only the picked ones", async () => {
    server.use(
      http.post("/api/plugin-evaluate", () => HttpResponse.json(session)),
      http.post("/api/plugin-install", async ({ request: req }) => {
        const body = await req.json();
        writes.push({ path: "/api/plugin-install", body });
        return HttpResponse.json({
          ok: true,
          all_installed: true,
          results: [{ id: "beta", ok: true, version: "0.1.0", status: "disabled" }],
        });
      }),
    );
    const { user } = renderApp(<PluginsSection />);
    await user.click(await screen.findByRole("button", { name: "Install plugin" }));
    await user.type(screen.getByLabelText(/Repository URL/), "https://example.com/plugins");
    await user.click(screen.getByRole("button", { name: "Evaluate" }));
    // the name is shown as its author wrote it
    expect(await screen.findByText("Alpha (autor em português: Olá)")).toBeInTheDocument();
    expect(screen.getByText(/must define a top-level register/)).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: /Gamma/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Install 0 plugins/ })).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: /Beta/ }));
    await user.click(screen.getByRole("button", { name: /Install 1 plugin/ }));
    await screen.findByText(/installed 0.1.0/);
    expect(writes.find((w) => w.path === "/api/plugin-install")?.body).toEqual({
      session: "tok",
      plugins: [{ id: "beta", sha256: "sha-beta" }],
    });
  });

  it("shows the server's refusal on the source step", async () => {
    server.use(
      http.post("/api/plugin-evaluate", () =>
        HttpResponse.json({ ok: false, error: "no plugin.yaml found" }, { status: 400 }),
      ),
    );
    const { user } = renderApp(<PluginsSection />);
    await user.click(await screen.findByRole("button", { name: "Install plugin" }));
    await user.type(screen.getByLabelText(/Repository URL/), "https://example.com/x");
    await user.click(screen.getByRole("button", { name: "Evaluate" }));
    expect(await screen.findByText(/no plugin.yaml found/)).toBeInTheDocument();
  });
});
