import base64
import hashlib
import json
import re
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from io import BytesIO
from uuid import UUID, uuid4
from xml.etree import ElementTree
from urllib.parse import parse_qs, urlparse

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import HTTPException
from pypdf import PdfReader
from starlette.requests import Request
from webauthn.helpers import bytes_to_base64url
from webauthn.helpers.structs import AuthenticatorTransport

from app.core import email_delivery
from app.routers import auth as auth_router
from app.routers import courses as courses_router
from app.routers import lessons as lessons_router
from app.routers import passkeys as passkeys_router
from app.routers import progress as progress_router
from app.routers import quizzes as quizzes_router
from app.core import lesson_storage, localization
from app.core.ai import AIProviderError
from app.core.site import frontend_url_for_origin
from app.database import get_db
from app.models import (
    CourseTranslation,
    Lesson,
    LessonResourceChunk,
    LessonResourceFile,
    LessonTranslation,
)
from tests.helpers import login, register


_save_course_banner = courses_router.save_course_banner


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("email", "invalid-email", "email address"),
        ("full_name", "   ", "at least 2"),
        ("full_name", "n" * 151, "at most 150"),
        ("password", "short", "at least 8"),
        ("password", "p" * 129, "at most 128"),
    ],
)
def test_registration_validates_inputs(client, field, value, message):
    payload = {
        "email": "student@example.com",
        "full_name": "StudyFlow Student",
        "password": "correct-horse-42",
        field: value,
    }

    response = client.post("/auth/register", json=payload)

    assert response.status_code == 422
    error = response.json()["detail"][0]
    assert error["loc"] == ["body", field]
    assert message in error["msg"]


def create_course(client, author_headers, title="Intro to Python", price_uzs=0, language="uz"):
    response = client.post(
        "/courses",
        headers=author_headers,
        json={
            "title": title,
            "description": "Test course description",
            "category": "Programming",
            "price_uzs": price_uzs,
            "language": language,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_local_passkeys_require_localhost_origin(monkeypatch):
    monkeypatch.setattr(passkeys_router, "WEBAUTHN_ORIGIN", "http://localhost:8000")

    def request_for(origin):
        return Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/auth/passkeys/options",
                "scheme": "http",
                "server": ("127.0.0.1", 8000),
                "client": ("127.0.0.1", 12345),
                "headers": [(b"origin", origin.encode("ascii"))],
            }
        )

    assert passkeys_router._request_webauthn_scope(request_for("http://localhost:8000")) == (
        "localhost",
        "http://localhost:8000",
    )
    with pytest.raises(HTTPException) as error:
        passkeys_router._request_webauthn_scope(request_for("http://127.0.0.1:8000"))
    assert error.value.status_code == 400
    assert "http://localhost:8000/app" in error.value.detail

    assert passkeys_router._credential_transports(["internal", "usb", "old-transport"]) == [
        AuthenticatorTransport.INTERNAL,
        AuthenticatorTransport.USB,
    ]
    assert passkeys_router._credential_transports(None) is None


def test_production_passkey_aliases_keep_separate_scopes(client, monkeypatch):
    old_site = "https://studyflow-web-1hab.vercel.app"
    new_site = "https://scholward-academy.vercel.app"
    monkeypatch.setattr(passkeys_router, "WEBAUTHN_ORIGIN", old_site)
    email = "passkey-alias@example.com"
    register(client, email)
    headers = login(client, email)

    for site in (old_site, new_site):
        options = client.post(
            "/auth/passkeys/registration/options", headers={**headers, "Origin": site}
        )
        assert options.status_code == 200, options.text
        assert json.loads(options.json()["publicKey"])["rp"]["id"] == urlparse(site).hostname
        status = client.get("/auth/passkeys/me", headers=headers, params={"origin": site})
        assert status.status_code == 200, status.text

    untrusted = "https://scholward-academy.vercel.app.example.net"
    assert frontend_url_for_origin(old_site, new_site) == new_site
    assert frontend_url_for_origin(old_site, untrusted) == old_site
    status = client.get("/auth/passkeys/me", headers=headers, params={"origin": untrusted})
    assert status.status_code == 403
    overridden = client.post(
        "/auth/passkeys/registration/options",
        headers={**headers, "Origin": untrusted},
        params={"origin": new_site},
    )
    assert overridden.status_code == 403


def test_passkey_registration_and_signed_verification(client, monkeypatch):
    host = "studyflow-web-1hab.vercel.app"
    origin = f"https://{host}"
    monkeypatch.setattr(passkeys_router, "WEBAUTHN_ORIGIN", origin)
    email = "passkey-learner@example.com"
    register(client, email)
    headers = {**login(client, email), "Origin": origin}
    endpoint = "/auth/passkeys"
    credential_id = uuid4().bytes
    encoded_id = bytes_to_base64url(credential_id)
    credential = {"id": encoded_id, "rawId": encoded_id, "type": "public-key"}
    private_key = ec.generate_private_key(ec.SECP256R1())
    public_key = private_key.public_key().public_numbers()
    cose_key = cbor2.dumps(
        {
            1: 2,
            3: -7,
            -1: 1,
            -2: public_key.x.to_bytes(32, "big"),
            -3: public_key.y.to_bytes(32, "big"),
        }
    )
    rp_hash = hashlib.sha256(host.encode()).digest()

    def client_data(challenge, operation):
        return json.dumps(
            {
                "type": operation,
                "challenge": json.loads(challenge["publicKey"])["challenge"],
                "origin": origin,
            }
        ).encode()

    upstream = "https://studyflow-backend.example"
    proxy_headers = {key: value for key, value in headers.items() if key != "Origin"}
    status_response = client.get(f"{upstream}{endpoint}/me", headers=proxy_headers)
    assert status_response.status_code == 200, status_response.text
    assert status_response.json() == {"enabled": False, "credentials": []}
    assert (
        client.get(
            f"{upstream}{endpoint}/me", headers={**proxy_headers, "Origin": upstream}
        ).status_code
        == 403
    )
    assert (
        client.post(f"{upstream}{endpoint}/registration/options", headers=proxy_headers).status_code
        == 403
    )

    options = client.post(f"{endpoint}/registration/options", headers=headers)
    assert options.status_code == 200, options.text
    challenge = options.json()
    registration_data = (
        rp_hash
        + b"\x45"
        + bytes(4)
        + bytes(16)
        + len(credential_id).to_bytes(2, "big")
        + credential_id
        + cose_key
    )
    attestation = cbor2.dumps({"fmt": "none", "authData": registration_data, "attStmt": {}})
    registered = client.post(
        f"{endpoint}/registration/verify",
        headers=headers,
        json={
            "challenge_id": challenge["challenge_id"],
            "credential": {
                **credential,
                "response": {
                    "clientDataJSON": bytes_to_base64url(client_data(challenge, "webauthn.create")),
                    "attestationObject": bytes_to_base64url(attestation),
                },
            },
        },
    )
    assert registered.status_code == 200, registered.text

    status_response = client.get(f"{upstream}{endpoint}/me", headers=proxy_headers)
    assert status_response.status_code == 200, status_response.text
    assert status_response.json()["enabled"] is True

    options = client.post(
        f"{endpoint}/authentication/options", headers=headers, json={"purpose": "certificate"}
    )
    assert options.status_code == 200, options.text
    challenge = options.json()
    authenticator_data = rp_hash + b"\x05" + (1).to_bytes(4, "big")
    client_json = client_data(challenge, "webauthn.get")
    signature = private_key.sign(
        authenticator_data + hashlib.sha256(client_json).digest(), ec.ECDSA(hashes.SHA256())
    )
    payload = {
        "challenge_id": challenge["challenge_id"],
        "credential": {
            **credential,
            "response": {
                "clientDataJSON": bytes_to_base64url(client_json),
                "authenticatorData": bytes_to_base64url(authenticator_data),
                "signature": bytes_to_base64url(signature),
            },
        },
    }
    verification = client.post(f"{endpoint}/authentication/verify", headers=headers, json=payload)
    assert verification.status_code == 200, verification.text
    assert verification.json()["proof"]
    assert verification.json()["purpose"] == "certificate"
    assert verification.json()["expires_in"] == 300
    assert (
        client.post(f"{endpoint}/authentication/verify", headers=headers, json=payload).status_code
        == 400
    )


