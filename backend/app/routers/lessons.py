import uuid
import logging
import html
import mimetypes
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import SpooledTemporaryFile
from time import monotonic
from typing import Literal

import jwt
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, Response
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.dependencies import get_current_user, require_author
from app.core.ai import AIConfigurationError, AIProviderError, generate_lesson_banner
from app.core.localization import TRANSLATION_LIST_BUDGET_SECONDS, get_lesson_translation
from app.core.lesson_storage import (
    RESOURCE_CHUNK_BYTES,
    delete_resources,
    legacy_resource_path,
    read_image_resource,
    replace_image_resource,
    resource_response,
    save_resource,
)
from app.core.schemes.lesson import (
    LessonCreate,
    LessonMaterialResponse,
    LessonResponse,
    LessonUpdate,
)
from app.core.security import (
    ALGORITHM,
    SECRET_KEY,
    create_lesson_banner_token,
    create_lesson_material_token,
    create_lesson_resource_token,
)
from app.core.learning_sequence import lesson_order, require_lesson_access, sequence_status
from app.database import get_db
from app.models import (
    Course,
    CourseModule,
    CourseTranslation,
    Enrollment,
    Lesson,
    LessonMaterial,
    LessonTranslation,
    User,
    VideoWatchProgress,
)

router = APIRouter(prefix="/courses/{course_id}/lessons", tags=["Lessons"])
BANNER_DIR = Path(__file__).resolve().parents[2] / "storage" / "lesson-banners"
logger = logging.getLogger(__name__)
MAX_RESOURCE_BYTES = 150 * 1024 * 1024
MAX_BANNER_BYTES = 8 * 1024 * 1024
RESOURCE_TYPES = {
    "application/pdf": ("pdf", ".pdf"),
    "video/mp4": ("video", ".mp4"),
    "video/webm": ("video", ".webm"),
    "audio/mpeg": ("audio", ".mp3"),
    "audio/mp4": ("audio", ".m4a"),
    "audio/wav": ("audio", ".wav"),
    "audio/ogg": ("audio", ".ogg"),
    "audio/webm": ("audio", ".webm"),
}


def has_expected_signature(content_type: str, header: bytes) -> bool:
    if content_type == "application/pdf":
        return header.startswith(b"%PDF-")
    if content_type in {"video/mp4", "audio/mp4"}:
        return len(header) >= 12 and header[4:8] == b"ftyp"
    if content_type in {"video/webm", "audio/webm"}:
        return header.startswith(b"\x1aE\xdf\xa3")
    if content_type == "audio/mpeg":
        return header.startswith(b"ID3") or (
            len(header) > 1 and header[0] == 0xFF and header[1] & 0xE0 == 0xE0
        )
    if content_type == "audio/wav":
        return len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WAVE"
    if content_type == "audio/ogg":
        return header.startswith(b"OggS")
    return False


@asynccontextmanager
async def stage_resource(request: Request, content_type: str):
    content_length = request.headers.get("content-length")
    if content_length and content_length.isdigit() and int(content_length) > MAX_RESOURCE_BYTES:
        raise HTTPException(status_code=413, detail="Resource must be 150 MB or smaller")
    with SpooledTemporaryFile(max_size=RESOURCE_CHUNK_BYTES, mode="w+b") as file:
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_RESOURCE_BYTES:
                raise HTTPException(status_code=413, detail="Resource must be 150 MB or smaller")
            file.write(chunk)
        file.seek(0)
        if not has_expected_signature(content_type, file.read(32)):
            raise HTTPException(
                status_code=415, detail="The uploaded file does not match its selected type"
            )
        file.seek(0)
        yield file, size


def get_owned_course(
    course_id: uuid.UUID, user_id: uuid.UUID, db: Session, *, for_update: bool = False
) -> Course:
    query = db.query(Course).filter(Course.id == course_id, Course.owner_id == user_id)
    course = (query.with_for_update() if for_update else query).first()
    if course is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Course not found",
        )
    return course


def get_readable_course(course_id: uuid.UUID, user: User, db: Session) -> Course:
    course = db.query(Course).filter(Course.id == course_id).first()
    if course is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found")
    if course.owner_id == user.id:
        return course
    if not course.is_published:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found")
    enrollment = (
        db.query(Enrollment.id)
        .filter(
            Enrollment.course_id == course.id,
            Enrollment.user_id == user.id,
        )
        .first()
    )
    if enrollment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found")
    return course


