import { useCallback, useEffect, useState } from "react";
import { deleteProjectFile, listProjectFiles, projectFileHref } from "../../lib/api/workflowApi";
import { formatBytes } from "./knowledgeFiles";

/** Templates selected on nodes and documents runs produced, which stay until deleted. */
function ProjectFiles({ projectId }) {
  const [files, setFiles] = useState([]);
  const [problem, setProblem] = useState("");

  const refresh = useCallback(async () => {
    try {
      setFiles(await listProjectFiles(projectId));
    } catch (error) {
      setProblem(`Could not load files: ${error.message}`);
    }
  }, [projectId]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const onDelete = async (file) => {
    if (!window.confirm(`Delete ${file.name}? A node or link that uses it will stop working.`)) return;
    try {
      await deleteProjectFile(projectId, file.id);
    } catch (error) {
      setProblem(`${file.name}: ${error.message}`);
    }
    refresh();
  };

  return (
    <>
      <h3 style={{ marginTop: 28 }}>Files</h3>
      <p className="muted">Templates selected on nodes, and documents your runs produced.</p>
      {problem && <p className="error-text">{problem}</p>}
      <div className="table-wrap">
        <table className="data-table">
          <thead>
            <tr>
              <th>Name</th>
              <th>Kind</th>
              <th>Size</th>
              <th>Added</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {files.length === 0 && (
              <tr>
                <td colSpan={5} className="muted">
                  No files yet.
                </td>
              </tr>
            )}
            {files.map((file) => (
              <tr key={file.id}>
                <td>
                  <a href={projectFileHref(file.url)} download={file.name}>
                    {file.name}
                  </a>
                </td>
                <td>{file.kind}</td>
                <td>{formatBytes(file.sizeBytes)}</td>
                <td>{new Date(file.createdAt).toLocaleString()}</td>
                <td>
                  <button type="button" className="btn-link" onClick={() => onDelete(file)}>
                    Delete
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

export default ProjectFiles;
