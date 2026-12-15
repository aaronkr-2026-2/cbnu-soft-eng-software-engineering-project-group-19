"""Add required assignments and AI grading criteria to lesson assignments."""

import sqlalchemy as sa
from alembic import op

revision = "7c5e713b2a90"
down_revision = "5828ae36f902"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "lesson_assignments",
        sa.Column("required", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column("assignment_submissions", sa.Column("passed", sa.Boolean(), nullable=True))
    op.add_column("lesson_assignments", sa.Column("grading_criteria", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("lesson_assignments", "grading_criteria")
    op.drop_column("assignment_submissions", "passed")
    op.drop_column("lesson_assignments", "required")
