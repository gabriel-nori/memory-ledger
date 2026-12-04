import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { Section } from "@/features/shell/Section";
import {
  Badge,
  Button,
  Card,
  Checkbox,
  ConfirmDialog,
  EmptyState,
  KeyValue,
  Select,
  Spinner,
  StatusMessage,
} from "@/components";
import { useMeta } from "@/api/MetaContext";
import { useAsync } from "@/hooks/useAsync";
import { formatDate } from "@/lib/format";
import { pluginsApi } from "./api";
import { DecisionButtons } from "./DecisionButtons";
import { describePermission } from "./describe";
import { RISK_TONE, STATUS_TONE, SandboxNote } from "./PluginsSection";
import type { EvalReport, PendingDecision, PermissionState, PluginDetail } from "./types";
import "./plugins.css";

const STATE_OPTIONS: { value: PermissionState; label: string }[] = [
  { value: "undecided", label: "Ask (undecided)" },
  { value: "allow_always", label: "Allow always" },
  { value: "block_always", label: "Block always" },
];

type Out = { text: string; tone: "success" | "error" } | null;

const message = (err: unknown) => (err instanceof Error ? err.message : String(err));

function permKey(permission: string): [string, string | null] {
  const i = permission.indexOf(":");
  return i < 0 ? [permission, null] : [permission.slice(0, i), permission.slice(i + 1)];
}

function Report({ report }: { report: EvalReport | null }) {
  if (!report) {
    return <p className="ml-plugins__hint">No evaluation report on disk for the installed copy.</p>;
  }
  const direct = report.detected.filter((d) => d.via === "direct");
  return (
    <>
      <div className="ml-plugins__row">
        <Badge tone={RISK_TONE[report.risk] ?? "neutral"}>risk {report.risk}</Badge>
        <span className="ml-plugins__muted">
          {report.files.length} file(s) · evaluated {formatDate(report.ts)} · sha256 {report.sha256.slice(0, 16)}…
        </span>
      </div>
      <KeyValue
        pairs={[
          ["Declared", report.declared.length ? report.declared.join(", ") : "none"],
          [
            "Uses through ctx",
            report.detected
              .filter((d) => d.via === "ctx")
              .map((d) => d.perm + (d.scope ? `:${d.scope}` : ""))
              .join(", ") || "none seen",
          ],
          [
            "Goes around ctx",
            direct.length ? direct.map((d) => d.perm + (d.scope ? `:${d.scope}` : "")).join(", ") : "nothing seen",
          ],
        ]}
      />
      {report.findings.length ? (
        <ul className="ml-plugins__findings" aria-label="findings">
          {report.findings.map((f, i) => (
            <li key={i}>
              <Badge tone={RISK_TONE[f.severity] ?? "neutral"}>{f.severity}</Badge>{" "}
              <code>
                {f.file}
                {f.line ? `:${f.line}` : ""}
              </code>{" "}
              {f.detail}
            </li>
          ))}
          {report.findings_total && report.findings_total > report.findings.length ? (
            <li className="ml-plugins__muted">
              and {report.findings_total - report.findings.length} more (see <code>plugin.py show</code>)
            </li>
          ) : null}
        </ul>
      ) : (
        <p className="ml-plugins__hint">No findings.</p>
      )}
    </>
  );
}

/**
 * One plugin: switch it on or off, decide or revoke each permission, answer
 * its waiting requests, read the install evaluation and the audit log, or
 * remove it (moved to a backup, never deleted).
 */
