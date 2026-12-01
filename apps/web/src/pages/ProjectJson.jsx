import { useEffect, useState } from "react";
import { useOutletContext, useParams } from "react-router-dom";
import ImportExportPanel from "../features/workflow-json/ImportExportPanel";
import { publishedWorkflowId } from "../features/workflow-json/workflowDocument";
import {
  API_BASE_URL,
  getWorkflow,
  publishProject,
  updateProject as updateProjectApi,
} from "../lib/api/workflowApi";
import { getProject as getLocalProject, updateProject } from "../lib/projectStore";

function apiErrorMessage(error) {
  try {
    return JSON.parse(error.message).detail || error.message;
  } catch {
    return error.message || String(error);
  }
}

function ProjectJson() {
  const { projectId } = useParams();
  const { project: remoteProject } = useOutletContext();
  // The local store is the editor's source of truth (it is written on every
  // canvas change and synced to the API), so start from it.
  const [project, setProject] = useState(() => getLocalProject(projectId) || remoteProject);
  const [published, setPublished] = useState(null);

  useEffect(() => {
    let active = true;
    getWorkflow(publishedWorkflowId(projectId))
      .then((workflow) => {
        if (active && workflow) setPublished({ workflow, invokePath: `/workflows/${workflow.id}/runs` });
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [projectId]);

  const onReplace = async (updates) => {
    const saved = updateProject(projectId, updates) || { ...project, ...updates };
    setProject(saved);
    try {
      await updateProjectApi(projectId, updates);
      return { localOnly: false };
    } catch {
      return { localOnly: true };
    }
  };

  const onPublish = async () => {
    try {
      // Publish what this tab shows: push the saved graph first in case the
      // editor's debounced sync has not reached the API yet.
      await updateProjectApi(projectId, { graph: project.graph || { nodes: [], edges: [] } });
      const result = await publishProject(projectId);
      setPublished(result);
      return result;
    } catch (error) {
      throw new Error(apiErrorMessage(error));
    }
  };

  return (
    <ImportExportPanel
      project={project}
      onReplace={onReplace}
      onPublish={onPublish}
      published={published}
      apiBaseUrl={API_BASE_URL}
    />
  );
}

export default ProjectJson;
