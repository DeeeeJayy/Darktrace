"""baseline: full DarkTrace schema (runs schema.sql)

Revision ID: 0001
Revises:
"""
from pathlib import Path
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

_DB_DIR = Path(__file__).resolve().parents[2]


def upgrade() -> None:
    # schema.sql is idempotent, so this is safe on a DB already initialised by db_utils.init_schema()
    op.get_bind().exec_driver_sql((_DB_DIR / "schema.sql").read_text())


def downgrade() -> None:
    op.get_bind().exec_driver_sql((_DB_DIR / "reset_dev.sql").read_text())