export function PluginPage() {
  const { id = "" } = useParams();
  const navigate = useNavigate();
  const { writable } = useMeta();
  const detail = useAsync<PluginDetail>((signal) => pluginsApi.detail(id, signal), [id]);
  const [busy, setBusy] = useState("");
  const [out, setOut] = useState<Out>(null);
  const [confirmRemove, setConfirmRemove] = useState(false);

  const run = async (key: string, fn: () => Promise<string>) => {
    setBusy(key);
    setOut(null);
    try {
      setOut({ text: await fn(), tone: "success" });
      detail.reload();
    } catch (err) {
      setOut({ text: message(err), tone: "error" });
    } finally {
      setBusy("");
    }
  };

  const back = (
    <div className="ml-plugins__back">
      <Link to="/plugins">← all plugins</Link>
    </div>
  );

  if (detail.loading && !detail.data) {
    return (
      <Section title="Plugin">
        {back}
        <Spinner label="reading the plugin" />
      </Section>
    );
  }
  if (detail.error || !detail.data) {
    return (
      <Section title="Plugin">
        {back}
        <StatusMessage tone="error">{detail.error ?? "not found"}</StatusMessage>
      </Section>
    );
  }

  const d = detail.data;
  const p = d.plugin;
  const name = p.name ?? p.id;

  const setState = (permission: string, state: PermissionState) =>
    run(`perm:${permission}`, async () => {
      if (state === "undecided") await pluginsApi.revoke(p.id, permission);
      else await pluginsApi.setPermission(p.id, permission, state);
      return `${permission}: ${STATE_OPTIONS.find((o) => o.value === state)?.label.toLowerCase()}.`;
    });

  const answer = (pendingId: string, decision: PendingDecision) =>
    run(`pending:${pendingId}:${decision}`, async () => {
      await pluginsApi.answer(pendingId, decision);
      return "Answered.";
    });

  return (
    <Section title={name} lead={p.description || undefined}>
      {back}
      {out ? <StatusMessage tone={out.tone}>{out.text}</StatusMessage> : null}

      <Card>
        <div className="ml-plugins__row">
          {p.status ? <Badge tone={STATUS_TONE[p.status] ?? "neutral"}>{p.status}</Badge> : null}
          {p.risk ? <Badge tone={RISK_TONE[p.risk] ?? "neutral"}>risk {p.risk}</Badge> : null}
          <span className="ml-plugins__muted">
            {p.id}
            {p.version ? ` · ${p.version}` : ""}
          </span>
        </div>
        {p.status === "failed" && p.error ? (
          <StatusMessage tone="error">Isolated after a failure: {p.error}</StatusMessage>
        ) : null}
        {p.manifest_error ? <StatusMessage tone="error">{p.manifest_error}</StatusMessage> : null}
        {d.plugins_off ? (
          <StatusMessage tone="info">Plugins are off on this server: nothing is loaded.</StatusMessage>
        ) : null}
        <KeyValue
          pairs={[
            ["Source", p.source],
            ["Installed", formatDate(p.installed_at)],
            ["API", p.api !== undefined ? String(p.api) : ""],
            ["Entry", p.entry],
          ]}
        />
        <div className="ml-plugins__row">
          <Checkbox
            checked={p.status === "enabled"}
            disabled={!writable || busy === "enable" || !!p.manifest_error}
            label={`${name} enabled`}
            onChange={(on) =>
              run("enable", async () => {
                await pluginsApi.enable(p.id, on);
                return on
                  ? `${name} is enabled; it loads the next time plugins are loaded.`
                  : `${name} is disabled.`;
              })
            }
          />
          <span className="ml-plugins__spacer" />
          <Button variant="danger" size="sm" disabled={!writable || !!busy} onClick={() => setConfirmRemove(true)}>
            Remove
          </Button>
        </div>
      </Card>

      {d.pending.length ? (
        <Card>
          <h2 className="ml-plugins__h">Waiting for you</h2>
          {d.pending.map((r) => (
            <div key={r.id} className="ml-plugins__pending">
              <p className="ml-plugins__hint">
                <code>{r.permission}</code> — {describePermission(r.perm, r.scope)}
                {r.context ? ` · ${r.context}` : ""}
                {r.expired ? " · expired (blocked this once)" : ""}
              </p>
              {!r.expired ? (
                <DecisionButtons
                  disabled={!writable}
                  busy={
                    busy.startsWith(`pending:${r.id}:`) ? (busy.split(":")[2] as PendingDecision) : null
                  }
                  onDecide={(dec) => void answer(r.id, dec)}
                />
              ) : null}
            </div>
          ))}
        </Card>
      ) : null}

      <Card>
        <div className="ml-plugins__row">
          <h2 className="ml-plugins__h">Permissions</h2>
          <span className="ml-plugins__spacer" />
          <Button
            size="sm"
            disabled={!writable || !!busy || !d.permissions.some((r) => r.state !== "undecided")}
            onClick={() =>
              run("revoke", async () => {
                const res = await pluginsApi.revoke(p.id);
                return res.revoked.length ? `Revoked ${res.revoked.join(", ")}.` : "Nothing to revoke.";
              })
            }
          >
            Revoke all
          </Button>
        </div>
        <p className="ml-plugins__hint">
          &ldquo;Ask&rdquo; opens the popup the next time the plugin needs it. A permission the manifest does not
          declare is always blocked, whatever is saved here.
        </p>
        {d.permissions.length === 0 ? (
          <EmptyState title="It declares no permissions" hint="Everything it asks for through ctx is blocked." />
        ) : (
          d.permissions.map((r) => {
            const [perm, scope] = permKey(r.permission);
            return (
              <div key={r.permission} className="ml-plugins__perm">
                <div>
                  <code>{r.permission}</code>{" "}
                  {!r.declared ? <Badge tone="warn">not declared</Badge> : null}
                  <div className="ml-plugins__muted">{describePermission(perm, scope)}</div>
                </div>
                <Select
                  aria-label={`${r.permission} decision`}
                  value={r.state}
                  disabled={!writable || !!busy}
                  options={STATE_OPTIONS}
                  onChange={(e) => void setState(r.permission, e.target.value as PermissionState)}
                />
              </div>
            );
          })
        )}
      </Card>

      <Card>
        <h2 className="ml-plugins__h">Evaluation</h2>
        <SandboxNote />
        <Report report={d.report} />
      </Card>

      {Object.keys(d.config).length ? (
        <Card>
          <h2 className="ml-plugins__h">Config</h2>
          <p className="ml-plugins__hint">
            Change it with <code>plugin.py config {p.id} key=value</code>.
          </p>
          <KeyValue pairs={Object.entries(d.config).map(([k, v]) => [k, JSON.stringify(v)])} />
        </Card>
      ) : null}

      <Card>
        <h2 className="ml-plugins__h">Audit</h2>
        <p className="ml-plugins__hint">The last {d.audit.length} decisions and uses, newest first.</p>
        {d.audit.length ? (
          <div className="ml-plugins__scroll">
            <table className="ml-plugins__table" aria-label="audit">
              <thead>
                <tr>
                  <th>When</th>
                  <th>Event</th>
                  <th>Permission</th>
                  <th>Decision</th>
                  <th>Why</th>
                </tr>
              </thead>
              <tbody>
                {d.audit.map((a, i) => (
                  <tr key={i}>
                    <td>{formatDate(a.ts)}</td>
                    <td>{a.event}</td>
                    <td>
                      <code>{a.perm + (a.scope ? `:${a.scope}` : "")}</code>
                    </td>
                    <td>{a.decision}</td>
                    <td className="is-wrap">{[a.reason, a.context].filter(Boolean).join(" · ")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="ml-plugins__hint">Nothing yet.</p>
        )}
      </Card>

      {d.backups.length ? (
        <Card>
          <h2 className="ml-plugins__h">Backups</h2>
          <p className="ml-plugins__hint">
            Earlier versions. Put one back with <code>plugin.py rollback {p.id} [--version V]</code>.
          </p>
          <KeyValue pairs={d.backups.map((b) => [b.name, formatDate(b.at)])} />
        </Card>
      ) : null}

      {confirmRemove ? (
        <ConfirmDialog
          title={`Remove ${name}?`}
          danger
          confirmLabel="Remove"
          busy={busy === "remove"}
          body={
            <p>
              It moves to <code>plugins/_backup/{p.id}/</code> and its permission decisions are revoked. Nothing is
              deleted: its data, store and log stay, and <code>plugin.py rollback</code> brings it back.
            </p>
          }
          onCancel={() => setConfirmRemove(false)}
          onConfirm={async () => {
            setBusy("remove");
            try {
              await pluginsApi.remove(p.id);
              navigate("/plugins");
            } catch (err) {
              setOut({ text: message(err), tone: "error" });
              setConfirmRemove(false);
            } finally {
              setBusy("");
            }
          }}
        />
      ) : null}
    </Section>
  );
}