def to_response(
    lesson: Lesson,
    course: Course | None = None,
    translation: LessonTranslation | None = None,
    *,
    user_id: uuid.UUID,
) -> LessonResponse:
    resource_url = None
    if lesson.resource_key:
        token = create_lesson_resource_token(
            str(lesson.course_id), str(lesson.id), lesson.resource_key, user_id=str(user_id)
        )
        resource_url = f"/courses/{lesson.course_id}/lessons/{lesson.id}/resource?token={token}"
    banner_url = None
    if lesson.banner_key:
        banner_url = f"/courses/{lesson.course_id}/lessons/{lesson.id}/banner?v={lesson.banner_key}"
        if translation:
            banner_url += f"&language={translation.language}"
        if course and not course.is_published:
            banner_url += f"&token={create_lesson_banner_token(str(lesson.course_id), str(lesson.id), lesson.banner_key)}"
    return LessonResponse(
        id=str(lesson.id),
        course_id=str(lesson.course_id),
        title=translation.title if translation else lesson.title,
        content=translation.content if translation else lesson.content,
        resource_type=lesson.resource_type,
        resource_url=resource_url,
        resource_mime_type=lesson.resource_mime_type,
        external_video_url=lesson.external_video_url,
        banner_url=banner_url,
        content_language=translation.language
        if translation
        else (course.language if course else "uz"),
        translated=translation is not None,
        position=lesson.position,
        module_id=str(lesson.module_id) if lesson.module_id else None,
        materials=[
            LessonMaterialResponse(
                id=str(material.id),
                title=material.title,
                resource_type=material.resource_type,
                resource_url=(
                    f"/courses/{lesson.course_id}/lessons/{lesson.id}/materials/{material.id}/file?token="
                    f"{create_lesson_material_token(str(lesson.course_id), str(lesson.id), str(material.id), material.resource_key, user_id=str(user_id))}"
                ),
                resource_mime_type=material.resource_mime_type,
                position=material.position,
            )
            for material in lesson.materials
        ],
    )


def store_lesson_banner(lesson: Lesson, image_bytes: bytes, db: Session) -> None:
    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        extension = "png"
    elif image_bytes.lstrip().startswith(b"<svg") or b"<svg " in image_bytes[:256]:
        extension = "svg"
    else:
        raise ValueError("Generated lesson banner is not a supported image")
    try:
        save_lesson_banner(lesson, image_bytes, extension, db)
    except HTTPException as exc:
        if exc.status_code != 413:
            raise
        db.rollback()
        save_lesson_banner(lesson, b"", "svg", db)


def save_lesson_banner(lesson: Lesson, image: bytes, extension: str, db: Session) -> None:
    db.refresh(lesson, with_for_update=True)
    old_key = lesson.banner_key
    key = f"{uuid.uuid4().hex}.{extension}"
    if extension == "svg":
        # The topic illustration can be rendered from the lesson when requested.
        if old_key:
            delete_resources(db, [old_key])
    else:
        replace_image_resource(db, key, image, old_key)
    lesson.banner_key = key
    db.commit()
    db.refresh(lesson)
    if old_key:
        (BANNER_DIR / Path(old_key).name).unlink(missing_ok=True)


