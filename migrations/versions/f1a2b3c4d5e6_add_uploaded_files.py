"""Add uploaded_files table for stateless/serverless image storage.

Revision ID: f1a2b3c4d5e6
Revises: e5a7c9b1f302
Create Date: 2026-11-30
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql as mysql_dialect


revision = "f1a2b3c4d5e6"
down_revision = "e5a7c9b1f302"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "uploaded_files",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("content_type", sa.String(length=100), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("data", sa.LargeBinary().with_variant(mysql_dialect.MEDIUMBLOB(), "mysql"), nullable=True),
        sa.Column("external_url", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("size_bytes >= 0", name="ck_uploaded_files_size_nonnegative"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_uploaded_files_filename", "uploaded_files", ["filename"], unique=True)


def downgrade():
    op.drop_index("ix_uploaded_files_filename", table_name="uploaded_files")
    op.drop_table("uploaded_files")
