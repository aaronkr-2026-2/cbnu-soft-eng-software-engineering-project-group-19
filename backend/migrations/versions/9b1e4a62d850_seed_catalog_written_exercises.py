"""Add AI-graded written exercises to the built-in course catalog."""

from importlib import import_module
from uuid import NAMESPACE_URL, UUID, uuid5

import sqlalchemy as sa
from alembic import op

from migrations.academy_video_content import IT_COURSES, IT_HEADINGS
from migrations.catalog_written_exercises import IT_EXERCISES, language_exercise
from migrations.language_starters import LESSONS as LANGUAGE_UNITS, USAGE

revision = "9b1e4a62d850"
down_revision = "7c5e713b2a90"
branch_labels = None
depends_on = None

language_content_id = import_module(
    "migrations.versions.74ac7b2de641_language_starter_catalog"
).content_id

LESSONS = sa.table(
    "lessons",
    sa.column("id", sa.Uuid()),
    sa.column("course_id", sa.Uuid()),
    sa.column("position", sa.Integer()),
)

ASSIGNMENTS = sa.table(
    "lesson_assignments",
    sa.column("id", sa.Uuid()),
    sa.column("lesson_id", sa.Uuid()),
    sa.column("title", sa.String()),
    sa.column("instructions", sa.Text()),
    sa.column("grading_criteria", sa.Text()),
    sa.column("max_score", sa.Integer()),
    sa.column("required", sa.Boolean()),
)

TRANSLATIONS = sa.table(
    "assignment_translations",
    sa.column("id", sa.Uuid()),
    sa.column("assignment_id", sa.Uuid()),
    sa.column("language", sa.String()),
    sa.column("title", sa.String()),
    sa.column("instructions", sa.Text()),
)


def seed_written_exercises(connection):
    language_lessons = {
        language_content_id(language_content_id(source, target), "lesson", unit): (
            source,
            *language_exercise(unit, target),
        )
        for source, targets in USAGE.items()
        for target in targets
        for unit in range(len(LANGUAGE_UNITS))
    }
    it_editions = {
        UUID(course_id): (locale, subject)
        for locale, subjects in IT_COURSES.items()
        for subject, course_id in subjects.items()
    }
    rows = (
        connection.execute(
            sa.select(LESSONS)
            .where(sa.or_(LESSONS.c.id.in_(language_lessons), LESSONS.c.course_id.in_(it_editions)))
            .order_by(LESSONS.c.course_id, LESSONS.c.position)
        )
        .mappings()
        .all()
    )
    assigned_ids = set(connection.execute(sa.select(ASSIGNMENTS.c.lesson_id)).scalars())
    position_counts = {}
    for lesson in rows:
        key = (lesson["course_id"], lesson["position"])
        position_counts[key] = position_counts.get(key, 0) + 1

    for lesson in rows:
        lesson_id = lesson["id"]
        if lesson_id in assigned_ids:
            continue
        if lesson_id in language_lessons:
            locale, localized, criteria = language_lessons[lesson_id]
        else:
            locale, subject = it_editions[lesson["course_id"]]
            position = lesson["position"]
            if not 1 <= position <= len(IT_EXERCISES[subject]):
                continue
            if position_counts[(lesson["course_id"], position)] > 1:
                continue
            prompts, criteria = IT_EXERCISES[subject][position - 1]
            localized = {
                language: (IT_HEADINGS[subject][language][position - 1], prompt)
                for language, prompt in prompts.items()
            }

        assignment_id = uuid5(NAMESPACE_URL, f"scholward-catalog-written-exercise:{lesson_id}")
        title, instructions = localized[locale]
        connection.execute(
            ASSIGNMENTS.insert().values(
                id=assignment_id,
                lesson_id=lesson_id,
                title=title,
                instructions=instructions,
                grading_criteria=criteria,
                max_score=100,
                required=True,
            )
        )
        connection.execute(
            TRANSLATIONS.insert(),
            [
                {
                    "id": uuid5(NAMESPACE_URL, f"{assignment_id}:{language}"),
                    "assignment_id": assignment_id,
                    "language": language,
                    "title": title,
                    "instructions": instructions,
                }
                for language, (title, instructions) in localized.items()
                if language != locale
            ],
        )


def upgrade():
    seed_written_exercises(op.get_bind())


def downgrade():
    # Retain published work and learner submissions.
    pass