def render_lesson_topic_banner(
    course: Course,
    lesson: Lesson,
    translation: LessonTranslation | None = None,
    course_translation: CourseTranslation | None = None,
) -> bytes:
    topic = f"{course.title} {lesson.title} {lesson.content[:600]}".lower()
    title = html.escape((translation.title if translation else lesson.title)[:55])
    heading = course.title if not translation else ""
    category = course.category if not translation else ""
    if course_translation:
        heading = course_translation.title
        category = course_translation.category
    course_title = html.escape(heading[:42])
    digest = uuid.uuid5(uuid.NAMESPACE_URL, f"{course.id}:{lesson.id}:{lesson.title}").int
    hue = digest % 360
    if "python" in topic or "for sikli" in topic or "python" in lesson.title.lower():
        art = '<path d="M926 130h69a31 31 0 0 1 31 31v42h-83a28 28 0 0 0-28 28v-70a31 31 0 0 1 31-31Z" fill="#d7f36a"/><circle cx="973" cy="157" r="5" fill="#173b35"/><path d="M1000 357h-69a31 31 0 0 1-31-31v-42h83a28 28 0 0 0 28-28v70a31 31 0 0 1-31 31Z" fill="#69d8bf"/><circle cx="953" cy="330" r="5" fill="#173b35"/><path d="M985 205v77" stroke="#fff" stroke-width="5" stroke-dasharray="7 8" opacity=".65"/>'
    elif "api" in topic or "http" in topic or "fastapi" in topic:
        art = '<rect x="888" y="137" width="126" height="60" rx="14" fill="#effaff"/><rect x="888" y="220" width="126" height="60" rx="14" fill="#a8e4f7"/><rect x="888" y="303" width="126" height="60" rx="14" fill="#55bddb"/><path d="M914 167h73m-73 83h73m-73 83h73" stroke="#15536e" stroke-width="7" stroke-linecap="round"/><path d="M1026 167h25v166h-25" fill="none" stroke="#d7f36a" stroke-width="6"/>'
    elif "git" in topic or "linux" in topic or "terminal" in topic or "devops" in topic:
        art = '<rect x="878" y="143" width="174" height="96" rx="17" fill="#171323" stroke="#e6d7ff" stroke-width="4"/><path d="m902 177 16 15-16 15m32 0h34" fill="none" stroke="#d7f36a" stroke-width="7" stroke-linecap="round" stroke-linejoin="round"/><path d="M963 249v51m0 0h-66v30m66-30h68v30" fill="none" stroke="#fff" stroke-width="6" stroke-linecap="round"/><circle cx="897" cy="340" r="16" fill="#ffb88d"/><circle cx="1031" cy="340" r="16" fill="#8fe3ca"/>'
    else:
        art = '<rect x="882" y="145" width="155" height="198" rx="19" fill="#fff" fill-opacity=".92"/><path d="M912 190h95m-95 35h95m-95 35h68m-68 35h78" stroke="#587066" stroke-width="9" stroke-linecap="round"/><path d="m967 101 12 25 28 4-20 19 5 28-25-13-25 13 5-28-20-19 28-4Z" fill="#d7f36a"/>'
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 480" role="img" aria-label="{title}"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop stop-color="hsl({hue} 42% 18%)"/><stop offset="1" stop-color="hsl({(hue + 55) % 360} 60% 36%)"/></linearGradient><pattern id="p" width="38" height="38" patternUnits="userSpaceOnUse"><circle cx="2" cy="2" r="1.5" fill="#fff" opacity=".16"/></pattern></defs><rect width="1200" height="480" rx="30" fill="url(#g)"/><rect width="1200" height="480" rx="30" fill="url(#p)"/><circle cx="969" cy="245" r="175" fill="#fff" opacity=".07"/><circle cx="969" cy="245" r="131" fill="none" stroke="#fff" stroke-opacity=".16" stroke-width="2"/>{art}<text x="68" y="103" fill="#d7f36a" font-family="Arial,sans-serif" font-size="22" font-weight="700">{course_title}</text><text x="68" y="218" fill="#fff" font-family="Arial,sans-serif" font-size="48" font-weight="700">{title}</text><rect x="68" y="260" width="72" height="6" rx="3" fill="#d7f36a"/><text x="68" y="316" fill="#fff" fill-opacity=".68" font-family="Arial,sans-serif" font-size="22">{html.escape(category[:35])}</text></svg>'''
    return svg.encode("utf-8")


def store_author_lesson_banner(
    lesson: Lesson, image: bytes, content_type: str, db: Session
) -> None:
    expected = {"image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff"}
    if content_type == "image/webp":
        valid = len(image) >= 12 and image[:4] == b"RIFF" and image[8:12] == b"WEBP"
    else:
        valid = content_type in expected and image.startswith(expected[content_type])
    if not valid:
        raise HTTPException(
            status_code=415, detail="The banner file does not match PNG, JPEG, or WebP format"
        )
    extension = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}[content_type]
    save_lesson_banner(lesson, image, extension, db)


