import uuid

from fastapi import HTTPException
from sqlalchemy import and_
from sqlalchemy.orm import Session

from app.models import (
    AssignmentSubmission,
    Lesson,
    LessonAssignment,
    LessonProgress,
    Quiz,
    QuizAttempt,
)

PREVIOUS_STAGE = "Finish the previous lesson and pass its quiz and assignment if present"
COMPLETE_CURRENT = "Complete this lesson before opening its quiz or assignment"
SUBMIT_ASSIGNMENT = "Submit the lesson assignment before opening its quiz"
FINISH_ASSESSMENTS = "Pass the required quizzes and assignments before the final exam"


def lesson_order():
    return Lesson.position, Lesson.created_at, Lesson.id


def sequence_status(course_id: uuid.UUID, user_id: uuid.UUID, db: Session):
    passed_quiz = (
        db.query(QuizAttempt.id)
        .filter(QuizAttempt.quiz_id == Quiz.id, QuizAttempt.user_id == user_id, QuizAttempt.passed)
        .exists()
    )
    rows = (
        db.query(
            Lesson.id,
            LessonProgress.id.is_not(None),
            (Quiz.id.is_(None) | passed_quiz),
            (
                LessonAssignment.id.is_(None)
                | AssignmentSubmission.passed.is_(True)
                | and_(LessonAssignment.required.is_(False), AssignmentSubmission.id.is_not(None))
            ),
        )
        .outerjoin(
            LessonProgress,
            and_(LessonProgress.lesson_id == Lesson.id, LessonProgress.user_id == user_id),
        )
        .outerjoin(Quiz, Quiz.lesson_id == Lesson.id)
        .outerjoin(LessonAssignment, LessonAssignment.lesson_id == Lesson.id)
        .outerjoin(
            AssignmentSubmission,
            and_(
                AssignmentSubmission.assignment_id == LessonAssignment.id,
                AssignmentSubmission.user_id == user_id,
            ),
        )
        .filter(Lesson.course_id == course_id)
        .order_by(*lesson_order())
        .all()
    )
    accessible = set()
    sequence_open = True
    for lesson_id, completed, quiz_passed, assignment_passed in rows:
        if not sequence_open:
            break
        accessible.add(lesson_id)
        sequence_open = sequence_open and completed and quiz_passed and assignment_passed
    return accessible, bool(sequence_open)


def require_lesson_access(lesson: Lesson, user_id: uuid.UUID, db: Session) -> None:
    accessible, _ = sequence_status(lesson.course_id, user_id, db)
    if lesson.id not in accessible:
        raise HTTPException(status_code=409, detail=PREVIOUS_STAGE)


def require_completed_lesson(lesson: Lesson, user_id: uuid.UUID, db: Session) -> None:
    require_lesson_access(lesson, user_id, db)
    if not db.query(LessonProgress.id).filter_by(lesson_id=lesson.id, user_id=user_id).first():
        raise HTTPException(status_code=409, detail=COMPLETE_CURRENT)


def require_quiz_access(lesson: Lesson, user_id: uuid.UUID, db: Session) -> None:
    require_completed_lesson(lesson, user_id, db)
    assignment = db.query(LessonAssignment.id).filter_by(lesson_id=lesson.id).first()
    if (
        assignment
        and not db.query(AssignmentSubmission.id)
        .filter_by(assignment_id=assignment.id, user_id=user_id)
        .first()
    ):
        raise HTTPException(status_code=409, detail=SUBMIT_ASSIGNMENT)