def test_password_change_invalidates_existing_session(client):
    register(client, "author@example.com", "author")
    old_headers = login(client, "author@example.com", "author")

    wrong_role_login = client.post(
        "/auth/login",
        json={
            "email": "author@example.com",
            "password": "correct-horse-42",
            "account_type": "learner",
        },
    )
    assert wrong_role_login.status_code == 403

    change = client.post(
        "/auth/change-password",
        headers=old_headers,
        json={"current_password": "correct-horse-42", "new_password": "new-password-42"},
    )
    assert change.status_code == 200, change.text
    assert client.get("/auth/me", headers=old_headers).status_code == 401

    new_login = client.post(
        "/auth/login",
        json={
            "email": "author@example.com",
            "password": "new-password-42",
            "account_type": "author",
        },
    )
    assert new_login.status_code == 200, new_login.text


def test_course_ownership_enrollment_payment_and_language_filter(client):
    register(client, "owner@example.com", "author")
    register(client, "other-author@example.com", "author")
    register(client, "learner@example.com")
    owner_headers = login(client, "owner@example.com", "author")
    other_author_headers = login(client, "other-author@example.com", "author")
    learner_headers = login(client, "learner@example.com")

    course = create_course(client, owner_headers)
    course_id = course["id"]
    forbidden_edit = client.put(
        f"/courses/{course_id}",
        headers=other_author_headers,
        json={"title": "Taken over course"},
    )
    assert forbidden_edit.status_code == 404
    forbidden_lesson = client.post(
        f"/courses/{course_id}/lessons",
        headers=other_author_headers,
        json={"title": "Unauthorized Lesson", "content": "Not owned", "position": 1},
    )
    assert forbidden_lesson.status_code == 404
    assert (
        client.post(
            "/courses", headers=learner_headers, json={"title": "No author role"}
        ).status_code
        == 403
    )
    assert client.post(f"/courses/{course_id}/enroll", headers=learner_headers).status_code == 404

    assert client.post(f"/courses/{course_id}/publish", headers=owner_headers).status_code == 200
    enrolled = client.post(f"/courses/{course_id}/enroll", headers=learner_headers)
    assert enrolled.status_code == 201, enrolled.text
    assert client.post(f"/courses/{course_id}/enroll", headers=learner_headers).status_code == 409

    paid_course = create_course(client, owner_headers, "Paid Python", price_uzs=1000)
    assert (
        client.post(f"/courses/{paid_course['id']}/publish", headers=owner_headers).status_code
        == 200
    )
    payment_required = client.post(f"/courses/{paid_course['id']}/enroll", headers=learner_headers)
    assert payment_required.status_code == 402

    english_course = create_course(client, owner_headers, "English Python", language="en")
    assert (
        client.post(f"/courses/{english_course['id']}/publish", headers=owner_headers).status_code
        == 200
    )
    english_catalog = client.get("/courses/catalog?language=en").json()
    uzbek_catalog = client.get("/courses/catalog?language=uz").json()
    assert english_course["id"] in {item["id"] for item in english_catalog}
    assert english_course["id"] not in {item["id"] for item in uzbek_catalog}


def test_clearing_catalog_search_restores_published_courses_in_selected_language(client):
    register(client, "catalog-author@example.com", "author")
    author_headers = login(client, "catalog-author@example.com", "author")
    python_course = create_course(client, author_headers, "Python basics")
    web_course = create_course(client, author_headers, "Web basics")
    english_course = create_course(client, author_headers, "English Python", language="en")
    create_course(client, author_headers, "Unpublished course")

    for course in (python_course, web_course, english_course):
        response = client.post(f"/courses/{course['id']}/publish", headers=author_headers)
        assert response.status_code == 200, response.text

    filtered = client.get("/courses/catalog", params={"language": "uz", "q": "no matching course"})
    assert filtered.status_code == 200, filtered.text
    assert filtered.json() == []

    restored = client.get("/courses/catalog", params={"language": "uz"})
    assert restored.status_code == 200, restored.text
    assert {course["id"] for course in restored.json()} == {python_course["id"], web_course["id"]}


def test_missing_course_banner_is_regenerated_without_exposing_draft(client, monkeypatch, tmp_path):
    original_save_course_banner = _save_course_banner
    monkeypatch.setattr(courses_router, "save_course_banner", original_save_course_banner)
    monkeypatch.setattr(courses_router, "COURSE_BANNER_DIR", tmp_path)
    email = "banner-author@example.com"
    register(client, email, "author")
    headers = login(client, email, "author")
    response = client.post(
        "/courses",
        headers=headers,
        json={"title": "HTML & CSS", "description": "A course on layout", "category": "R&D"},
    )
    assert response.status_code == 201, response.text
    draft = response.json()
    banner_url = draft["banner_url"]
    assert banner_url
    banner_path = urlparse(banner_url).path
    original = list(tmp_path.iterdir())
    assert len(original) == 1
    original[0].write_text("<svg>previous palette</svg>")
    assert f".svg-{courses_router.COURSE_BANNER_STYLE_VERSION}" in banner_url
    refreshed = client.get(banner_url)
    assert refreshed.status_code == 200
    assert "#3b465c" in refreshed.text
    assert "previous palette" not in refreshed.text
    original[0].unlink()

    assert client.get(banner_path).status_code == 404
    preview = client.get(banner_url)
    assert preview.status_code == 200
    assert preview.headers["cache-control"] == "private, no-store"
    assert ElementTree.fromstring(preview.content).attrib["aria-label"] == "HTML & CSS"

    published = client.post(f"/courses/{draft['id']}/publish", headers=headers)
    assert published.status_code == 200
    cover = client.get(published.json()["banner_url"])
    assert cover.status_code == 200
    assert cover.headers["content-type"] == "image/svg+xml"
    assert any(node.text == "</>" for node in ElementTree.fromstring(cover.content))
    assert not list(tmp_path.iterdir())


def test_missing_lesson_banner_uses_topic_art_and_keeps_draft_private(
    client, monkeypatch, tmp_path
):
    monkeypatch.setattr(lessons_router, "BANNER_DIR", tmp_path)
    email = "lesson-banner-author@example.com"
    register(client, email, "author")
    headers = login(client, email, "author")
    course_id = create_course(client, headers)["id"]
    lesson = client.post(
        f"/courses/{course_id}/lessons",
        headers=headers,
        json={"title": "HTML & CSS", "content": "Build a semantic web page", "position": 1},
    )
    assert lesson.status_code == 201, lesson.text
    path = f"/courses/{course_id}/lessons/{lesson.json()['id']}/banner"
    image = b"\x89PNG\r\n\x1a\nexample"
    upload = client.put(path, headers={**headers, "Content-Type": "image/png"}, content=image)
    assert upload.status_code == 200, upload.text
    draft_url = upload.json()["banner_url"]
    assert client.get(draft_url).content == image
    assert not list(tmp_path.iterdir())
    session = client.app.dependency_overrides[get_db]()
    db = next(session)
    try:
        stored_lesson = db.get(Lesson, UUID(lesson.json()["id"]))
        legacy_key = stored_lesson.banner_key
        lesson_storage.delete_resources(db, [legacy_key])
        db.commit()
    finally:
        session.close()
    legacy_file = tmp_path / legacy_key
    legacy_file.write_bytes(image)
    assert client.get(draft_url).content == image
    legacy_file.unlink()

    assert client.get(path).status_code == 404
    private_cover = client.get(draft_url)
    assert private_cover.status_code == 200
    assert private_cover.headers["cache-control"] == "private, no-store"
    assert ElementTree.fromstring(private_cover.content).attrib["aria-label"] == "HTML & CSS"

    assert client.post(f"/courses/{course_id}/publish", headers=headers).status_code == 200
    public_cover = client.get(path)
    assert public_cover.status_code == 200
    assert public_cover.headers["content-type"] == "image/svg+xml"
    assert public_cover.content == private_cover.content
    assert not list(tmp_path.iterdir())