@router.post("", response_model=LessonResponse, status_code=status.HTTP_201_CREATED)
def create_lesson(
    course_id: uuid.UUID,
    lesson_data: LessonCreate,
    current_user: User = Depends(require_author),
    db: Session = Depends(get_db),
) -> LessonResponse:
    course = get_owned_course(course_id, current_user.id, db)
    module = None
    if lesson_data.module_id:
        module = (
            db.query(CourseModule)
            .filter(CourseModule.id == lesson_data.module_id, CourseModule.course_id == course.id)
            .first()
        )
        if module is None:
            raise HTTPException(status_code=404, detail="Module not found")
    lesson = Lesson(
        course_id=course.id,
        module_id=module.id if module else None,
        title=lesson_data.title,
        content=lesson_data.content,
        resource_type=lesson_data.resource_type,
        external_video_url=lesson_data.external_video_url,
        position=lesson_data.position,
    )
    db.add(lesson)
    db.commit()
    db.refresh(lesson)
    try:
        image = generate_lesson_banner(course.title, lesson.title, lesson.content)
    except AIConfigurationError:
        image = render_lesson_topic_banner(course, lesson)
    except AIProviderError:
        logger.warning(
            "AI lesson banner generation failed for lesson %s; using topic illustration", lesson.id
        )
        image = render_lesson_topic_banner(course, lesson)
    store_lesson_banner(lesson, image, db)
    return to_response(lesson, course, user_id=current_user.id)


@router.delete("/{lesson_id}/resource", status_code=status.HTTP_204_NO_CONTENT)
def delete_lesson_resource(
    course_id: uuid.UUID,
    lesson_id: uuid.UUID,
    current_user: User = Depends(require_author),
    db: Session = Depends(get_db),
) -> None:
    course = get_owned_course(course_id, current_user.id, db, for_update=True)
    lesson = db.query(Lesson).filter(Lesson.id == lesson_id, Lesson.course_id == course.id).first()
    if lesson is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lesson not found")
    old_resource_key = lesson.resource_key
    lesson.resource_type = "text"
    lesson.resource_key = None
    lesson.resource_mime_type = None
    lesson.external_video_url = None
    db.query(VideoWatchProgress).filter_by(lesson_id=lesson.id).delete(synchronize_session=False)
    if old_resource_key:
        delete_resources(db, [old_resource_key])
    db.commit()
    if old_resource_key:
        legacy_resource_path(old_resource_key).unlink(missing_ok=True)


@router.put("/{lesson_id}/resource")
async def upload_lesson_resource(
    course_id: uuid.UUID,
    lesson_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_author),
    db: Session = Depends(get_db),
) -> LessonResponse:
    course = get_owned_course(course_id, current_user.id, db)
    lesson = db.query(Lesson).filter(Lesson.id == lesson_id, Lesson.course_id == course.id).first()
    if lesson is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lesson not found")

    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in RESOURCE_TYPES:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Upload a PDF, MP4/WebM video, or MP3/M4A/WAV/OGG/WebM audio file",
        )
    kind, extension = RESOURCE_TYPES[content_type]
    resource_key = f"{uuid.uuid4().hex}{extension}"
    async with stage_resource(request, content_type) as (file, size):
        get_owned_course(course_id, current_user.id, db, for_update=True)
        lesson = db.get(Lesson, lesson_id, populate_existing=True)
        if lesson is None:
            raise HTTPException(status_code=404, detail="Lesson not found")
        old_resource_key = lesson.resource_key
        await run_in_threadpool(save_resource, db, resource_key, size, file, old_resource_key)
        lesson.resource_type = kind
        lesson.resource_key = resource_key
        lesson.resource_mime_type = content_type
        lesson.external_video_url = None
        db.query(VideoWatchProgress).filter_by(lesson_id=lesson.id).delete(
            synchronize_session=False
        )
        if old_resource_key:
            delete_resources(db, [old_resource_key])
        db.commit()
        db.refresh(lesson)
    if old_resource_key:
        legacy_resource_path(old_resource_key).unlink(missing_ok=True)
    return to_response(lesson, course, user_id=current_user.id)


