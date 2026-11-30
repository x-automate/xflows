import { useEffect, useState } from "react";
import { Link, useNavigate, useOutletContext, useParams } from "react-router-dom";
import { getRun, startProjectRun, updateProject as updateProjectApi } from "../lib/api/workflowApi";
import RunOutputFile from "../features/workflow/components/RunOutputFile";
import { validateWorkflow } from "../features/workflow/hooks/useWorkflowValidation";
import {
  addProjectRun,
  getProject as getLocalProject,
  getProjectRuns,
  updateProjectRun,
} from "../lib/projectStore";

const DEFAULT_TICKET =
  "Customer ticket: I cannot access my account after resetting my password. Please help.";

function ProjectRun() {
  const { projectId, runId } = useParams();
  const { project } = useOutletContext();
  const navigate = useNavigate();
  const [ticket, setTicket] = useState(project.lastRun?.input || DEFAULT_TICKET);
  const [runRecord, setRunRecord] = useState(null);
  const [error, setError] = useState("");
  // XP-13: the outlet's project is the copy loaded when the project page
  // opened; the local store has every Flow / Import / Export save since.
  const latest = getLocalProject(projectId) || project;
  const graph = latest.graph || { nodes: [], edges: [] };
  const problems = graph.nodes?.length
    ? validateWorkflow(graph.nodes, graph.edges || []).errors
    : ["Add at least one node in Flow before starting a run."];

  useEffect(() => {
    if (!runId || runId === "new") {
      setRunRecord(null);
      return;
    }
    const local = getProjectRuns(projectId).find((item) => item.id === runId);
    if (local) {
      setRunRecord(local);
    }
    let active = true;
    const refresh = async () => {
      try {
        const run = await getRun(runId);
        if (!active) return;
        setRunRecord(run);
        updateProjectRun(projectId, run.id, run);
      } catch {
        // Local fallback handles pre-API runs.
      }
    };
    refresh();
    return () => {
      active = false;
    };
  }, [projectId, runId]);

  const onRun = async () => {
    if (problems.length) return;
    setError("");
    try {
      const runtimeConfig = latest.configs || {};
      const run = await startProjectRun(projectId, {
        input: ticket,
        workflow: {
          name: `${latest.name} Flow`,
          description: `Project workflow for ${latest.name}`,
          nodes: graph.nodes,
          edges: graph.edges || [],
        },
        metadata: { runtimeConfig },
      });
      addProjectRun(projectId, run);
      updateProjectApi(projectId, {
        lastRun: {
          input: run.input,
          status: run.status,
          startedAt: run.startedAt || new Date().toISOString(),
          runId: run.id,
        },
      }).catch(() => {
        // Local run history remains available if API patch fails.
      });
      navigate(`/project/${projectId}/run/${run.id}`);
    } catch (err) {
      setError(err.message || "Failed to start run.");
    }
  };

  return (
    <section className="panel project-panel">
      <h2>Test & Execute</h2>
      <p className="muted">
        Start the latest saved flow with a test input. This page tracks a single run while live
        view can observe the same run in parallel.
      </p>
      <label className="stack-field">
        Test input
        <textarea
          rows={8}
          value={ticket}
          onChange={(event) => setTicket(event.target.value)}
        />
      </label>
      <button type="button" className="btn btn-primary" onClick={onRun} disabled={problems.length > 0}>
        Run flow
      </button>
      {problems.length > 0 && (
        <ul className="error-text" aria-label="Validation problems">
          {problems.map((problem) => (
            <li key={problem}>{problem}</li>
          ))}
        </ul>
      )}
      {error && <p className="error-text">{error}</p>}
      {runRecord && (
        <div className="run-summary">
          <p className="mono">Run ID: {runRecord.id}</p>
          <p>Status: {runRecord.status}</p>
          {runRecord.error && <p className="error-text">{runRecord.error}</p>}
          <RunOutputFile output={runRecord.output} />
          <div className="inline-actions">
            <Link className="btn" to={`/project/${projectId}/view/${runRecord.id}`}>
              Open live view for this run
            </Link>
          </div>
        </div>
      )}
    </section>
  );
}

export default ProjectRun;
