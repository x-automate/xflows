import { formatBytes } from "../../knowledge/knowledgeFiles";
import { projectFileHref } from "../../../lib/api/workflowApi";
import { isViewableHtml, outputDocument } from "../runOutput";

/** A download link for a file a run produced, with anything the fill left behind. */
function RunOutputFile({ output }) {
  const document = outputDocument(output);
  if (!document) return null;
  return (
    <div className="wf-output-file">
      {document.url && isViewableHtml(document) && (
        <a className="btn" href={projectFileHref(document.url)} target="_blank" rel="noreferrer">
          View {document.fileName}
        </a>
      )}
      {document.url && (
        <a className="btn btn-primary" href={projectFileHref(document.url)} download={document.fileName}>
          Download {document.fileName}
        </a>
      )}
      <div className="wf-field-help">
        {[
          document.slideCount ? `${document.slideCount} slide${document.slideCount === 1 ? "" : "s"}` : null,
          document.sizeBytes ? formatBytes(document.sizeBytes) : null,
        ]
          .filter(Boolean)
          .join(" · ")}
      </div>
      {document.warnings.map((warning) => (
        <div key={warning} className="error-text">
          {warning}
        </div>
      ))}
    </div>
  );
}

export default RunOutputFile;
