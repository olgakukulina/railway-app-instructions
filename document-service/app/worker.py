"""RabbitMQ worker: TASK_CREATED → parse → PARSED / FAILED."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from app.messaging import base_event, connect_with_retry, consume_queue, publish_event
from app.converters import ensure_docx
from app.extraction.drawings import extract_docx_images, render_drawings
from app.extraction.profiles import known_track_numbers, read_track_profiles
from app.extraction.source_parts import extract_source_part
from app.pipeline import parse_tech_passport
from app.storage import (
    build_drawing_object_key,
    build_parsed_object_key,
    create_minio_client,
    download_bytes,
    upload_file,
    upload_json,
)

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("document-worker")

SOURCE_BUCKET = os.getenv("MINIO_SOURCE_BUCKET", "source-documents")
PARSED_BUCKET = os.getenv("MINIO_PARSED_BUCKET", "parsed-json")
TASK_EXCHANGE = os.getenv("RABBITMQ_TASK_EXCHANGE", "task.exchange")
STATUS_RK = os.getenv("RABBITMQ_STATUS_RK", "task.status")
PARSE_QUEUE = os.getenv("RABBITMQ_PARSE_QUEUE", "document.parse.queue")


def _publish_status(event: dict) -> None:
    connection = connect_with_retry()
    try:
        channel = connection.channel()
        publish_event(channel, TASK_EXCHANGE, STATUS_RK, event)
    finally:
        connection.close()


def _upload_drawings(minio, task_id: str, pdf_path: str, tmpdir: str) -> list[dict]:
    try:
        drawings = render_drawings(pdf_path, tmpdir)
    except Exception:  # noqa: BLE001
        log.exception("Drawing extraction failed taskId=%s", task_id)
        return []
    for drawing in drawings:
        path = drawing.pop("path")
        key = build_drawing_object_key(task_id, Path(path).name)
        upload_file(minio, PARSED_BUCKET, key, path, "image/png")
        drawing.update(bucket=PARSED_BUCKET, object_key=key)
    log.info("Drawings taskId=%s: %s", task_id, [(d["kind"], d["page"]) for d in drawings])
    return drawings


def _upload_embedded_images(minio, task_id: str, docx_path: str, tmpdir: str) -> list[dict]:
    try:
        drawings = extract_docx_images(docx_path, tmpdir)
    except Exception:  # noqa: BLE001
        log.exception("Embedded image extraction failed taskId=%s", task_id)
        return []
    for drawing in drawings:
        path = drawing.pop("path")
        key = build_drawing_object_key(task_id, Path(path).name)
        upload_file(minio, PARSED_BUCKET, key, path, "image/png")
        drawing.update(bucket=PARSED_BUCKET, object_key=key)
    log.info("Embedded images taskId=%s: %s", task_id, [(d["kind"], d["page"]) for d in drawings])
    return drawings


def _read_profiles(task_id: str, pdf_path: str, parsed: dict) -> list[dict]:
    pages = [d["page"] for d in parsed.get("drawings") or [] if d.get("kind") == "profile"]
    if not pages:
        return []
    started = time.monotonic()
    try:
        profiles = read_track_profiles(pdf_path, pages, known_track_numbers(parsed))
    except Exception:  # noqa: BLE001
        log.exception("Profile reading failed taskId=%s", task_id)
        return []
    log.info(
        "Profiles taskId=%s in %.0fs: %s", task_id, time.monotonic() - started,
        [(p["page"], p["paths"], len(p["segments"]), p["used_ocr"]) for p in profiles],
    )
    return profiles


def _missing_parts(parsed: dict) -> list[str]:
    kinds = {item.get("kind") for item in parsed.get("drawings") or []}
    missing = []
    if "plan" not in kinds:
        missing.append("plan")
    if "profile" not in kinds:
        missing.append("profile")
    return missing


def handle_task_created(event: dict) -> None:
    event_type = event.get("eventType")
    if event_type not in ("TASK_CREATED", "DOCUMENT_UPLOADED"):
        log.warning("Skip unexpected eventType=%s", event_type)
        return

    task_id = str(event["taskId"])
    object_key = event.get("minioObjectKey")
    original_name = event.get("originalFileName") or "document.pdf"

    if not object_key:
        raise ValueError("minioObjectKey is required")

    _publish_status(base_event("PARSING_STARTED", task_id))

    minio = create_minio_client()
    file_bytes = download_bytes(minio, SOURCE_BUCKET, object_key)
    suffix = Path(original_name).suffix.lower() or Path(object_key).suffix.lower() or ".pdf"

    with tempfile.TemporaryDirectory(prefix="tp_worker_") as tmpdir:
        local_path = Path(tmpdir) / f"source{suffix}"
        local_path.write_bytes(file_bytes)
        converted_docx = None
        if suffix == ".doc":
            converted_docx = ensure_docx(
                str(local_path), workdir=str(Path(tmpdir) / "converted_docx")
            )
        parsed = parse_tech_passport(
            str(local_path),
            original_filename=original_name,
            converted_docx_path=converted_docx,
        )
        if suffix == ".pdf":
            parsed["drawings"] = _upload_drawings(minio, task_id, str(local_path), tmpdir)
            parsed["profiles"] = _read_profiles(task_id, str(local_path), parsed)
        elif suffix in (".doc", ".docx"):
            source_docx = converted_docx or str(local_path)
            parsed["drawings"] = _upload_embedded_images(minio, task_id, source_docx, tmpdir)
            parsed["profiles"] = []
        else:
            parsed["drawings"] = []
            parsed["profiles"] = []

    payload = json.dumps(parsed, ensure_ascii=False, indent=2).encode("utf-8")
    parsed_key = build_parsed_object_key(task_id)
    upload_json(minio, PARSED_BUCKET, parsed_key, payload)

    _publish_status(
        base_event(
            "PARSED", task_id,
            parsedContentObjectKey=parsed_key,
            missingParts=_missing_parts(parsed),
        )
    )
    log.info("Parsed taskId=%s → %s", task_id, parsed_key)


def handle_source_parts_uploaded(event: dict) -> None:
    task_id = str(event["taskId"])
    parsed_key = event.get("parsedContentObjectKey")
    raw_parts = event.get("parts") or []
    if not parsed_key:
        raise ValueError("parsedContentObjectKey is required")

    minio = create_minio_client()
    parsed = json.loads(download_bytes(minio, PARSED_BUCKET, parsed_key).decode("utf-8"))
    known_tracks = known_track_numbers(parsed)
    drawings = list(parsed.get("drawings") or [])
    profiles = list(parsed.get("profiles") or [])
    negative_pages = [
        int(item.get("page") or 0)
        for item in drawings
        if int(item.get("page") or 0) < 0
    ]
    next_page = min(negative_pages, default=0) - 1

    with tempfile.TemporaryDirectory(prefix="tp_parts_") as tmpdir:
        for raw_part in raw_parts:
            kind = str(raw_part.get("kind") or "").strip().lower()
            object_key = raw_part.get("objectKey")
            if kind not in ("plan", "profile") or not object_key:
                log.warning("Skip invalid source part: taskId=%s part=%s", task_id, raw_part)
                continue

            file_name = str(raw_part.get("fileName") or Path(object_key).name)
            old_pages = {
                int(item.get("page") or 0)
                for item in drawings
                if item.get("kind") == kind
            }
            drawings = [item for item in drawings if item.get("kind") != kind]
            profiles = [
                item for item in profiles
                if int(item.get("page") or 0) not in old_pages
            ]

            source_bytes = download_bytes(minio, SOURCE_BUCKET, object_key)
            suffix = Path(file_name).suffix.lower() or Path(object_key).suffix.lower()
            local_path = Path(tmpdir) / f"{kind}_{uuid4().hex}{suffix}"
            local_path.write_bytes(source_bytes)

            result = extract_source_part(
                str(local_path),
                kind=kind,
                source_file=file_name,
                out_dir=tmpdir,
                start_page=next_page,
                known_tracks=known_tracks,
            )
            next_page = result["next_page"]

            for drawing in result["drawings"]:
                path = drawing.pop("path")
                key = build_drawing_object_key(task_id, Path(path).name)
                upload_file(minio, PARSED_BUCKET, key, path, "image/png")
                drawing.update(bucket=PARSED_BUCKET, object_key=key)
                drawings.append(drawing)
            profiles.extend(result["profiles"])
            log.info(
                "Source part processed taskId=%s kind=%s file=%s drawings=%s profiles=%s",
                task_id, kind, file_name, len(result["drawings"]), len(result["profiles"]),
            )

    parsed["drawings"] = drawings
    parsed["profiles"] = profiles
    # Slope review is prepared only after source parts are complete.
    parsed.pop("slope_review", None)
    payload = json.dumps(parsed, ensure_ascii=False, indent=2).encode("utf-8")
    upload_json(minio, PARSED_BUCKET, parsed_key, payload)
    _publish_status(
        base_event(
            "PARSED", task_id,
            parsedContentObjectKey=parsed_key,
            missingParts=_missing_parts(parsed),
        )
    )
    log.info("Source parts updated taskId=%s → %s", task_id, parsed_key)


def handle_with_failure(event: dict) -> None:
    task_id = str(event.get("taskId") or "")
    try:
        if event.get("eventType") == "SOURCE_PARTS_UPLOADED":
            handle_source_parts_uploaded(event)
        else:
            handle_task_created(event)
    except Exception as exc:  # noqa: BLE001
        log.exception("Document processing failed taskId=%s", task_id)
        if task_id:
            _publish_status(
                base_event("FAILED", task_id, errorMessage=str(exc)[:2000])
            )
        raise


def main() -> None:
    log.info("Document worker starting, queue=%s", PARSE_QUEUE)
    consume_queue(PARSE_QUEUE, handle_with_failure)


if __name__ == "__main__":
    main()
