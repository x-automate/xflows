import { useCallback, useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import "../features/workflow-json/workflow-json.css";
import {
  COLLECTION_PATTERN,
  KNOWLEDGE_ACCEPT,
  checkKnowledgeFile,
  contentTypeFor,
  formatBytes,
  isBinaryDocument,
} from "../features/knowledge/knowledgeFiles";
import ProjectFiles from "../features/knowledge/ProjectFiles";
import {
  deleteKnowledge,
  listKnowledge,
  searchKnowledge,
  uploadKnowledge,
  uploadKnowledgeFile,
} from "../lib/api/workflowApi";

function apiErrorMessage(error) {
  try {
    return JSON.parse(error.message).detail || error.message;
  } catch {
    return error.message || String(error);
  }
}

/** The Knowledge tab (XP-6): documents a Knowledge Base node retrieves from. */
function ProjectKnowledge() {
  const { projectId } = useParams();
  const [documents, setDocuments] = useState([]);
  const [collection, setCollection] = useState("default");
  const [problems, setProblems] = useState([]);
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const [query, setQuery] = useState("");
  const [results, setResults] = useState(null);
  const fileInput = useRef(null);

  const refresh = useCallback(async () => {
    try {
      setDocuments(await listKnowledge(projectId));
    } catch (error) {
      setProblems([`Could not load documents: ${apiErrorMessage(error)}`]);
    }
  }, [projectId]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const collectionValid = COLLECTION_PATTERN.test(collection);

  const onFiles = async (event) => {
    const files = Array.from(event.target.files || []);
    event.target.value = "";
    if (!files.length) return;
    setBusy(true);
    const errors = [];
    let uploaded = 0;
    for (const file of files) {
      const check = checkKnowledgeFile(file);
      if (!check.ok) {
        errors.push(check.reason);
        continue;
      }
      try {
        if (isBinaryDocument(file.name)) {
          // Sent as bytes; the API reads the text out of the PDF, DOCX or PPTX.
          await uploadKnowledgeFile(projectId, file, collection);
        } else {
          await uploadKnowledge(projectId, {
            name: file.name,
            collection,
            content: await file.text(),
            contentType: contentTypeFor(file.name),
          });
        }
        uploaded += 1;
      } catch (error) {
        errors.push(`${file.name}: ${apiErrorMessage(error)}`);
      }
    }
    setProblems(errors);
    setStatus(uploaded ? `Uploaded ${uploaded} document${uploaded === 1 ? "" : "s"} to "${collection}".` : "");
    setBusy(false);
    refresh();
  };

  const onDelete = async (doc) => {
    if (!window.confirm(`Delete ${doc.name} from "${doc.collection}"?`)) return;
    try {
      await deleteKnowledge(projectId, doc.id);
      setStatus(`Deleted ${doc.name}.`);
    } catch (error) {
      setProblems([`${doc.name}: ${apiErrorMessage(error)}`]);
    }
    refresh();
  };

  const onSearch = async (event) => {
    event.preventDefault();
    if (!query.trim()) return;
    try {
      setResults(await searchKnowledge(projectId, { query, collection, topK: 4 }));
    } catch (error) {
      setProblems([`Search failed: ${apiErrorMessage(error)}`]);
    }
  };

  return (
    <section className="panel project-panel wj-panel">
      <h2>Knowledge</h2>
      <p className="muted">
        Documents a <strong>Knowledge Base</strong> node retrieves passages from: PDF, Word, PowerPoint and text
        files. Text is read out when you upload; scanned PDFs without selectable text are refused. Put each
        persona's documents in a collection and set the same collection on the node.
      </p>

      <div className="kb-drop">
        <label>
          Collection
          <input
            type="text"
            value={collection}
            onChange={(event) => setCollection(event.target.value)}
            aria-invalid={!collectionValid}
          />
        </label>
        <button
          type="button"
          className="btn btn-primary"
          disabled={busy || !collectionValid}
          onClick={() => fileInput.current?.click()}
        >
          {busy ? "Uploading…" : "Upload files"}
        </button>
        <input ref={fileInput} type="file" multiple hidden accept={KNOWLEDGE_ACCEPT} onChange={onFiles} />
        <span className="muted">PDF, DOCX, PPTX up to 20 MB; .txt .md .csv .json up to 2 MB</span>
      </div>
      {!collectionValid && <p className="error-text">Collection names use letters, numbers, dot, dash and underscore.</p>}
      {status && <p className="success-text">{status}</p>}
      {problems.map((problem) => (
        <p key={problem} className="error-text">
          {problem}
        </p>
      ))}

      <div className="table-wrap">
        <table className="data-table">
          <thead>
            <tr>
              <th>Name</th>
              <th>Collection</th>
              <th>Size</th>
              <th>Passages</th>
              <th>Added</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {documents.length === 0 && (
              <tr>
                <td colSpan={6} className="muted">
                  No documents yet.
                </td>
              </tr>
            )}
            {documents.map((doc) => (
              <tr key={doc.id}>
                <td>{doc.name}</td>
                <td className="mono">{doc.collection}</td>
                <td>{formatBytes(doc.sizeBytes)}</td>
                <td>{doc.chunkCount}</td>
                <td>{new Date(doc.createdAt).toLocaleString()}</td>
                <td>
                  <button type="button" className="btn-link" onClick={() => onDelete(doc)}>
                    Delete
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <form className="kb-drop" onSubmit={onSearch} style={{ marginTop: 20 }}>
        <label style={{ flex: 1 }}>
          Try a search in “{collection}”
          <input type="text" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Which corridor had the most incidents?" />
        </label>
        <button type="submit" className="btn">
          Search
        </button>
      </form>
      {results && results.length === 0 && <p className="muted">No passages matched.</p>}
      {results && results.length > 0 && (
        <ol className="kb-results">
          {results.map((result) => (
            <li key={`${result.docId}-${result.chunkIndex}`}>
              <small>
                {result.docName} · passage {result.chunkIndex + 1} · score {result.score}
              </small>
              {result.text}
            </li>
          ))}
        </ol>
      )}

      <ProjectFiles projectId={projectId} />
    </section>
  );
}

export default ProjectKnowledge;
