import { useEffect, useMemo, useRef, useState } from "react";
import "./workflow-json.css";
import {
  WORKFLOW_SCHEMA,
  buildWorkflowDocument,
  checkWorkflowText,
  documentToProjectUpdates,
  formatDocument,
  invokeExample,
  publishedWorkflowId,
} from "./workflowDocument";

const DRAFT_PREFIX = "xflows_json_draft:";

function readDraft(projectId) {
  try {
    return sessionStorage.getItem(DRAFT_PREFIX + projectId);
  } catch {
    return null;
  }
}

function writeDraft(projectId, text) {
  try {
    if (text === null) sessionStorage.removeItem(DRAFT_PREFIX + projectId);
    else sessionStorage.setItem(DRAFT_PREFIX + projectId, text);
  } catch {
    // Storage blocked: edits just won't survive a tab switch.
  }
}

async function copyText(text) {
  if (navigator.clipboard?.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const area = document.createElement("textarea");
  area.value = text;
  document.body.appendChild(area);
  area.select();
  document.execCommand("copy");
  area.remove();
}

function downloadText(filename, text) {
  const url = URL.createObjectURL(new Blob([text], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

function slug(name) {
  return (name || "workflow").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "workflow";
}

/**
 * The Import / Export tab (XP-10): the whole workflow as JSON — copy it, edit
 * it in place, or paste/upload a generated one — validated live against
 * workflow.schema.json and the editor's graph rules, then Replace.
 */
function ImportExportPanel({ project, onReplace, onPublish, published = null, apiBaseUrl = "" }) {
  const savedText = useMemo(() => formatDocument(buildWorkflowDocument(project)), [project]);
  const [text, setText] = useState(() => readDraft(project.id) ?? savedText);
  const [restored] = useState(() => {
    const draft = readDraft(project.id);
    return draft !== null && draft !== savedText;
  });
  const [notice, setNotice] = useState(null);
  const [busy, setBusy] = useState(false);
  const [publishState, setPublishState] = useState(published);
  const fileInput = useRef(null);

  const check = useMemo(() => checkWorkflowText(text, project), [text, project]);
  const dirty = text !== savedText;
  const valid = check.errors.length === 0;

  useEffect(() => setPublishState(published), [published]);

  useEffect(() => {
    writeDraft(project.id, dirty ? text : null);
  }, [project.id, text, dirty]);

  useEffect(() => {
    if (!dirty) return undefined;
    const warn = (event) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const flash = (message, kind = "ok") => setNotice({ message, kind });

  const onUpload = (event) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      setText(String(reader.result || ""));
      flash(`Loaded ${file.name}. Review it, then Replace workflow to apply.`);
    };
    reader.readAsText(file);
  };

  const onFormat = () => {
    if (check.document) setText(formatDocument(check.document));
  };

  const onRevert = () => {
    setText(savedText);
    writeDraft(project.id, null);
    flash("Reverted to the saved workflow.");
  };

  const onReplaceClick = async () => {
    if (!valid || !dirty) return;
    const summary = `${check.document.nodes.length} nodes and ${check.document.edges.length} edges`;
    if (!window.confirm(`Replace this project's workflow with the edited JSON (${summary})?`)) return;
    setBusy(true);
    const updates = documentToProjectUpdates(check.document, project);
    try {
      const result = await onReplace(updates);
      // Show the document as the project now stores it (id normalised,
      // API-owned fields dropped), so the editor reads as saved.
      setText(formatDocument(buildWorkflowDocument({ ...project, ...updates })));
      writeDraft(project.id, null);
      flash(result?.localOnly ? "Workflow replaced locally; the API could not be reached." : "Workflow replaced. The Flow tab shows the new graph.", result?.localOnly ? "warn" : "ok");
    } catch (error) {
      flash(`Replace failed: ${error.message || error}`, "err");
    } finally {
      setBusy(false);
    }
  };

  const onPublishClick = async () => {
    setBusy(true);
    try {
      const result = await onPublish();
      setPublishState(result);
      flash(`Published ${result.workflow.id} version ${result.workflow.version}.`);
    } catch (error) {
      flash(`Publish failed: ${error.message || error}`, "err");
    } finally {
      setBusy(false);
    }
  };

  const invokePath = publishState?.invokePath || `/workflows/${publishedWorkflowId(project.id)}/runs`;
  const curl = invokeExample(apiBaseUrl, invokePath);
  const schemaText = formatDocument(WORKFLOW_SCHEMA);

  return (
    <section className="panel project-panel wj-panel">
      <h2>Import / Export</h2>
      <p className="muted">
        The whole workflow as JSON, in the format of <span className="mono">workflow.schema.json</span>. Copy
        it, edit it here, or paste or upload a generated one, then <strong>Replace workflow</strong>.
      </p>

      <div className="wj-toolbar">
        <button type="button" className="btn" onClick={() => copyText(text).then(() => flash("Copied to the clipboard."))}>
          Copy
        </button>
        <button type="button" className="btn" onClick={() => downloadText(`${slug(project.name)}.workflow.json`, text)}>
          Download
        </button>
        <button type="button" className="btn" onClick={() => fileInput.current?.click()}>
          Upload…
        </button>
        <input ref={fileInput} type="file" accept=".json,application/json" hidden onChange={onUpload} data-testid="wj-upload" />
        <button type="button" className="btn" onClick={onFormat} disabled={!check.document}>
          Format
        </button>
        <span className="wj-spacer" />
        <button type="button" className="btn" onClick={onRevert} disabled={!dirty || busy}>
          Revert
        </button>
        <button type="button" className="btn btn-primary" onClick={onReplaceClick} disabled={!dirty || !valid || busy}>
          Replace workflow
        </button>
      </div>

      <p className={`wj-status ${valid ? "wj-ok" : "wj-bad"}`} role="status">
        {valid
          ? `Valid · ${check.document.nodes.length} nodes · ${check.document.edges.length} edges`
          : `${check.errors.length} problem${check.errors.length === 1 ? "" : "s"}`}
        {dirty ? " · unsaved edits" : " · matches the saved workflow"}
        {restored && dirty ? " (restored from this session)" : ""}
      </p>

      <textarea
        className="wj-editor mono"
        aria-label="Workflow JSON"
        spellCheck={false}
        value={text}
        onChange={(event) => setText(event.target.value)}
      />

      {check.errors.length > 0 && (
        <ul className="wj-problems" aria-label="Problems">
          {check.errors.slice(0, 20).map((error, index) => (
            <li key={`${error.kind}-${index}`}>
              <span className="wj-tag">{error.kind}</span> {error.message}
            </li>
          ))}
          {check.errors.length > 20 && <li>…and {check.errors.length - 20} more.</li>}
        </ul>
      )}
      {valid && check.warnings.length > 0 && (
        <ul className="wj-warnings" aria-label="Warnings">
          {check.warnings.map((warning) => (
            <li key={warning}>{warning}</li>
          ))}
        </ul>
      )}
      {notice && <p className={`wj-notice wj-notice-${notice.kind}`}>{notice.message}</p>}

      <details className="wj-schema">
        <summary>JSON Schema</summary>
        <button type="button" className="btn-link" onClick={() => copyText(schemaText).then(() => flash("Schema copied."))}>
          Copy schema
        </button>
        <pre className="mono">{schemaText}</pre>
      </details>

      <section className="wj-publish">
        <h3>Publish for API callers</h3>
        <p className="muted">
          Test runs use <span className="mono">wf_{project.id}</span>. Publishing freezes the <em>saved</em> workflow as{" "}
          <span className="mono">{publishedWorkflowId(project.id)}</span>, the id to put in your persona config.
        </p>
        {publishState?.workflow ? (
          <p className="mono" data-testid="wj-published">
            {publishState.workflow.id} · version {publishState.workflow.version} · {publishState.workflow.status}
          </p>
        ) : (
          <p className="muted">Not published yet.</p>
        )}
        <div className="wj-toolbar">
          <button type="button" className="btn btn-primary" onClick={onPublishClick} disabled={busy || dirty}>
            Publish saved workflow
          </button>
          {dirty && <span className="muted">Replace or revert your edits first.</span>}
          <button type="button" className="btn" onClick={() => copyText(curl).then(() => flash("curl example copied."))}>
            Copy curl
          </button>
        </div>
        <pre className="wj-curl mono">{curl}</pre>
      </section>
    </section>
  );
}

export default ImportExportPanel;
