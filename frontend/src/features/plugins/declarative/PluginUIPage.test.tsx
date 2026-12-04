import { describe, expect, it } from "vitest";
import { http, HttpResponse } from "msw";
import { screen } from "@testing-library/react";
import { server } from "@/test/server";
import { renderApp } from "@/test/utils";
import { PluginUIPage } from "./PluginUIPage";

const payload = {
  ok: true,
  plugin: { id: "demo", name: "Demo plugin", version: "0.1.0", status: "enabled", loaded: true },
  pages: [
    {
      id: "main",
      title: "Main",
      description: "",
      blocks: [
        { type: "button", id: "go", title: "", label: "Go", action: "go", confirm: "", variant: "contained", tone: "default", available: true },
      ],
    },
  ],
  errors: ["ui[1].blocks[0].type: one of text, form, table, list, button"],
};

describe("PluginUIPage", () => {
  it("fetches the plugin's pages and runs a block through the API", async () => {
    let sent: unknown = null;
    server.use(
      http.get("/api/plugin-ui/demo", () => HttpResponse.json(payload)),
      http.post("/api/plugin-ui/demo/run", async ({ request }) => {
        sent = await request.json();
        return HttpResponse.json({ ok: true, message: "went" });
      }),
    );
    const { user } = renderApp(<PluginUIPage pluginId="demo" />, { withMeta: false });
    expect(await screen.findByText("Demo plugin")).toBeInTheDocument();
    expect(screen.getByText(/left out because it breaks the/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Go" }));
    expect(await screen.findByText("went")).toBeInTheDocument();
    expect(sent).toEqual({ page: "main", block: "go", role: "click" });
  });

  it("shows the server's refusal of an action", async () => {
    server.use(
      http.get("/api/plugin-ui/demo", () => HttpResponse.json(payload)),
      http.post("/api/plugin-ui/demo/run", () =>
        HttpResponse.json({ ok: false, error: "server started with --no-write; writes are disabled" }, { status: 403 }),
      ),
    );
    const { user } = renderApp(<PluginUIPage pluginId="demo" />, { withMeta: false });
    await user.click(await screen.findByRole("button", { name: "Go" }));
    expect(await screen.findByText(/writes are disabled/)).toBeInTheDocument();
  });

  it("says when the plugin is unknown", async () => {
    server.use(http.get("/api/plugin-ui/nope", () => HttpResponse.json({ ok: false, error: "no plugin nope" }, { status: 404 })));
    renderApp(<PluginUIPage pluginId="nope" />, { withMeta: false });
    expect(await screen.findByText("no plugin nope")).toBeInTheDocument();
  });
});