@router.post(
    "/{lesson_id}/materials",
    response_model=LessonMaterialResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_lesson_material(
    course_id: uuid.UUID,
    lesson_id: uuid.UUID,
    request: Request,
    title: str = Query(min_length=1, max_length=200),
    position: int | None = Query(default=None, ge=1),
    current_user: User = Depends(require_author),
    db: Session = Depends(get_db),
) -> LessonMaterialResponse:
    course = get_owned_course(course_id, current_user.id, db)
    lesson = db.query(Lesson).filter(Lesson.id == lesson_id, Lesson.course_id == course.id).first()
    if lesson is None:
        raise HTTPException(status_code=404, detail="Lesson not found")
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in {
        "application/pdf",
        "audio/mpeg",
        "audio/mp4",
        "audio/wav",
        "audio/ogg",
        "audio/webm",
    }:
        raise HTTPException(
            status_code=415, detail="Additional materials support PDF and audio files"
        )
    kind, extension = RESOURCE_TYPES[content_type]
    key = f"{uuid.uuid4().hex}{extension}"
    async with stage_resource(request, content_type) as (file, size):
        get_owned_course(course_id, current_user.id, db, for_update=True)
        lesson = db.get(Lesson, lesson_id, populate_existing=True)
        if lesson is None:
            raise HTTPException(status_code=404, detail="Lesson not found")
        await run_in_threadpool(save_resource, db, key, size, file)
        materials = list(
            db.query(LessonMaterial)
            .filter_by(lesson_id=lesson.id)
            .order_by(LessonMaterial.position)
            .all()
        )
        insert_at = min(position or len(materials) + 1, len(materials) + 1)
        created = LessonMaterial(
            lesson_id=lesson.id,
            title=title.strip(),
            resource_type=kind,
            resource_key=key,
            resource_mime_type=content_type,
            position=insert_at,
        )
        materials.insert(insert_at - 1, created)
        for index, material in enumerate(materials, start=1):
            material.position = index
            db.add(material)
        db.commit()
    token = create_lesson_material_token(
        str(course_id),
        str(lesson_id),
        str(created.id),
        created.resource_key,
        user_id=str(current_user.id),
    )
    return LessonMaterialResponse(
        id=str(created.id),
        title=created.title,
        resource_type=created.resource_type,
        resource_url=f"/courses/{course_id}/lessons/{lesson_id}/materials/{created.id}/file?token={token}",
        resource_mime_type=created.resource_mime_type,
        position=created.position,
    )


@router.put("/{lesson_id}/materials/{material_id}/position", response_model=LessonMaterialResponse)
def reorder_lesson_material(
    course_id: uuid.UUID,
    lesson_id: uuid.UUID,
    material_id: uuid.UUID,
    position: int = Query(ge=1),
    current_user: User = Depends(require_author),
    db: Session = Depends(get_db),
) -> LessonMaterialResponse:
    course = get_owned_course(course_id, current_user.id, db, for_update=True)
    lesson = db.query(Lesson).filter(Lesson.id == lesson_id, Lesson.course_id == course.id).first()
    if lesson is None:
        raise HTTPException(status_code=404, detail="Lesson not found")
    materials = list(
        db.query(LessonMaterial)
        .filter_by(lesson_id=lesson.id)
        .order_by(LessonMaterial.position)
        .all()
    )
    selected = next((item for item in materials if item.id == material_id), None)
    if selected is None:
        raise HTTPException(status_code=404, detail="Lesson material not found")
    materials.remove(selected)
    materials.insert(min(position, len(materials) + 1) - 1, selected)
    for index, item in enumerate(materials, start=1):
        item.position = index
    db.commit()
    token = create_lesson_material_token(
        str(course_id),
        str(lesson_id),
        str(selected.id),
        selected.resource_key,
        user_id=str(current_user.id),
    )
    return LessonMaterialResponse(
        id=str(selected.id),
        title=selected.title,
        resource_type=selected.resource_type,
        resource_url=f"/courses/{course_id}/lessons/{lesson_id}/materials/{selected.id}/file?token={token}",
        resource_mime_type=selected.resource_mime_type,
        position=selected.position,
    )


@router.delete("/{lesson_id}/materials/{material_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_lesson_material(
    course_id: uuid.UUID,
    lesson_id: uuid.UUID,
    material_id: uuid.UUID,
    current_user: User = Depends(require_author),
    db: Session = Depends(get_db),
) -> None:
    course = get_owned_course(course_id, current_user.id, db, for_update=True)
    lesson = db.query(Lesson).filter(Lesson.id == lesson_id, Lesson.course_id == course.id).first()
    if lesson is None:
        raise HTTPException(status_code=404, detail="Lesson not found")
    material = db.query(LessonMaterial).filter_by(id=material_id, lesson_id=lesson.id).first()
    if material is None:
        raise HTTPException(status_code=404, detail="Lesson material not found")
    key = material.resource_key
    db.delete(material)
    db.flush()
    for index, item in enumerate(
        db.query(LessonMaterial)
        .filter_by(lesson_id=lesson.id)
        .order_by(LessonMaterial.position)
        .all(),
        start=1,
    ):
        item.position = index
    delete_resources(db, [key])
    db.commit()
    legacy_resource_path(key).unlink(missing_ok=True)


def require_media_access(lesson: Lesson, payload: dict, db: Session) -> None:
    try:
        user_id = uuid.UUID(payload.get("sub", ""))
    except (TypeError, ValueError, AttributeError):
        raise HTTPException(
            status_code=401, detail="Lesson media link expired or invalid"
        ) from None
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="Lesson media link expired or invalid")
    course = get_readable_course(lesson.course_id, user, db)
    if course.owner_id != user.id:
        require_lesson_access(lesson, user.id, db)


