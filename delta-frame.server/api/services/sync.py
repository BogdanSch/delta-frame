from datetime import timedelta
from typing import Mapping

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from api.models import CameraAngle, DefectAnalysis, InspectionSession, Tool, User
from api.services import photos as photo_service
from api.services import sessions as session_service

@transaction.atomic
def batch_sync_session(
    *,
    manifest: dict,
    files: Mapping[str, UploadedFile],
    inspector: User,
) -> dict:
    """Atomically ingest an offline session manifest along with its multipart photo files."""
    tool = Tool.objects.get(id=manifest["tool_id"])
    worker = (
        User.objects.get(id=manifest["worker_id"])
        if manifest.get("worker_id") is not None
        else None
    )

    photo_items = manifest.get("photos", [])
    for item in photo_items:
        file_field = item["file_field"]
        if file_field not in files:
            raise ValidationError(
                f"Missing uploaded photo file for field '{file_field}'.",
                code="missing_photo_file",
            )

    session, _ = session_service.create_or_sync_session(
        session_id=manifest["id"],
        tool=tool,
        inspector=inspector,
        worker=worker,
        session_type=manifest["session_type"],
        created_at=manifest["created_at"],
    )

    synced_photos_count = 0
    created_defects_count = 0
    for item in photo_items:
        angle = CameraAngle.objects.get(id=item["angle_id"])
        existed_before = (
            session.session_type == "RETURN"
            and DefectAnalysis.objects.filter(session=session, angle=angle).exists()
        )
        photo_service.record_photo(
            photo_id=item.get("id"),
            session=session,
            angle=angle,
            image_file=files[item["file_field"]],
            source_device=item["source_device"],
            measured_distance_cm=item["measured_distance_cm"],
            measured_lux=item["measured_lux"],
            timestamp=item.get("timestamp"),
        )
        synced_photos_count += 1
        if (
            session.session_type == "RETURN"
            and not existed_before
            and DefectAnalysis.objects.filter(session=session, angle=angle).exists()
        ):
            created_defects_count += 1

    if manifest.get("complete"):
        session_service.complete_session(
            session,
            conclusion=manifest.get("conclusion"),
        )

    full_session = session_service.get_session_by_id(session.id)
    return {
        "session": full_session,
        "synced_photos_count": synced_photos_count,
        "created_defects_count": created_defects_count,
    }

def get_sync_status(
    *,
    requesting_user: User,
    station_id: int | None = None,
) -> dict:
    """Return per-station sync heartbeat, UTC server time, and overdue status."""
    target_station = (
        User.objects.get(pk=station_id) if station_id is not None else requesting_user
    )

    last_synced_at = (
        InspectionSession.objects.filter(
            inspector=target_station,
            status__in=["SYNCED", "COMPLETED"],
        )
        .aggregate(last_sync=Max("created_at"))
        .get("last_sync")
    )

    server_time = timezone.now()
    threshold_hours = settings.SYNC_OVERDUE_THRESHOLD_HOURS
    is_overdue = (
        last_synced_at is not None
        and (server_time - last_synced_at) > timedelta(hours=threshold_hours)
    )

    return {
        "station_id": target_station.id,
        "station_username": target_station.username,
        "server_time": server_time,
        "overdue_threshold_hours": threshold_hours,
        "last_synced_at": last_synced_at,
        "is_overdue": is_overdue,
    }
