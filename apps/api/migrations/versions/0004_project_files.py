from __future__ import annotations

from alembic import op

revision = "0004_project_files"
down_revision = "0003_knowledge_documents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        CREATE TABLE IF NOT EXISTS project_files (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            run_id TEXT NULL,
            kind TEXT NOT NULL,
            name TEXT NOT NULL,
            content_type TEXT NOT NULL,
            size_bytes BIGINT NOT NULL,
            sha256 TEXT NOT NULL,
            content BYTEA NOT NULL,
            created_at TIMESTAMPTZ NOT NULL
        )
        """
    )
    op.get_bind().exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS idx_project_files_project_kind "
        "ON project_files(project_id, kind, created_at DESC)"
    )


def downgrade() -> None:
    op.get_bind().exec_driver_sql("DROP TABLE IF EXISTS project_files")