@router.get("/{lesson_id}/materials/{material_id}/file")
def read_lesson_material(
    course_id: uuid.UUID,
    lesson_id: uuid.UUID,
    material_id: uuid.UUID,
    request: Request,
    token: str,
    db: Session = Depends(get_db),
) -> Response:
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except jwt.InvalidTokenError as error:
        raise HTTPException(status_code=401, detail="Material link expired or invalid") from error
    lesson = db.query(Lesson).filter_by(id=lesson_id, course_id=course_id).first()
    material = db.query(LessonMaterial).filter_by(id=material_id, lesson_id=lesson_id).first()
    if (
        lesson is None
        or material is None
        or payload.get("typ") != "lesson_material"
        or payload.get("course_id") != str(course_id)
        or payload.get("lesson_id") != str(lesson_id)
        or payload.get("material_id") != str(material_id)
        or payload.get("resource_key") != material.resource_key
    ):
        raise HTTPException(status_code=404, detail="Course material not found")
    require_media_access(lesson, payload, db)
    return resource_response(
        db, material.resource_key, material.resource_mime_type, request.headers.get("range")
    )


@router.get("/{lesson_id}/resource")
def read_lesson_resource(
    course_id: uuid.UUID,
    lesson_id: uuid.UUID,
    request: Request,
    token: str,
    db: Session = Depends(get_db),
) -> Response:
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except jwt.InvalidTokenError as error:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Resource link expired or invalid"
        ) from error

    lesson = db.query(Lesson).filter(Lesson.id == lesson_id, Lesson.course_id == course_id).first()
    if (
        lesson is None
        or payload.get("typ") != "lesson_resource"
        or payload.get("course_id") != str(course_id)
        or payload.get("lesson_id") != str(lesson_id)
        or payload.get("resource_key") != lesson.resource_key
        or not lesson.resource_key
        or not lesson.resource_mime_type
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Course resource not found"
        )

    require_media_access(lesson, payload, db)
    return resource_response(
        db, lesson.resource_key, lesson.resource_mime_type, request.headers.get("range")
    )


