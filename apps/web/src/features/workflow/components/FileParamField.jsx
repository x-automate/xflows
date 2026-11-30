import { useState } from "react";
import { useParams } from "react-router-dom";
import { uploadProjectFile } from "../../../lib/api/workflowApi";
import { clearedFilePatch, fileMatchesAccept, selectedFilePatch } from "./fileParam";

function errorMessage(error) {
  try {
    return JSON.parse(error.message).detail || error.message;
  } catch {
    return error.message || String(error);
  }
}

/** Select a file for a node: uploads it to the project and stores a reference. */
function FileParamField({ param, values, onChange }) {
  const { projectId } = useParams();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const selectedId = values[param.name];
  const selectedName = param.nameParam ? values[param.nameParam] : "";

  if (!projectId) {
    return <div className="wf-field-help">Open this flow from a project to select a file.</div>;
  }

  const onSelect = async (event) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    if (!fileMatchesAccept(file.name, param.accept)) {
      setError(`${file.name} is not a ${param.accept} file.`);
      return;
    }
    setBusy(true);
    setError("");
    try {
      const record = await uploadProjectFile(projectId, file, param.kind || "file");
      onChange(selectedFilePatch(param, record));
    } catch (uploadError) {
      setError(`Upload failed: ${errorMessage(uploadError)}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <input type="file" accept={param.accept || ""} disabled={busy} onChange={onSelect} />
      {busy && <div className="wf-field-help">Uploading…</div>}
      {!busy && Boolean(selectedId) && (
        <div className="wf-field-help">
          Selected: {selectedName || selectedId}{" "}
          <button type="button" className="btn-link" onClick={() => onChange(clearedFilePatch(param))}>
            Remove
          </button>
        </div>
      )}
      {error && <div className="error-text">{error}</div>}
    </>
  );
}

export default FileParamField;
