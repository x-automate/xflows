from __future__ import annotations

from alembic import op

revision = "0003_knowledge_documents"
down_revision = "0002_event_keys"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        CREATE TABLE IF NOT EXISTS knowledge_documents (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            collection TEXT NOT NULL,
            name TEXT NOT NULL,
            content_type TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            chunk_count INTEGER NOT NULL,
            content TEXT NOT NULL,
            chunks JSONB NOT NULL DEFAULT '[]'::jsonb,
            created_at TIMESTAMPTZ NOT NULL
        )
        """
    )
    op.get_bind().exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS idx_knowledge_documents_project_collection "
        "ON knowledge_documents(project_id, collection)"
    )


def downgrade() -> None:
    op.get_bind().exec_driver_sql("DROP TABLE IF EXISTS knowledge_documents")