def test_lesson_banner_uses_the_selected_translation(client):
    email = "localized-cover-author@example.com"
    register(client, email, "author")
    headers = login(client, email, "author")
    course = create_course(client, headers, "파이썬 기초", language="ko")
    endpoint = f"/courses/{course['id']}/lessons"
    lesson = client.post(
        endpoint,
        headers=headers,
        json={"title": "첫 프로그램과 변수", "content": "파이썬 예제", "position": 1},
    ).json()
    path = f"{endpoint}/{lesson['id']}/banner"
    original_cover = b"\x89PNG\r\n\x1a\noriginal"
    upload = client.put(
        path, headers={**headers, "Content-Type": "image/png"}, content=original_cover
    )
    assert upload.status_code == 200

    with contextmanager(client.app.dependency_overrides[get_db])() as db:
        db.add_all(
            [
                CourseTranslation(
                    course_id=UUID(course["id"]),
                    language="uz",
                    title="Python asoslari",
                    category="Dasturlash",
                ),
                LessonTranslation(
                    lesson_id=UUID(lesson["id"]),
                    language="uz",
                    title="Python bilan ilk qadamlar",
                    content="O‘zgaruvchilar bilan ishlang.",
                ),
            ]
        )
        db.commit()
    response = client.get(endpoint, headers=headers, params={"language": "uz"}).json()[0]
    assert response["id"] == lesson["id"]
    assert response["title"] == "Python bilan ilk qadamlar"
    assert response["content_language"] == "uz"
    assert client.get(path, params={"language": "uz"}).status_code == 404
    banner = client.get(response["banner_url"])
    assert banner.headers["cache-control"] == "private, no-store"
    assert "Python asoslari" in banner.text
    assert ElementTree.fromstring(banner.content).attrib["aria-label"] == response["title"]
    assert "첫 프로그램과 변수" not in banner.text
    assert client.get(upload.json()["banner_url"]).content == original_cover

    assert client.post(f"/courses/{course['id']}/publish", headers=headers).status_code == 200
    outline = client.get(
        f"/courses/catalog/{course['id']}/outline", params={"language": "uz"}
    ).json()
    assert client.get(outline["lessons"][0]["banner_url"]).content == banner.content


def test_uploaded_profile_and_course_images_survive_unavailable_disk(client, monkeypatch, tmp_path):
    monkeypatch.setattr(auth_router, "AVATAR_DIR", tmp_path / "avatars")
    monkeypatch.setattr(courses_router, "COURSE_BANNER_DIR", tmp_path / "covers")
    email = "persistent-images@example.com"
    register(client, email, "author")
    headers = login(client, email, "author")
    image = b"\x89PNG\r\n\x1a\nfirst-image"
    for content in (image, image + b"-replacement"):
        avatar = client.put(
            "/auth/me/avatar",
            headers=headers,
            json={"data_url": "data:image/png;base64," + base64.b64encode(content).decode()},
        )
        assert avatar.status_code == 200, avatar.text
        fetched = client.get("/auth/me/avatar", headers=headers)
        assert fetched.content == content
        assert fetched.headers["cache-control"] == "private, no-store"
    assert client.get("/auth/me/avatar").status_code == 401

    course = create_course(client, headers)
    path = f"/courses/{course['id']}/banner"
    banner = client.put(path, headers={**headers, "Content-Type": "image/png"}, content=image)
    assert banner.status_code == 200, banner.text
    banner_url = banner.json()["banner_url"]
    assert client.get(path).status_code == 404
    assert client.get(banner_url).content == image
    assert client.get(banner_url).headers["cache-control"] == "private, no-store"
    assert not list(tmp_path.iterdir())

    assert client.delete(f"/courses/{course['id']}", headers=headers).status_code == 204
    session = client.app.dependency_overrides[get_db]()
    db = next(session)
    try:
        files = db.query(LessonResourceFile).all()
        assert len(files) == 1
        assert files[0].size == len(image + b"-replacement")
    finally:
        session.close()


def test_course_modules_group_lessons_and_keep_old_lessons_compatible(client):
    register(client, "module-author@example.com", "author")
    register(client, "module-outsider@example.com", "author")
    author_headers = login(client, "module-author@example.com", "author")
    outsider_headers = login(client, "module-outsider@example.com", "author")
    course = create_course(client, author_headers, "Modular Course")
    course_id = course["id"]

    first_module = client.post(
        f"/courses/{course_id}/modules",
        headers=author_headers,
        json={"title": "Basics", "position": 1},
    )
    second_module = client.post(
        f"/courses/{course_id}/modules",
        headers=author_headers,
        json={"title": "Practice", "position": 2},
    )
    assert first_module.status_code == 201, first_module.text
    assert second_module.status_code == 201, second_module.text
    module_id = second_module.json()["id"]
    locked_language = client.put(
        f"/courses/{course_id}", headers=author_headers, json={"language": "en"}
    )
    assert locked_language.status_code == 409

    lesson = client.post(
        f"/courses/{course_id}/lessons",
        headers=author_headers,
        json={
            "title": "First Practice",
            "content": "Practice content",
            "position": 1,
            "module_id": module_id,
        },
    )
    assert lesson.status_code == 201, lesson.text
    assert lesson.json()["module_id"] == module_id

    forbidden = client.put(
        f"/courses/{course_id}/modules/{module_id}",
        headers=outsider_headers,
        json={"title": "Changed by outsider"},
    )
    assert forbidden.status_code == 404

    assert client.post(f"/courses/{course_id}/publish", headers=author_headers).status_code == 200
    outline = client.get(f"/courses/catalog/{course_id}/outline?language=uz")
    assert outline.status_code == 200, outline.text
    assert outline.json()["modules"][1]["title"] == "Practice"
    assert outline.json()["modules"][1]["lessons"][0]["title"] == "First Practice"
    assert outline.json()["unassigned_lessons"] == []

    assert (
        client.delete(
            f"/courses/{course_id}/modules/{module_id}", headers=author_headers
        ).status_code
        == 204
    )
    lessons = client.get(f"/courses/{course_id}/lessons?language=uz", headers=author_headers)
    assert lessons.status_code == 200, lessons.text
    assert lessons.json()[0]["module_id"] is None
    outline_after_delete = client.get(f"/courses/catalog/{course_id}/outline?language=uz")
    assert outline_after_delete.json()["modules"][0]["title"] == "Basics"
    assert outline_after_delete.json()["unassigned_lessons"][0]["title"] == "First Practice"


