"""add workspaces, workspace_members, project_drafts, and project workspace scoping

Revision ID: 9b3e4f21a105
Revises: dc19e11ecd80
Create Date: 2026-12-11 19:45:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '9b3e4f21a105'
down_revision: Union[str, Sequence[str], None] = 'dc19e11ecd80'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create workspaces, workspace_members, and project_drafts tables and add nullable scoping columns to projects."""
    op.create_table(
        'workspaces',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('owner_user_id', sa.String(length=36), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['owner_user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_workspaces_owner_user_id'), 'workspaces', ['owner_user_id'], unique=False)

    op.create_table(
        'workspace_members',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('workspace_id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('role', sa.String(length=50), nullable=False),
        sa.Column('permissions_json', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('workspace_id', 'user_id', name='uq_workspace_member_ws_user'),
    )
    op.create_index(op.f('ix_workspace_members_user_id'), 'workspace_members', ['user_id'], unique=False)
    op.create_index(op.f('ix_workspace_members_workspace_id'), 'workspace_members', ['workspace_id'], unique=False)

    op.add_column('projects', sa.Column('workspace_id', sa.String(length=36), nullable=True))
    op.add_column('projects', sa.Column('created_by', sa.String(length=36), nullable=True))
    op.create_index(op.f('ix_projects_workspace_id'), 'projects', ['workspace_id'], unique=False)
    op.create_index(op.f('ix_projects_created_by'), 'projects', ['created_by'], unique=False)
    op.create_foreign_key('fk_projects_workspace_id', 'projects', 'workspaces', ['workspace_id'], ['id'], ondelete='SET NULL')
    op.create_foreign_key('fk_projects_created_by', 'projects', 'users', ['created_by'], ['id'], ondelete='SET NULL')

    op.create_table(
        'project_drafts',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('user_id', sa.String(length=36), nullable=False),
        sa.Column('workspace_id', sa.String(length=36), nullable=False),
        sa.Column('conversation_id', sa.String(length=64), nullable=False),
        sa.Column('status', sa.String(length=40), nullable=False),
        sa.Column('draft_version', sa.Integer(), nullable=False),
        sa.Column('fields_json', sa.Text(), nullable=False),
        sa.Column('missing_fields_json', sa.Text(), nullable=False),
        sa.Column('validation_errors_json', sa.Text(), nullable=False),
        sa.Column('warnings_json', sa.Text(), nullable=False),
        sa.Column('corrections_json', sa.Text(), nullable=False),
        sa.Column('confirmation_required', sa.Boolean(), nullable=False),
        sa.Column('confirmed_version', sa.Integer(), nullable=True),
        sa.Column('idempotency_key', sa.String(length=128), nullable=True),
        sa.Column('created_project_id', sa.String(length=36), nullable=True),
        sa.Column('created_project_snapshot_json', sa.Text(), nullable=True),
        sa.Column('last_error', sa.Text(), nullable=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['created_project_id'], ['projects.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_project_drafts_conversation_id'), 'project_drafts', ['conversation_id'], unique=False)
    op.create_index(op.f('ix_project_drafts_idempotency_key'), 'project_drafts', ['idempotency_key'], unique=False)
    op.create_index(op.f('ix_project_drafts_status'), 'project_drafts', ['status'], unique=False)
    op.create_index(op.f('ix_project_drafts_user_id'), 'project_drafts', ['user_id'], unique=False)
    op.create_index(op.f('ix_project_drafts_workspace_id'), 'project_drafts', ['workspace_id'], unique=False)


def downgrade() -> None:
    """Revert Phase 3 workspace and project_drafts schema changes."""
    op.drop_index(op.f('ix_project_drafts_workspace_id'), table_name='project_drafts')
    op.drop_index(op.f('ix_project_drafts_user_id'), table_name='project_drafts')
    op.drop_index(op.f('ix_project_drafts_status'), table_name='project_drafts')
    op.drop_index(op.f('ix_project_drafts_idempotency_key'), table_name='project_drafts')
    op.drop_index(op.f('ix_project_drafts_conversation_id'), table_name='project_drafts')
    op.drop_table('project_drafts')

    op.drop_constraint('fk_projects_created_by', 'projects', type_='foreignkey')
    op.drop_constraint('fk_projects_workspace_id', 'projects', type_='foreignkey')
    op.drop_index(op.f('ix_projects_created_by'), table_name='projects')
    op.drop_index(op.f('ix_projects_workspace_id'), table_name='projects')
    op.drop_column('projects', 'created_by')
    op.drop_column('projects', 'workspace_id')

    op.drop_index(op.f('ix_workspace_members_workspace_id'), table_name='workspace_members')
    op.drop_index(op.f('ix_workspace_members_user_id'), table_name='workspace_members')
    op.drop_table('workspace_members')

    op.drop_index(op.f('ix_workspaces_owner_user_id'), table_name='workspaces')
    op.drop_table('workspaces')