@router.get("", response_model=list[LessonResponse])
def list_lessons(
    course_id: uuid.UUID,
    language: Literal["uz", "en", "ru", "ko"] = Query(default="uz"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[LessonResponse]:
    course = get_readable_course(course_id, current_user, db)
    lessons = db.query(Lesson).filter(Lesson.course_id == course.id).order_by(*lesson_order()).all()
    deadline = monotonic() + TRANSLATION_LIST_BUDGET_SECONDS
    is_owner = course.owner_id == current_user.id
    accessible = {} if is_owner else sequence_status(course.id, current_user.id, db)[0]
    responses = []
    for lesson in lessons:
        translation = get_lesson_translation(lesson, course, language, db, deadline=deadline)
        if is_owner or lesson.id in accessible:
            response = to_response(lesson, course, translation, user_id=current_user.id)
            response.quiz_status = accessible.get(lesson.id)
            responses.append(response)
        else:
            responses.append(
                LessonResponse(
                    id=str(lesson.id),
                    course_id=str(course.id),
                    title=translation.title if translation else lesson.title,
                    content="",
                    position=lesson.position,
                    locked=True,
                )
            )
    return responses


@router.get("/{lesson_id}/banner")
def read_lesson_banner(
    course_id: uuid.UUID,
    lesson_id: uuid.UUID,
    token: str | None = None,
    language: Literal["uz", "en", "ru", "ko"] | None = None,
    db: Session = Depends(get_db),
):
    lesson = db.query(Lesson).filter(Lesson.id == lesson_id, Lesson.course_id == course_id).first()
    if lesson is None or not lesson.banner_key:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lesson banner not found")
    course = db.query(Course).filter(Course.id == course_id).first()
    if course is None:
        raise HTTPException(status_code=404, detail="Lesson banner not found")
    if not course.is_published:
        try:
            payload = jwt.decode(token or "", SECRET_KEY, algorithms=[ALGORITHM])
        except jwt.InvalidTokenError:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Lesson banner not found"
            ) from None
        if (
            payload.get("typ") != "lesson_banner"
            or payload.get("course_id") != str(course_id)
            or payload.get("lesson_id") != str(lesson_id)
            or payload.get("banner_key") != lesson.banner_key
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Lesson banner not found"
            )
    translation = None
    course_translation = None
    if language and language != course.language:
        translation = (
            db.query(LessonTranslation).filter_by(lesson_id=lesson.id, language=language).first()
        )
        if translation:
            course_translation = (
                db.query(CourseTranslation)
                .filter_by(course_id=course.id, language=language)
                .first()
            )
    path = BANNER_DIR / Path(lesson.banner_key).name
    image = None if translation else read_image_resource(db, path.name)
    headers = {
        "Cache-Control": "public, max-age=3600, immutable"
        if course.is_published
        else "private, no-store",
        "X-Content-Type-Options": "nosniff",
    }
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if image is not None:
        return Response(image, media_type=media_type, headers=headers)
    if translation or not path.is_file():
        return Response(
            render_lesson_topic_banner(course, lesson, translation, course_translation),
            media_type="image/svg+xml",
            headers={
                "Cache-Control": "public, max-age=300"
                if course.is_published
                else "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )
    return FileResponse(path, media_type=media_type, headers=headers)


@router.put("/{lesson_id}/banner", response_model=LessonResponse)
async def upload_lesson_banner(
    course_id: uuid.UUID,
    lesson_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_author),
    db: Session = Depends(get_db),
) -> LessonResponse:
    course = get_owned_course(course_id, current_user.id, db, for_update=True)
    lesson = db.query(Lesson).filter(Lesson.id == lesson_id, Lesson.course_id == course.id).first()
    if lesson is None:
        raise HTTPException(status_code=404, detail="Lesson not found")
    content_type = request.headers.get("content-type", "").split(";", 1)[0].lower()
    if content_type not in {"image/png", "image/jpeg", "image/webp"}:
        raise HTTPException(status_code=415, detail="Choose a PNG, JPEG, or WebP banner")
    image = bytearray()
    async for chunk in request.stream():
        image.extend(chunk)
        if len(image) > MAX_BANNER_BYTES:
            raise HTTPException(status_code=413, detail="Banner must be 8 MB or smaller")
    store_author_lesson_banner(lesson, bytes(image), content_type, db)
    return to_response(lesson, course, user_id=current_user.id)


@router.post("/{lesson_id}/banner/generate", response_model=LessonResponse)
def create_lesson_banner(
    course_id: uuid.UUID,
    lesson_id: uuid.UUID,
    current_user: User = Depends(require_author),
    db: Session = Depends(get_db),
) -> LessonResponse:
    course = get_owned_course(course_id, current_user.id, db)
    lesson = db.query(Lesson).filter(Lesson.id == lesson_id, Lesson.course_id == course.id).first()
    if lesson is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lesson not found")
    try:
        image_bytes = generate_lesson_banner(course.title, lesson.title, lesson.content)
    except AIConfigurationError:
        image_bytes = render_lesson_topic_banner(course, lesson)
    except AIProviderError as exc:
        logger.warning("AI banner generation failed for lesson %s: %s", lesson.id, exc)
        image_bytes = render_lesson_topic_banner(course, lesson)
    store_lesson_banner(lesson, image_bytes, db)
    return to_response(lesson, course, user_id=current_user.id)


@router.put("/{lesson_id}", response_model=LessonResponse)
def update_lesson(
    course_id: uuid.UUID,
    lesson_id: uuid.UUID,
    lesson_data: LessonUpdate,
    current_user: User = Depends(require_author),
    db: Session = Depends(get_db),
) -> LessonResponse:
    course = get_owned_course(course_id, current_user.id, db, for_update=True)
    lesson = db.query(Lesson).filter(Lesson.id == lesson_id, Lesson.course_id == course.id).first()
    if lesson is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Lesson not found",
        )

    values = lesson_data.model_dump(exclude_unset=True)
    new_type = values.get("resource_type") or lesson.resource_type
    new_url = (
        values.get("external_video_url", lesson.external_video_url) if new_type == "video" else None
    )
    if lesson_data.external_video_url and new_type != "video":
        raise HTTPException(
            status_code=422, detail="External video links can only be used for video lessons"
        )
    if new_type not in {"text", lesson.resource_type} and not new_url:
        raise HTTPException(
            status_code=422, detail="Upload a file to change the lesson's resource type"
        )
    if "module_id" in values and values["module_id"] is not None:
        module = (
            db.query(CourseModule)
            .filter(CourseModule.id == values["module_id"], CourseModule.course_id == course.id)
            .first()
        )
        if module is None:
            raise HTTPException(status_code=404, detail="Module not found")
    old_banner_key = lesson.banner_key if {"title", "content"} & values.keys() else None
    old_resource_key = None
    if (new_type == "text" or new_url) and lesson.resource_key:
        old_resource_key = lesson.resource_key
        lesson.resource_key = None
        lesson.resource_mime_type = None
        delete_resources(db, [old_resource_key])
    if old_resource_key or new_type != lesson.resource_type or new_url != lesson.external_video_url:
        db.query(VideoWatchProgress).filter_by(lesson_id=lesson.id).delete(
            synchronize_session=False
        )
    lesson.resource_type = new_type
    lesson.external_video_url = new_url
    db.query(LessonTranslation).filter(LessonTranslation.lesson_id == lesson.id).delete(
        synchronize_session=False
    )
    for field, value in values.items():
        if field not in {"resource_type", "external_video_url"} and (
            value is not None or field == "module_id"
        ):
            setattr(lesson, field, value)
    if old_banner_key:
        delete_resources(db, [old_banner_key])
        lesson.banner_key = None

    db.commit()
    db.refresh(lesson)
    if old_resource_key:
        legacy_resource_path(old_resource_key).unlink(missing_ok=True)
    if old_banner_key:
        (BANNER_DIR / Path(old_banner_key).name).unlink(missing_ok=True)
        try:
            image_bytes = generate_lesson_banner(course.title, lesson.title, lesson.content)
        except AIConfigurationError:
            image_bytes = render_lesson_topic_banner(course, lesson)
        except AIProviderError as exc:
            logger.warning("AI banner refresh failed for lesson %s: %s", lesson.id, exc)
            image_bytes = render_lesson_topic_banner(course, lesson)
        store_lesson_banner(lesson, image_bytes, db)
    return to_response(lesson, course, user_id=current_user.id)


@router.delete("/{lesson_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_lesson(
    course_id: uuid.UUID,
    lesson_id: uuid.UUID,
    current_user: User = Depends(require_author),
    db: Session = Depends(get_db),
) -> None:
    course = get_owned_course(course_id, current_user.id, db, for_update=True)
    lesson = db.query(Lesson).filter(Lesson.id == lesson_id, Lesson.course_id == course.id).first()
    if lesson is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Lesson not found",
        )

    old_resource_key = lesson.resource_key
    old_banner_key = lesson.banner_key
    supplemental_resource_keys = [
        item.resource_key for item in db.query(LessonMaterial).filter_by(lesson_id=lesson.id).all()
    ]
    resource_keys = (
        [old_resource_key, *supplemental_resource_keys]
        if old_resource_key
        else supplemental_resource_keys
    )
    delete_resources(db, resource_keys + ([old_banner_key] if old_banner_key else []))
    db.delete(lesson)
    db.commit()
    if old_banner_key:
        (BANNER_DIR / Path(old_banner_key).name).unlink(missing_ok=True)
    for resource_key in resource_keys:
        legacy_resource_path(resource_key).unlink(missing_ok=True)