def test_lesson_assignment_submission_and_author_grading(client):
    register(client, "assignment-author@example.com", "author")
    register(client, "assignment-learner@example.com")
    register(client, "assignment-outsider@example.com")
    author_headers = login(client, "assignment-author@example.com", "author")
    learner_headers = login(client, "assignment-learner@example.com")
    outsider_headers = login(client, "assignment-outsider@example.com")
    course = create_course(client, author_headers, "Assignment Course")
    course_id = course["id"]
    lesson = client.post(
        f"/courses/{course_id}/lessons",
        headers=author_headers,
        json={"title": "Build a function", "content": "Write a small function.", "position": 1},
    )
    assert lesson.status_code == 201, lesson.text
    lesson_id = lesson.json()["id"]

    assignment_response = client.put(
        f"/courses/{course_id}/lessons/{lesson_id}/assignment",
        headers=author_headers,
        json={
            "title": "Function task",
            "instructions": "Write a function and explain it.",
            "max_score": 100,
        },
    )
    assert assignment_response.status_code == 200, assignment_response.text
    assert client.post(f"/courses/{course_id}/publish", headers=author_headers).status_code == 200
    assert client.post(f"/courses/{course_id}/enroll", headers=learner_headers).status_code == 201

    hidden = client.get(
        f"/courses/{course_id}/lessons/{lesson_id}/assignment", headers=outsider_headers
    )
    assert hidden.status_code == 404
    assignment = client.get(
        f"/courses/{course_id}/lessons/{lesson_id}/assignment?language=uz", headers=learner_headers
    )
    assert assignment.status_code == 200, assignment.text
    assert assignment.json()["my_submission"] is None

    assert (
        client.post(
            f"/courses/{course_id}/progress/lessons/{lesson_id}/complete", headers=learner_headers
        ).status_code
        == 200
    )
    submission = client.post(
        f"/courses/{course_id}/lessons/{lesson_id}/assignment/submissions",
        headers=learner_headers,
        json={"answer": "def greet(name): return f'Hello {name}'"},
    )
    assert submission.status_code == 200, submission.text
    submission_id = submission.json()["id"]
    assert submission.json()["status"] == "submitted"

    too_high = client.put(
        f"/courses/{course_id}/lessons/{lesson_id}/assignment/submissions/{submission_id}",
        headers=author_headers,
        json={"score": 101, "feedback": "Great"},
    )
    assert too_high.status_code == 422
    graded = client.put(
        f"/courses/{course_id}/lessons/{lesson_id}/assignment/submissions/{submission_id}",
        headers=author_headers,
        json={"score": 90, "feedback": "Good explanation"},
    )
    assert graded.status_code == 200, graded.text
    assert graded.json()["learner_name"] == "Assignment-Learner"

    learner_view = client.get(
        f"/courses/{course_id}/lessons/{lesson_id}/assignment", headers=learner_headers
    ).json()
    assert learner_view["my_submission"]["status"] == "graded"
    assert learner_view["my_submission"]["score"] == 90
    assert learner_view["my_submission"]["feedback"] == "Good explanation"

    resubmitted = client.post(
        f"/courses/{course_id}/lessons/{lesson_id}/assignment/submissions",
        headers=learner_headers,
        json={"answer": "Improved function with a detailed explanation."},
    )
    assert resubmitted.status_code == 200, resubmitted.text
    updated_view = client.get(
        f"/courses/{course_id}/lessons/{lesson_id}/assignment", headers=learner_headers
    ).json()["my_submission"]
    assert updated_view["status"] == "submitted"
    assert updated_view["score"] is None


def test_author_can_open_saved_lesson_quiz_for_editing(client):
    register(client, "quiz-author@example.com", "author")
    headers = login(client, "quiz-author@example.com", "author")
    course = create_course(client, headers)
    lesson = client.post(
        f"/courses/{course['id']}/lessons",
        headers=headers,
        json={"title": "First lesson", "content": "Lesson content", "position": 1},
    )
    assert lesson.status_code == 201, lesson.text
    quiz_url = f"/courses/{course['id']}/lessons/{lesson.json()['id']}/quiz"
    created = client.post(
        quiz_url,
        headers=headers,
        json={
            "title": "Lesson quiz",
            "questions": [
                {"prompt": "What is two plus two?", "choices": ["3", "4"], "correct_index": 1},
            ],
        },
    )
    assert created.status_code == 201, created.text

    editable_quiz = client.get(f"{quiz_url}/manage", headers=headers)

    assert editable_quiz.status_code == 200, editable_quiz.text
    assert editable_quiz.json()["id"] == created.json()["id"]
    assert editable_quiz.json()["questions"][0]["correct_index"] == 1


def test_quiz_locks_after_attempt_and_still_reviews_mistakes(client, monkeypatch):
    now = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)

    class QuizClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(quizzes_router, "datetime", QuizClock)
    register(client, "review-author@example.com", "author")
    register(client, "review-learner@example.com")
    author = login(client, "review-author@example.com", "author")
    learner = login(client, "review-learner@example.com")
    course_id = create_course(client, author)["id"]
    course = f"/courses/{course_id}"
    lesson = client.post(
        f"{course}/lessons",
        headers=author,
        json={"title": "Addition", "content": "Add two numbers", "position": 1},
    )
    assert lesson.status_code == 201, lesson.text
    quiz = f"{course}/lessons/{lesson.json()['id']}/quiz"
    questions = [
        {
            "prompt": "Two plus two?",
            "choices": ["3", "4"],
            "correct_index": 1,
            "explanation": "  Count two more after two to reach four.  ",
        },
        {"prompt": "Two plus three?", "choices": ["5", "6"], "correct_index": 0, "points": 2},
    ]
    payload = {"title": "Addition quiz", "passing_score": 70, "questions": questions}
    assert client.post(quiz, headers=author, json=payload).status_code == 201
    assert client.post(f"{course}/publish", headers=author).status_code == 200
    assert client.get(quiz, headers=learner).status_code == 403
    assert client.post(f"{course}/enroll", headers=learner).status_code == 201
    assert client.get(quiz, headers=learner).status_code == 409
    lesson_id = lesson.json()["id"]
    assert (
        client.post(f"{course}/progress/lessons/{lesson_id}/complete", headers=learner).status_code
        == 200
    )
    visible_questions = client.get(quiz, headers=learner).json()["questions"]
    assert all(
        "correct_index" not in question and "explanation" not in question
        for question in visible_questions
    )
    first, second = [question["id"] for question in visible_questions]

    def send(first_answer, second_answer):
        return client.post(
            f"{quiz}/attempts",
            headers=learner,
            json={
                "answers": [
                    {"question_id": second, "selected_index": second_answer},
                    {"question_id": first, "selected_index": first_answer},
                ],
            },
        )

    invalid = send(0, 2)
    assert invalid.status_code == 422
    assert "mistakes" not in invalid.json()
    attempt = send(0, 0)
    assert attempt.status_code == 201, attempt.text
    assert attempt.json()["score_percent"] == 66.67
    assert attempt.json()["passed"] is False
    assert attempt.json()["attempt_lock"] is None
    assert attempt.json()["mistakes"] == [
        {
            "question_id": first,
            "selected_index": 0,
            "correct_index": 1,
            "explanation": "Count two more after two to reach four.",
        }
    ]
    assert client.get(quiz, headers=learner).status_code == 409
    assert send(1, 0).status_code == 409

    def repeat_lesson():
        assert (
            client.post(
                f"{course}/progress/lessons/{lesson_id}/complete", headers=learner
            ).status_code
            == 200
        )

    questions[0]["explanation"] = "Two pairs make four."
    updated = client.put(quiz, headers=author, json=payload)
    assert updated.status_code == 200, updated.text
    assert updated.json()["questions"][0]["id"] == first
    management = client.get(f"{quiz}/manage", headers=author)
    assert management.json()["questions"][0]["explanation"] == "Two pairs make four."
    questions[0]["correct_index"] = 0
    assert client.put(quiz, headers=author, json=payload).status_code == 409
    repeat_lesson()
    assert client.get(quiz, headers=learner).json()["attempt_lock"] is None
    wrong_without_explanation = send(1, 1)
    assert wrong_without_explanation.status_code == 201
    assert wrong_without_explanation.json()["mistakes"][0]["explanation"] is None
    assert send(1, 0).status_code == 409
    repeat_lesson()
    assert send(0, 0).json()["mistakes"][0]["explanation"] == "Two pairs make four."
    repeat_lesson()
    passed = send(1, 0)
    assert passed.status_code == 201, passed.text
    assert passed.json()["attempt_lock"] == {"reason": "passed", "retry_at": None}
    assert passed.json()["mistakes"] == []
    now += timedelta(days=30)
    locked = client.get(quiz, headers=learner).json()
    assert locked["attempt_lock"] == passed.json()["attempt_lock"]
    assert locked["questions"] == []
    assert send(1, 0).status_code == 409
    history = client.get(f"{quiz}/attempts/me", headers=learner).json()
    assert len(history) == 4 and all("mistakes" not in item for item in history)


