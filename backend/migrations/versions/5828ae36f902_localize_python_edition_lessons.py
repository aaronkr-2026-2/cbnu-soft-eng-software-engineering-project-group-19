"""Fill missing translations between the bundled Python course editions."""

from uuid import NAMESPACE_URL, UUID, uuid5

import sqlalchemy as sa
from alembic import op

from migrations.academy_video_content import IT_COURSES

revision = "5828ae36f902"
down_revision = "7ef3c30bb1ee"
branch_labels = None
depends_on = None

LESSONS = sa.table(
    "lessons",
    sa.column("id", sa.Uuid()),
    sa.column("course_id", sa.Uuid()),
    sa.column("position", sa.Integer()),
    sa.column("title", sa.String()),
    sa.column("content", sa.Text()),
)
TRANSLATIONS = sa.table(
    "lesson_translations",
    sa.column("id", sa.Uuid()),
    sa.column("lesson_id", sa.Uuid()),
    sa.column("language", sa.String()),
    sa.column("title", sa.String()),
    sa.column("content", sa.Text()),
)


def localized_rows(connection):
    editions = {UUID(subjects["python"]): language for language, subjects in IT_COURSES.items()}
    rows = connection.execute(
        sa.select(LESSONS).where(
            LESSONS.c.course_id.in_(editions), LESSONS.c.position.between(1, 3)
        )
    ).mappings()
    lessons = {}
    for row in rows:
        key = (editions[row["course_id"]], row["position"])
        # A position that has been reused cannot identify a counterpart reliably.
        lessons[key] = None if key in lessons else row
    for (source, position), original in lessons.items():
        if original is None:
            continue
        for language in editions.values():
            counterpart = lessons.get((language, position))
            if language == source or counterpart is None:
                continue
            yield dict(
                id=uuid5(
                    NAMESPACE_URL, f"scholward-python-translation:{original['id']}:{language}"
                ),
                lesson_id=original["id"],
                language=language,
                title=counterpart["title"],
                content=counterpart["content"],
            )


def upgrade():
    connection = op.get_bind()
    for row in localized_rows(connection):
        existing = sa.select(TRANSLATIONS.c.id).where(
            TRANSLATIONS.c.lesson_id == row["lesson_id"],
            TRANSLATIONS.c.language == row["language"],
        )
        if connection.scalar(existing) is None:
            connection.execute(TRANSLATIONS.insert().values(**row))


def downgrade():
    connection = op.get_bind()
    for row in localized_rows(connection):
        connection.execute(
            TRANSLATIONS.delete().where(
                TRANSLATIONS.c.id == row["id"],
                TRANSLATIONS.c.title == row["title"],
                TRANSLATIONS.c.content == row["content"],
            )
        )
