"""Initial schema: skills, immutable versions, content-addressed blobs.

Generated with ``alembic revision --autogenerate`` from ``skills_catalog.models``,
which remains the single definition of the schema. ``tests/test_migrations.py``
asserts the two have not drifted apart.

Revision ID: 0001
Revises: 
Create Date: 2026-11-30 20:17:51.980248
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '0001'
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('blobs',
    sa.Column('sha256', sa.String(length=64), nullable=False),
    sa.Column('size', sa.Integer(), nullable=False),
    sa.Column('data', sa.LargeBinary(), nullable=False),
    sa.PrimaryKeyConstraint('sha256')
    )
    op.create_table('skills',
    sa.Column('name', sa.String(length=128), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('name')
    )
    op.create_table('skill_versions',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('skill_name', sa.String(length=128), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('description', sa.Text(), nullable=False),
    sa.Column('body', sa.Text(), nullable=False),
    sa.Column('content_digest', sa.String(length=64), nullable=False),
    sa.Column('published_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['skill_name'], ['skills.name'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('skill_name', 'version', name='uq_skill_versions_name_version')
    )
    with op.batch_alter_table('skill_versions', schema=None) as batch_op:
        batch_op.create_index('ix_skill_versions_digest', ['content_digest'], unique=False)
        batch_op.create_index('ix_skill_versions_name_version', ['skill_name', 'version'], unique=False)

    op.create_table('version_files',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('version_id', sa.Integer(), nullable=False),
    sa.Column('path', sa.String(length=512), nullable=False),
    sa.Column('blob_sha256', sa.String(length=64), nullable=False),
    sa.ForeignKeyConstraint(['blob_sha256'], ['blobs.sha256'], name='fk_version_files_blob'),
    sa.ForeignKeyConstraint(['version_id'], ['skill_versions.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('version_id', 'path', name='uq_version_files_version_path')
    )


def downgrade() -> None:
    op.drop_table('version_files')
    with op.batch_alter_table('skill_versions', schema=None) as batch_op:
        batch_op.drop_index('ix_skill_versions_name_version')
        batch_op.drop_index('ix_skill_versions_digest')

    op.drop_table('skill_versions')
    op.drop_table('skills')
    op.drop_table('blobs')