def test_course_analytics_counts_completions_and_first_incomplete_lesson(client):
    register(client, "analytics-owner@example.com", "author")
    author = login(client, "analytics-owner@example.com", "author")
    register(client, "analytics-other@example.com", "author")
    other_author = login(client, "analytics-other@example.com", "author")
    course = f"/courses/{create_course(client, author)['id']}"
    analytics_url = f"{course}/analytics"
    empty = client.get(analytics_url, headers=author).json()
    assert empty["lessons"] == []
    assert empty["started_learners"] == 0
    assert client.get(analytics_url, headers=other_author).status_code == 404

    def add_lesson(title, position):
        response = client.post(
            f"{course}/lessons",
            headers=author,
            json={"title": title, "content": "Lesson content", "position": position},
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    last = add_lesson("Second lesson", 2)
    first = add_lesson("First lesson", 1)
    quiz_url = f"{course}/lessons/{last}/quiz"
    quiz = client.post(
        quiz_url,
        headers=author,
        json={
            "title": "Demo quiz",
            "questions": [{"prompt": "Choose yes", "choices": ["Yes", "No"], "correct_index": 0}],
        },
    )
    assert quiz.status_code == 201, quiz.text
    assert client.post(f"{course}/publish", headers=author).status_code == 200

    def enroll(name):
        email = f"analytics-{name}@example.com"
        register(client, email)
        learner = login(client, email)
        assert client.post(f"{course}/enroll", headers=learner).status_code == 201
        return learner

    def complete(learner, lesson):
        response = client.post(f"{course}/progress/lessons/{lesson}/complete", headers=learner)
        assert response.status_code == 200, response.text

    finished = enroll("finished")
    complete(finished, first)
    complete(finished, last)
    for name in ["paused", "continuing"]:
        complete(enroll(name), first)
    quiz_learner = enroll("quiz")
    complete(quiz_learner, first)
    complete(quiz_learner, last)
    question_id = quiz.json()["questions"][0]["id"]
    assert (
        client.post(
            f"{quiz_url}/attempts",
            headers=quiz_learner,
            json={"answers": [{"question_id": question_id, "selected_index": 1}]},
        ).status_code
        == 201
    )
    never_started = enroll("inactive")
    assert client.get(analytics_url, headers=never_started).status_code == 403

    response = client.get(analytics_url, headers=author)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["enrollment_count"] == 5
    assert result["started_learners"] == 4
    assert result["completed_learners"] == 1
    assert result["completion_rate"] == 20
    catalog_url = "/courses/catalog"
    public_catalog = client.get(catalog_url).json()
    course_id = course.rsplit("/", 1)[-1]
    catalog_course = next(item for item in public_catalog if item["id"] == course_id)
    assert catalog_course["completed_learners"] == 1
    public_course = client.get(f"{catalog_url}/{course_id}").json()
    assert public_course["completed_learners"] == result["completed_learners"]
    assert result["lessons"] == [
        {
            "lesson_id": first,
            "title": "First lesson",
            "position": 1,
            "completed_learners": 4,
            "next_lesson_learners": 0,
        },
        {
            "lesson_id": last,
            "title": "Second lesson",
            "position": 2,
            "completed_learners": 1,
            "next_lesson_learners": 3,
        },
    ]


def test_final_exam_requires_completed_lessons_and_certificate_is_single(client, monkeypatch):
    register(client, "course-author@example.com", "author")
    register(client, "course-learner@example.com")
    author_headers = login(client, "course-author@example.com", "author")
    learner_headers = login(client, "course-learner@example.com")

    course = create_course(client, author_headers, "HTML va CSS asoslari")
    course_id = course["id"]
    lesson_response = client.post(
        f"/courses/{course_id}/lessons",
        headers=author_headers,
        json={"title": "First Lesson", "content": "Lesson content", "position": 1},
    )
    assert lesson_response.status_code == 201, lesson_response.text
    lesson_id = lesson_response.json()["id"]
    video = b"\x00\x00\x00\x18ftypmp42" + b"test-video-content"
    uploaded = client.put(
        f"/courses/{course_id}/lessons/{lesson_id}/resource",
        headers={**author_headers, "Content-Type": "video/mp4"},
        content=video,
    )
    assert uploaded.status_code == 200, uploaded.text

    exam_response = client.put(
        f"/courses/{course_id}/final-exam/manage",
        headers=author_headers,
        json={
            "title": "Final Exam",
            "passing_score": 70,
            "questions": [
                {"prompt": "2 + 2?", "choices": ["3", "4"], "correct_index": 1},
                {"prompt": "Python language?", "choices": ["Yes", "No"], "correct_index": 0},
            ],
        },
    )
    assert exam_response.status_code == 200, exam_response.text
    assert client.post(f"/courses/{course_id}/publish", headers=author_headers).status_code == 200
    assert client.post(f"/courses/{course_id}/enroll", headers=learner_headers).status_code == 201

    learner_lesson = client.get(f"/courses/{course_id}/lessons", headers=learner_headers).json()[0]
    playback = client.get(learner_lesson["resource_url"], headers={"Range": "bytes=0-11"})
    assert playback.status_code == 206
    assert playback.content == video[:12]

    blocked_exam = client.get(f"/courses/{course_id}/final-exam", headers=learner_headers)
    assert blocked_exam.status_code == 409
    video_progress = f"/courses/{course_id}/progress/lessons/{lesson_id}/video-watch"
    timestamp = datetime(2026, 11, 21, tzinfo=timezone.utc)

    class PlaybackClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return timestamp.astimezone(tz) if tz else timestamp.replace(tzinfo=None)

    monkeypatch.setattr(progress_router, "datetime", PlaybackClock)
    started = client.post(
        video_progress,
        headers=learner_headers,
        json={"position_seconds": 0, "duration_seconds": 10},
    )
    assert started.status_code == 200, started.text
    timestamp += timedelta(seconds=10)
    watched = client.post(
        video_progress,
        headers=learner_headers,
        json={"position_seconds": 10, "duration_seconds": 10, "ended": True},
    )
    assert watched.status_code == 200, watched.text
    assert watched.json()["can_complete"]
    completed = client.post(
        f"/courses/{course_id}/progress/lessons/{lesson_id}/complete",
        headers=learner_headers,
    )
    assert completed.status_code == 200, completed.text

    exam = client.get(f"/courses/{course_id}/final-exam", headers=learner_headers)
    assert exam.status_code == 200, exam.text
    question_ids = [question["id"] for question in exam.json()["questions"]]
    incomplete_attempt = client.post(
        f"/courses/{course_id}/final-exam/attempts",
        headers=learner_headers,
        json={"answers": [{"question_id": question_ids[0], "selected_index": 1}]},
    )
    assert incomplete_attempt.status_code == 422

    attempt = client.post(
        f"/courses/{course_id}/final-exam/attempts",
        headers=learner_headers,
        json={
            "answers": [
                {"question_id": question_ids[0], "selected_index": 1},
                {"question_id": question_ids[1], "selected_index": 0},
            ]
        },
    )
    assert attempt.status_code == 201, attempt.text
    assert attempt.json()["passed"] is True
    assert attempt.json()["score_percent"] == 100

    incorrect_attempt = client.post(
        f"/courses/{course_id}/final-exam/attempts",
        headers=learner_headers,
        json={
            "answers": [
                {"question_id": question_ids[0], "selected_index": 0},
                {"question_id": question_ids[1], "selected_index": 1},
            ]
        },
    )
    assert incorrect_attempt.status_code == 201, incorrect_attempt.text
    assert incorrect_attempt.json()["correct_count"] == 0
    assert incorrect_attempt.json()["score_percent"] == 0
    assert incorrect_attempt.json()["passed"] is False

    cooldown = client.get(f"/courses/{course_id}/final-exam", headers=learner_headers)
    assert cooldown.status_code == 200 and cooldown.json()["retry_at"]
    assert cooldown.json()["questions"] == []
    blocked_retry = client.post(
        f"/courses/{course_id}/final-exam/attempts",
        headers=learner_headers,
        json={
            "answers": [
                {"question_id": question_ids[0], "selected_index": 1},
                {"question_id": question_ids[1], "selected_index": 0},
            ]
        },
    )
    assert blocked_retry.status_code == 429

    certificate_url = f"/courses/{course_id}/certificate"
    first_certificate = client.post(certificate_url, headers=learner_headers)
    second_certificate = client.post(certificate_url, headers=learner_headers)
    assert first_certificate.status_code == 200, first_certificate.text
    assert second_certificate.status_code == 200, second_certificate.text
    assert first_certificate.json()["id"] == second_certificate.json()["id"]

    code = first_certificate.json()["certificate_code"]
    verification_url = f"/certificates/verify/{code}"
    original = client.get(verification_url).json()
    assert original["course_title"] == "HTML va CSS asoslari"
    assert client.get(verification_url, params={"lang": "en"}).json()["course_title"] == (
        "HTML and CSS Fundamentals"
    )
    with contextmanager(client.app.dependency_overrides[get_db])() as db:
        db.add(
            CourseTranslation(
                course_id=UUID(course_id),
                language="ru",
                title="Введение в HTML и CSS",
                category="Веб",
            )
        )
        db.commit()
    translated = client.get(f"{certificate_url}/me", headers=learner_headers, params={"lang": "ru"})
    assert translated.status_code == 200
    assert translated.json()["course_title"] == "Введение в HTML и CSS"
    assert translated.json()["certificate_code"] == code
    assert translated.json()["recipient_name"] == original["recipient_name"]

    download = client.get(f"/certificates/verify/{code}/pdf", params={"lang": "ko"})
    assert download.status_code == 200
    assert download.headers["content-type"] == "application/pdf"
    assert download.headers["content-disposition"].startswith("attachment;")
    pdf = PdfReader(BytesIO(download.content))
    assert len(pdf.pages) == 1
    page = pdf.pages[0]
    assert page.mediabox.width > page.mediabox.height
    assert "과정 수료증" in page.extract_text()
    assert "HTML과 CSS 기초" in page.extract_text()
    assert "HTML va CSS asoslari" not in page.extract_text()
    assert code in page.extract_text()
    links = [annotation.get_object()["/A"]["/URI"] for annotation in page["/Annots"]]
    assert set(links) == {
        f"https://scholward-academy.vercel.app/app/verify.html?code={code}&lang=ko"
    }
    inline = client.get(f"/certificates/verify/{code}/pdf", params={"inline": "true"})
    assert inline.status_code == 200
    assert inline.headers["content-type"] == "application/pdf"
    assert inline.headers["content-disposition"].startswith("inline;")
    assert client.get("/certificates/verify/unknown/pdf").status_code == 404


def test_video_lesson_cannot_be_completed_by_seeking_past_end(client, monkeypatch):
    register(client, "video-author@example.com", "author")
    register(client, "video-learner@example.com")
    author_headers = login(client, "video-author@example.com", "author")
    learner_headers = login(client, "video-learner@example.com")
    course = create_course(client, author_headers, "Video Course")
    course_id = course["id"]

    lesson = client.post(
        f"/courses/{course_id}/lessons",
        headers=author_headers,
        json={
            "title": "Video Lesson",
            "content": "Watch the course video",
            "resource_type": "video",
            "external_video_url": "https://www.youtube.com/watch?v=M7lc1UVf-VE",
            "position": 1,
        },
    )
    assert lesson.status_code == 201, lesson.text
    lesson_id = lesson.json()["id"]
    assert client.post(f"/courses/{course_id}/publish", headers=author_headers).status_code == 200
    assert client.post(f"/courses/{course_id}/enroll", headers=learner_headers).status_code == 201

    def unavailable_translation(*_args, timeout):
        assert 0 < timeout <= localization.TRANSLATION_LIST_BUDGET_SECONDS
        raise AIProviderError("Translation unavailable")

    monkeypatch.setattr(localization, "translate_lesson", unavailable_translation)
    lesson_list = client.get(
        f"/courses/{course_id}/lessons", params={"language": "en"}, headers=learner_headers
    )
    assert lesson_list.status_code == 200
    localized_lesson = lesson_list.json()[0]
    assert localized_lesson["title"] == "Video Lesson"
    assert localized_lesson["external_video_url"] == "https://www.youtube.com/watch?v=M7lc1UVf-VE"
    assert not localized_lesson["translated"]

    incomplete = client.post(
        f"/courses/{course_id}/progress/lessons/{lesson_id}/complete",
        headers=learner_headers,
    )
    assert incomplete.status_code == 409

    seek_past_end = client.post(
        f"/courses/{course_id}/progress/lessons/{lesson_id}/video-watch",
        headers=learner_headers,
        json={"position_seconds": 13, "duration_seconds": 10, "ended": True},
    )
    assert seek_past_end.status_code == 422


def test_video_resume_reports_first_unfinished_item_and_contiguous_position(client, monkeypatch):
    register(client, "resume-author@example.com", "author")
    register(client, "resume-learner@example.com")
    author = login(client, "resume-author@example.com", "author")
    learner = login(client, "resume-learner@example.com")
    course_id = create_course(client, author, "Playlist Course")["id"]
    course_url = f"/courses/{course_id}"
    lesson = client.post(
        f"{course_url}/lessons",
        headers=author,
        json={
            "title": "Playlist lesson",
            "content": "Watch both playlist items",
            "resource_type": "video",
            "external_video_url": "https://www.youtube.com/playlist?list=PL123456789",
            "position": 1,
        },
    )
    assert lesson.status_code == 201, lesson.text
    assert client.post(f"{course_url}/publish", headers=author).status_code == 200
    assert client.post(f"{course_url}/enroll", headers=learner).status_code == 201
    lesson_url = f"{course_url}/progress/lessons/{lesson.json()['id']}"
    video_url = f"{lesson_url}/video-watch"
    timestamp = datetime(2026, 11, 21, tzinfo=timezone.utc)

    class PlaybackClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return timestamp.astimezone(tz) if tz else timestamp.replace(tzinfo=None)

    monkeypatch.setattr(progress_router, "datetime", PlaybackClock)

    def report(index, position, elapsed=0, ended=False):
        nonlocal timestamp
        timestamp += timedelta(seconds=elapsed)
        response = client.post(
            video_url,
            headers=learner,
            json={
                "item_index": index,
                "item_count": 2,
                "position_seconds": position,
                "duration_seconds": 10,
                "ended": ended,
            },
        )
        assert response.status_code == 200, response.text
        return response.json()

    assert report(0, 0)["resume_item_index"] == 0
    before_second_item = report(0, 10, elapsed=10, ended=True)
    assert before_second_item["resume_item_index"] == 1
    assert before_second_item["resume_position_seconds"] == 0
    report(1, 0)
    report(1, 4, elapsed=4)
    skipped = report(1, 10, ended=True)
    assert skipped["can_complete"] is False
    reopened = client.get(video_url, headers=learner).json()
    assert reopened["furthest_position_seconds"] == 10
    assert reopened["resume_item_index"] == 1
    assert reopened["resume_position_seconds"] == 4

    report(1, 4)
    finished = report(1, 10, elapsed=6, ended=True)
    assert finished["resume_item_index"] is None
    assert finished["can_complete"] is True
    assert report(1, 4)["can_complete"] is True
    assert client.post(f"{lesson_url}/complete", headers=learner).status_code == 200


def test_ordered_lesson_materials_are_private_managed_and_visible_to_enrolled_learners(client):
    register(client, "materials-author@example.com", "author")
    register(client, "materials-outsider@example.com", "author")
    register(client, "materials-learner@example.com")
    author_headers = login(client, "materials-author@example.com", "author")
    outsider_headers = login(client, "materials-outsider@example.com", "author")
    learner_headers = login(client, "materials-learner@example.com")
    course = create_course(client, author_headers, "Materials course")
    course_id = course["id"]
    lesson_response = client.post(
        f"/courses/{course_id}/lessons",
        headers=author_headers,
        json={"title": "Reading lesson", "content": "Read the notes", "position": 1},
    )
    assert lesson_response.status_code == 201, lesson_response.text
    lesson_id = lesson_response.json()["id"]
    first = client.post(
        f"/courses/{course_id}/lessons/{lesson_id}/materials?title=First%20notes",
        headers={**author_headers, "Content-Type": "application/pdf"},
        content=b"%PDF-1.4 first notes",
    )
    second = client.post(
        f"/courses/{course_id}/lessons/{lesson_id}/materials?title=Second%20notes",
        headers={**author_headers, "Content-Type": "application/pdf"},
        content=b"%PDF-1.4 second notes",
    )
    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    assert (
        client.post(
            f"/courses/{course_id}/lessons/{lesson_id}/materials?title=Blocked",
            headers={**outsider_headers, "Content-Type": "application/pdf"},
            content=b"%PDF-1.4 blocked",
        ).status_code
        == 404
    )
    assert client.post(f"/courses/{course_id}/publish", headers=author_headers).status_code == 200
    assert client.post(f"/courses/{course_id}/enroll", headers=learner_headers).status_code == 201
    learner_lessons = client.get(
        f"/courses/{course_id}/lessons?language=uz",
        headers=learner_headers,
    )
    assert learner_lessons.status_code == 200, learner_lessons.text
    materials = learner_lessons.json()[0]["materials"]
    assert [item["title"] for item in materials] == ["First notes", "Second notes"]
    downloaded = client.get(materials[0]["resource_url"])
    assert downloaded.status_code == 200
    assert downloaded.content == b"%PDF-1.4 first notes"

    reordered = client.put(
        f"/courses/{course_id}/lessons/{lesson_id}/materials/{second.json()['id']}/position?position=1",
        headers=author_headers,
    )
    assert reordered.status_code == 200, reordered.text
    assert reordered.json()["position"] == 1
    removed = client.delete(
        f"/courses/{course_id}/lessons/{lesson_id}/materials/{second.json()['id']}",
        headers=author_headers,
    )
    assert removed.status_code == 204
    after_delete = client.get(
        f"/courses/{course_id}/lessons?language=uz", headers=learner_headers
    ).json()[0]["materials"]
    assert [(item["title"], item["position"]) for item in after_delete] == [("First notes", 1)]


def test_uploaded_media_survives_empty_disk_and_invalid_video_replacement(
    client, monkeypatch, tmp_path
):
    register(client, "durable-author@example.com", "author")
    register(client, "durable-learner@example.com")
    author = login(client, "durable-author@example.com", "author")
    learner = login(client, "durable-learner@example.com")
    course = f"/courses/{create_course(client, author)['id']}"
    created = client.post(
        f"{course}/lessons",
        headers=author,
        json={"title": "Media lesson", "content": "Lesson content", "position": 1},
    )
    assert created.status_code == 201, created.text
    lesson = f"{course}/lessons/{created.json()['id']}"
    resource = f"{lesson}/resource"
    limit = lesson_storage.RESOURCE_CHUNK_BYTES
    video = b"\x00\x00\x00\x18ftypmp42".ljust(limit, b"A") + b"rest of file"
    uploaded = client.put(resource, headers={**author, "Content-Type": "video/mp4"}, content=video)
    assert uploaded.status_code == 200, uploaded.text
    notes = client.post(
        f"{lesson}/materials?title=Notes",
        headers={**author, "Content-Type": "application/pdf"},
        content=b"%PDF-1.4 notes",
    )
    assert notes.status_code == 201, notes.text

    monkeypatch.setattr(lesson_storage, "RESOURCE_DIR", tmp_path / "empty-after-restart")
    assert client.post(f"{course}/publish", headers=author).status_code == 200
    assert client.post(f"{course}/enroll", headers=learner).status_code == 201
    current = client.get(f"{course}/lessons", headers=learner).json()[0]
    url = current["resource_url"]
    assert client.get(url).content == video
    assert client.get(current["materials"][0]["resource_url"]).content == b"%PDF-1.4 notes"
    partial = client.get(url, headers={"Range": f"bytes={limit - 2}-{limit + 3}"})
    assert partial.status_code == 206
    assert partial.headers["Content-Range"] == f"bytes {limit - 2}-{limit + 3}/{len(video)}"
    assert partial.content == video[limit - 2 : limit + 4]
    assert client.get(url, headers={"Range": "bytes=-4"}).content == video[-4:]
    assert client.get(url, headers={"Range": f"bytes={len(video)}-"}).status_code == 416

    for invalid_url in ["https://example.com/video", "https://youtu.be/invalid"]:
        invalid = client.put(lesson, headers=author, json={"external_video_url": invalid_url})
        assert invalid.status_code == 422
        assert client.get(url).content == video
    failed_file = client.put(
        resource, headers={**author, "Content-Type": "video/mp4"}, content=b"not an mp4"
    )
    assert failed_file.status_code == 415
    assert client.get(url).content == video
    changed = client.put(
        lesson, headers=author, json={"external_video_url": "https://youtu.be/M7lc1UVf-VE"}
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["resource_url"] is None
    assert client.get(url).status_code == 404
    assert client.get(current["materials"][0]["resource_url"]).status_code == 200

    assert client.delete(course, headers=author).status_code == 204
    sessions = client.app.dependency_overrides[get_db]()
    with next(sessions) as db:
        assert db.query(LessonResourceFile).count() == 0
        assert db.query(LessonResourceChunk).count() == 0
    sessions.close()


@pytest.mark.parametrize("account_type", ["learner", "author"])
def test_email_password_reset_accepts_new_password_and_rejects_reused_link(
    client, monkeypatch, account_type
):
    register(client, "reset-user@example.com", account_type)
    sent_messages = []

    class FakeSMTP:
        def __init__(self, *_args, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def starttls(self):
            return None

        def login(self, *_args):
            return None

        def send_message(self, message):
            sent_messages.append(message)

    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USERNAME", "studyflow@example.com")
    monkeypatch.setenv("SMTP_PASSWORD", "test-app-password")
    monkeypatch.setenv("SMTP_FROM", "Old Sender <studyflow@example.com>")
    monkeypatch.setenv("FRONTEND_BASE_URL", "https://studyflow-web-1hab.vercel.app")
    monkeypatch.setattr(email_delivery.smtplib, "SMTP", FakeSMTP)

    request = client.post(
        "/auth/password-reset/request",
        headers={"Origin": "https://scholward-academy.vercel.app"},
        json={"email": "reset-user@example.com"},
    )
    assert request.status_code == 200, request.text
    assert len(sent_messages) == 1

    message = sent_messages[0]
    assert message["Subject"] == "Reset your SCHOLWARD Academy password"
    (sender,) = message["From"].addresses
    assert sender.display_name == "SCHOLWARD Academy"
    assert sender.addr_spec == "studyflow@example.com"
    assert "SCHOLWARD Academy" in message.get_content()
    reset_url = re.search(r"https?://\S+", message.get_content()).group(0)
    assert urlparse(reset_url).hostname == "scholward-academy.vercel.app"
    params = parse_qs(urlparse(reset_url).query)
    assert params["account_type"] == [account_type]
    reset_token = params["token"][0]
    reset = client.post(
        "/auth/password-reset/confirm",
        json={"token": reset_token, "new_password": "reset-password-43"},
    )
    assert reset.status_code == 200, reset.text
    assert reset.json()["account_type"] == account_type

    old_password = client.post(
        "/auth/login",
        json={
            "email": "reset-user@example.com",
            "password": "correct-horse-42",
            "account_type": account_type,
        },
    )
    new_password = client.post(
        "/auth/login",
        json={
            "email": "reset-user@example.com",
            "password": "reset-password-43",
            "account_type": account_type,
        },
    )
    assert old_password.status_code == 401
    assert new_password.status_code == 200

    reused_link = client.post(
        "/auth/password-reset/confirm",
        json={"token": reset_token, "new_password": "another-password-44"},
    )
    assert reused_link.status_code == 400


@pytest.mark.parametrize("video", [False, True])
def test_required_ai_assignment_and_quiz_unlock_the_next_lesson(client, monkeypatch, video):
    register(client, "sequence-author@example.com", "author")
    register(client, "sequence-learner@example.com")
    author = login(client, "sequence-author@example.com", "author")
    learner = login(client, "sequence-learner@example.com")
    course = f"/courses/{create_course(client, author)['id']}"
    first, second = [
        client.post(
            f"{course}/lessons",
            headers=author,
            json={
                "title": f"Lesson {position}",
                "content": "Course material",
                "position": position,
            },
        ).json()["id"]
        for position in (1, 2)
    ]
    if video:
        upload = client.put(
            f"{course}/lessons/{first}/resource",
            headers={**author, "Content-Type": "video/mp4"},
            content=b"\x00\x00\x00\x18ftypmp42" + b"test-video-content",
        )
        assert upload.status_code == 200
    assignment = f"{course}/lessons/{first}/assignment"
    quiz = f"{course}/lessons/{first}/quiz"
    rules = {
        "title": "Practice addition",
        "instructions": "What is two plus two?",
        "max_score": 10,
        "required": True,
        "grading_criteria": "A correct answer is four.",
    }
    assert client.put(assignment, headers=author, json=rules).status_code == 200
    created = client.post(
        quiz,
        headers=author,
        json={
            "title": "Addition quiz",
            "questions": [
                {"prompt": "Three plus one?", "choices": ["Four", "Five"], "correct_index": 0},
            ],
        },
    )
    assert created.status_code == 201
    assert client.post(f"{course}/publish", headers=author).status_code == 200
    assert client.post(f"{course}/enroll", headers=learner).status_code == 201

    def grade(_instructions, _criteria, answer, _max_score, language):
        if answer == "retry":
            raise AIProviderError("Test grading provider unavailable")
        assert language == "uz"
        return (10 if answer == "four" else 0, "To‘g‘ri javob: to‘rt.", answer == "four")

    monkeypatch.setattr("app.routers.assignments.grade_assignment", grade)
    submission_url = f"{assignment}/submissions"

    def quiz_status():
        return client.get(f"{course}/lessons", headers=learner).json()[0]["quiz_status"]

    assert quiz_status() == "lesson_incomplete"
    assert client.get(quiz, headers=learner).status_code == 409
    assert client.post(submission_url, headers=learner, json={"answer": "four"}).status_code == 409
    complete_second = f"{course}/progress/lessons/{second}/complete"
    assert client.post(complete_second, headers=learner).status_code == 409
    locked = client.get(f"{course}/lessons", headers=learner).json()[1]
    assert locked["locked"] and not locked["content"]
    if video:
        current_time = datetime(2026, 12, 1, tzinfo=timezone.utc)

        class PlaybackClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return current_time.astimezone(tz) if tz else current_time.replace(tzinfo=None)

        monkeypatch.setattr(progress_router, "datetime", PlaybackClock)
        watch_url = f"{course}/progress/lessons/{first}/video-watch"

        def watch(position, ended=False):
            return client.post(
                watch_url,
                headers=learner,
                json={"position_seconds": position, "duration_seconds": 40, "ended": ended},
            ).json()

        assert not watch(0)["can_complete"]
        assert not watch(40, True)["can_complete"]
        assert quiz_status() == "lesson_incomplete"
        assert (
            client.post(f"{course}/progress/lessons/{first}/complete", headers=learner).status_code
            == 409
        )
        watch(0)
        current_time += timedelta(seconds=40)
        assert watch(40, True)["can_complete"]
    assert (
        client.post(f"{course}/progress/lessons/{first}/complete", headers=learner).status_code
        == 200
    )
    assert (
        client.get(assignment, headers=author).json()["grading_criteria"]
        == rules["grading_criteria"]
    )
    assert client.get(assignment, headers=learner).json()["grading_criteria"] is None
    assert quiz_status() == "assignment_pending"
    assert client.get(quiz, headers=learner).status_code == 409
    retry = client.post(submission_url, headers=learner, json={"answer": "retry"})
    assert retry.status_code == 200 and retry.json()["status"] == "ai_unavailable"
    saved = client.get(assignment, headers=learner).json()["my_submission"]
    assert saved["answer"] == "retry" and saved["score"] is None and saved["passed"] is None
    assert saved["status"] == "ai_unavailable"
    wrong = client.post(submission_url, headers=learner, json={"answer": "five"})
    assert wrong.status_code == 200 and wrong.json()["score"] == 0
    assert quiz_status() == "ready"
    assert client.get(quiz, headers=learner).status_code == 200
    question_id = created.json()["questions"][0]["id"]
    attempt = client.post(
        f"{quiz}/attempts",
        headers=learner,
        json={"answers": [{"question_id": question_id, "selected_index": 0}]},
    )
    assert attempt.status_code == 201 and attempt.json()["passed"]
    assert client.post(complete_second, headers=learner).status_code == 409
    passed = client.post(submission_url, headers=learner, json={"answer": "four"}).json()
    assert passed["score"] == 10 and "to‘rt" in passed["feedback"]
    assert not client.get(f"{course}/lessons", headers=learner).json()[1]["locked"]
    assert client.post(complete_second, headers=learner).status_code == 200


def test_failed_quiz_locks_previously_completed_lesson_and_its_media(client):
    register(client, "relock-author@example.com", "author")
    register(client, "relock-learner@example.com")
    author = login(client, "relock-author@example.com", "author")
    learner = login(client, "relock-learner@example.com")
    course = f"/courses/{create_course(client, author)['id']}"
    first, second = [
        client.post(
            f"{course}/lessons",
            headers=author,
            json={"title": f"Lesson {i}", "content": f"Lesson {i} content", "position": i},
        ).json()["id"]
        for i in (1, 2)
    ]
    pdf_headers = {**author, "Content-Type": "application/pdf"}
    upload = client.put(
        f"{course}/lessons/{second}/resource", headers=pdf_headers, content=b"%PDF-1.4 main"
    )
    assert upload.status_code == 200
    uploaded_material = client.post(
        f"{course}/lessons/{second}/materials?title=Notes",
        headers=pdf_headers,
        content=b"%PDF-1.4 notes",
    )
    assert uploaded_material.status_code == 201
    assert client.post(f"{course}/publish", headers=author).status_code == 200
    assert client.post(f"{course}/enroll", headers=learner).status_code == 201
    first_complete = f"{course}/progress/lessons/{first}/complete"
    second_complete = f"{course}/progress/lessons/{second}/complete"
    assert client.post(first_complete, headers=learner).status_code == 200
    assert client.post(second_complete, headers=learner).status_code == 200
    unlocked = client.get(f"{course}/lessons", headers=learner).json()[1]
    saved_urls = [unlocked["resource_url"], unlocked["materials"][0]["resource_url"]]
    assert all(client.get(url).status_code == 200 for url in saved_urls)

    # The author's newly added quiz applies even to learners with old completion records.
    quiz = f"{course}/lessons/{first}/quiz"
    created = client.post(
        quiz,
        headers=author,
        json={
            "title": "First lesson quiz",
            "questions": [
                {"prompt": "Three plus one?", "choices": ["Four", "Five"], "correct_index": 0},
            ],
        },
    )
    assert created.status_code == 201
    question_id = created.json()["questions"][0]["id"]

    def answer(choice):
        return client.post(
            f"{quiz}/attempts",
            headers=learner,
            json={"answers": [{"question_id": question_id, "selected_index": choice}]},
        )

    failed = answer(1)
    assert failed.status_code == 201 and not failed.json()["passed"]
    locked = client.get(f"{course}/lessons", headers=learner).json()[1]
    assert locked["locked"] and locked["content"] == ""
    assert locked["resource_url"] is None and not locked["materials"]
    assert client.post(second_complete, headers=learner).status_code == 409
    assert all(client.get(url).status_code == 409 for url in saved_urls)
    assert client.get(upload.json()["resource_url"]).status_code == 200

    assert client.post(first_complete, headers=learner).status_code == 200
    assert client.get(f"{course}/lessons", headers=learner).json()[1]["locked"]
    passed = answer(0)
    assert passed.status_code == 201 and passed.json()["passed"]
    restored = client.get(f"{course}/lessons", headers=learner).json()[1]
    assert not restored["locked"] and restored["content"] == "Lesson 2 content"
    assert all(client.get(url).status_code == 200 for url in saved_urls)
