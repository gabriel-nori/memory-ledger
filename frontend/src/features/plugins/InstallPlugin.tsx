import { useRef, useState } from "react";
import { Badge, Button, Checkbox, Field, Modal, Pills, Spinner, StatusMessage, TextInput } from "@/components";
import type { BadgeTone } from "@/components";
import { pluralize } from "@/lib/format";
import { pluginsApi } from "./api";
import { RISK_TONE } from "./risk";
import type { InstallCandidate, InstallResult, InstallSession } from "./types";

type Step = "source" | "review" | "done";
type Mode = "git" | "url" | "zip";

const MODES = [
  { value: "git", label: "Git repository" },
  { value: "url", label: "Zip URL" },
  { value: "zip", label: "Upload .zip" },
];

const ACTION_LABEL: Record<InstallCandidate["action"], string> = {
  install: "new",
  update: "update",
  reinstall: "same version",
  downgrade: "older version",
  none: "",
};
const ACTION_TONE: Record<InstallCandidate["action"], BadgeTone> = {
  install: "accent",
  update: "accent",
  reinstall: "neutral",
  downgrade: "warn",
  none: "neutral",
};

function messageOf(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function CandidateRow({
  cand,
  picked,
  onPick,
}: {
  cand: InstallCandidate;
  picked: boolean;
  onPick: (on: boolean) => void;
}) {
  const [open, setOpen] = useState(false);
  const failed = cand.checks.filter((c) => !c.ok);
  const errors = failed.filter((c) => c.level === "error");
  const warnings = failed.filter((c) => c.level !== "error");
  const r = cand.report;
  return (
    <div className="ml-plugins__cand">
      <div className="ml-plugins__cand-head">
        {/* the name is shown exactly as its author wrote it */}
        <Checkbox
          checked={picked}
          disabled={cand.blocked}
          onChange={onPick}
          label={<span className="ml-plugins__card-title">{cand.name || cand.subdir || "(root)"}</span>}
        />
        <span className="ml-plugins__muted">
          {cand.id}
          {cand.version ? ` · ${cand.version}` : ""}
          {cand.subdir ? ` · ${cand.subdir}/` : ""}
        </span>
        <span className="ml-plugins__spacer" />
        {cand.action !== "none" && cand.action !== "install" ? (
          <Badge tone={ACTION_TONE[cand.action]}>
            {ACTION_LABEL[cand.action]}
            {cand.installed?.version ? ` (installed ${cand.installed.version})` : ""}
          </Badge>
        ) : null}
        {r ? <Badge tone={RISK_TONE[r.risk]}>risk {r.risk}</Badge> : null}
        {cand.blocked ? <Badge tone="danger">cannot install</Badge> : null}
      </div>
      {cand.description ? <p className="ml-plugins__hint">{cand.description}</p> : null}
      {errors.map((c) => (
        <StatusMessage key={c.id} tone="error">
          {c.id}: {c.message}
        </StatusMessage>
      ))}
      {warnings.map((c) => (
        <StatusMessage key={c.id} tone="info">
          {c.id}: {c.message}
        </StatusMessage>
      ))}
      {r ? (
        <>
          <div className="ml-plugins__counts">
            <span className="ml-plugins__muted">asks for:</span>
            {r.declared.length ? (
              r.declared.map((p) => <Badge key={p} tone="neutral">{p}</Badge>)
            ) : (
              <span className="ml-plugins__muted">no permissions</span>
            )}
          </div>
          <Button size="sm" variant="ghost" onClick={() => setOpen(!open)}>
            {open ? "Hide" : "Show"} {pluralize(r.findings_total ?? r.findings.length, "finding")} ·{" "}
            {pluralize(r.file_count, "file")}
          </Button>
          {open ? (
            <ul className="ml-plugins__findings">
              {r.findings.length === 0 ? <li>nothing flagged in the code</li> : null}
              {r.findings.map((f, i) => (
                <li key={i}>
                  <Badge tone={RISK_TONE[f.severity]}>{f.severity}</Badge> <code>{f.file}:{f.line}</code> {f.detail}
                </li>
              ))}
            </ul>
          ) : null}
        </>
      ) : null}
    </div>
  );
}

/**
 * Install plugins from a git repository, a zip URL or an uploaded zip, in three
 * steps: choose the source, read the evaluation of every plugin it holds and
 * pick which to install, then see what went in. Nothing from the source runs
 * before the owner approves; installed plugins stay disabled.
 */
export function InstallPlugin({ onClose, onInstalled }: { onClose: () => void; onInstalled: () => void }) {
  const [step, setStep] = useState<Step>("source");
  const [mode, setMode] = useState<Mode>("git");
  const [source, setSource] = useState("");
  const [ref, setRef] = useState("");
  const file = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [session, setSession] = useState<InstallSession | null>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [results, setResults] = useState<InstallResult[]>([]);

  const canEvaluate = mode === "zip" ? true : source.trim().length > 0;

  async function evaluate() {
    setBusy(true);
    setError("");
    try {
      let s: InstallSession;
      if (mode === "zip") {
        const f = file.current?.files?.[0];
        if (!f) throw new Error("choose a .zip file");
        s = await pluginsApi.evaluateUpload(f);
      } else {
        s = await pluginsApi.evaluateSource(source.trim(), mode === "git" ? ref.trim() : "");
      }
      setSession(s);
      // one installable plugin: already picked; several: the owner chooses.
      const ok = s.candidates.filter((c) => !c.blocked);
      setPicked(new Set(ok.length === 1 ? [ok[0].id] : []));
      setStep("review");
    } catch (e) {
      setError(messageOf(e));
    } finally {
      setBusy(false);
    }
  }

  async function install() {
    if (!session) return;
    setBusy(true);
    setError("");
    try {
      const plugins = session.candidates
        .filter((c) => picked.has(c.id) && c.report)
        .map((c) => ({ id: c.id, sha256: c.report!.sha256 }));
      const res = await pluginsApi.installPicked(session.session, plugins);
      setResults(res.results);
      setStep("done");
      if (res.results.some((r) => r.ok)) onInstalled();
    } catch (e) {
      setError(messageOf(e));
    } finally {
      setBusy(false);
    }
  }

  function close() {
    if (session && step !== "done") void pluginsApi.cancelInstall(session.session).catch(() => undefined);
    onClose();
  }

  const installable = session?.candidates.filter((c) => !c.blocked) ?? [];
  const toggle = (id: string, on: boolean) =>
    setPicked((prev) => {
      const next = new Set(prev);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });

  return (
    <Modal
      title="Install plugins"
      subtitle={
        step === "source"
          ? "1 of 3 · choose where the plugin comes from"
          : step === "review"
            ? "2 of 3 · review and choose"
            : "3 of 3 · done"
      }
      onClose={close}
      width={720}
      footer={
        <>
          {step === "source" ? (
            <Button variant="primary" disabled={busy || !canEvaluate} onClick={evaluate}>
              {busy ? "Evaluating…" : "Evaluate"}
            </Button>
          ) : null}
          {step === "review" ? (
            <>
              <Button onClick={() => setStep("source")} disabled={busy}>
                Back
              </Button>
              <Button variant="primary" disabled={busy || picked.size === 0} onClick={install}>
                {busy ? "Installing…" : `Install ${pluralize(picked.size, "plugin")} (disabled)`}
              </Button>
            </>
          ) : null}
          {step === "done" ? (
            <Button variant="primary" onClick={onClose}>
              Close
            </Button>
          ) : null}
        </>
      }
    >
      {error ? <StatusMessage tone="error">{error}</StatusMessage> : null}

      {step === "source" ? (
        <>
          <Pills options={MODES} value={mode} onChange={(v) => setMode(v as Mode)} />
          {mode === "zip" ? (
            <Field label="Zip file" hint="At most 20 MB. It is unpacked and read, never run.">
              {(id) => <input id={id} ref={file} type="file" accept=".zip,application/zip" />}
            </Field>
          ) : (
            <>
              <Field
                label={mode === "git" ? "Repository URL" : "Zip URL"}
                hint={
                  mode === "git"
                    ? "https://… or git+https://…. A repository may hold several plugins: you pick which to install."
                    : "A direct link to a .zip. It may hold several plugins."
                }
              >
                {(id) => (
                  <TextInput
                    id={id}
                    value={source}
                    placeholder={mode === "git" ? "https://github.com/owner/plugins" : "https://…/plugin.zip"}
                    onChange={(e) => setSource(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && canEvaluate && !busy) void evaluate();
                    }}
                  />
                )}
              </Field>
              {mode === "git" ? (
                <Field label="Branch or tag" hint="Leave empty for the default branch.">
                  {(id) => <TextInput id={id} value={ref} onChange={(e) => setRef(e.target.value)} />}
                </Field>
              ) : null}
            </>
          )}
          <p className="ml-plugins__hint">
            Nothing is installed or run yet: the plugin is unpacked, checked against the contract and analysed
            first. A plugin runs in the brain&rsquo;s own process, so read the evaluation before you approve.
          </p>
          {busy ? <Spinner label="evaluating" /> : null}
        </>
      ) : null}

      {step === "review" && session ? (
        <>
          <p className="ml-plugins__hint">
            {pluralize(session.candidates.length, "plugin")} in <code>{session.source}</code>
            {session.commit ? <> at <code>{session.commit.slice(0, 12)}</code></> : null}.
          </p>
          {installable.length > 1 ? (
            <div className="ml-plugins__counts">
              <Button
                size="sm"
                onClick={() => setPicked(new Set(installable.map((c) => c.id)))}
                disabled={picked.size === installable.length}
              >
                Select all
              </Button>
              <Button size="sm" onClick={() => setPicked(new Set())} disabled={picked.size === 0}>
                Select none
              </Button>
            </div>
          ) : null}
          {session.candidates.map((c) => (
            <CandidateRow
              key={c.subdir || c.id}
              cand={c}
              picked={picked.has(c.id)}
              onPick={(on) => toggle(c.id, on)}
            />
          ))}
        </>
      ) : null}

      {step === "done" ? (
        <>
          {results.map((r) => (
            <StatusMessage key={r.id} tone={r.ok ? "success" : "error"}>
              <strong>{r.id}</strong>{" "}
              {r.ok
                ? `installed ${r.version}${r.updated_from ? ` (was ${r.updated_from})` : ""}, disabled`
                : r.error}
            </StatusMessage>
          ))}
          <p className="ml-plugins__hint">
            Installed plugins are disabled. Open one to review its permissions and turn it on.
          </p>
        </>
      ) : null}
    </Modal>
  );
}
