import csv
from datetime import date
from io import StringIO
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken

from api.models import InspectionSession, Tool
from api.services import tools as tool_service

def resolve_tool_maintenance(tool: Tool, *, notes: str = "") -> Tool:
    """Return a MAINTENANCE tool to AVAILABLE once camera angles are verified."""
    if tool.status != "MAINTENANCE":
        raise ValidationError(
            "Tool must be in MAINTENANCE status to resolve maintenance.",
            code="tool_not_in_maintenance",
        )
    if not tool.camera_angles.exists():
        raise ValidationError(
            "Tool must have at least one configured camera angle before reactivation.",
            code="missing_camera_angles",
        )

    tool.status = "AVAILABLE"
    update_fields = ["status"]
    if notes:
        tool.notes = notes
        update_fields.append("notes")
    tool.save(update_fields=update_fields)
    return tool_service.get_tool_by_id(tool.id)

def get_inspection_report(
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    tool_id: UUID | None = None,
    conclusion: str | None = None,
) -> list[dict]:
    """Query filtered inspection sessions with telemetry pass ratios and approved defect counts."""
    queryset = (
        InspectionSession.objects.select_related("tool", "inspector", "worker")
        .annotate(
            total_photos=Count("photos", distinct=True),
            valid_telemetry_photos=Count(
                "photos",
                filter=Q(photos__is_telemetry_valid=True),
                distinct=True,
            ),
            approved_defects_count=Count(
                "defect_analyses",
                filter=Q(defect_analyses__is_approved_by_human=True),
                distinct=True,
            ),
        )
        .order_by("-created_at")
    )

    if date_from is not None:
        queryset = queryset.filter(created_at__date__gte=date_from)
    if date_to is not None:
        queryset = queryset.filter(created_at__date__lte=date_to)
    if tool_id is not None:
        queryset = queryset.filter(tool_id=tool_id)
    if conclusion is not None:
        queryset = queryset.filter(conclusion=conclusion)

    rows: list[dict] = []
    for session in queryset:
        rows.append(
            {
                "session_id": session.id,
                "tool_id": session.tool_id,
                "tool_qr_code": session.tool.qr_code,
                "tool_name": session.tool.name,
                "inspector_username": session.inspector.username,
                "worker_username": session.worker.username if session.worker else "",
                "session_type": session.session_type,
                "status": session.status,
                "conclusion": session.conclusion,
                "created_at": session.created_at,
                "valid_telemetry_photos": session.valid_telemetry_photos,
                "total_photos": session.total_photos,
                "approved_defects_count": session.approved_defects_count,
            }
        )
    return rows

def render_inspection_report_csv(rows: list[dict]) -> str:
    """Serialize inspection report rows into a UTF-8 CSV string."""
    buffer = StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "session_id",
            "tool_qr_code",
            "tool_name",
            "inspector",
            "worker",
            "session_type",
            "status",
            "conclusion",
            "created_at",
            "telemetry_valid_ratio",
            "approved_defects_count",
        ]
    )
    for row in rows:
        ratio = f"{row['valid_telemetry_photos']}/{row['total_photos']}"
        writer.writerow(
            [
                str(row["session_id"]),
                row["tool_qr_code"],
                row["tool_name"],
                row["inspector_username"],
                row["worker_username"],
                row["session_type"],
                row["status"],
                row["conclusion"],
                row["created_at"].isoformat(),
                ratio,
                row["approved_defects_count"],
            ]
        )
    return buffer.getvalue()

def get_system_health(*, purge_expired_tokens: bool = False) -> dict:
    """Check database connectivity, media storage usage, and expired JWT blacklist tokens."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        database_connected = True
    except DatabaseError:
        database_connected = False

    media_root = Path(settings.MEDIA_ROOT)
    media_file_count = 0
    total_bytes = 0
    if media_root.exists():
        for entry in media_root.rglob("*"):
            if entry.is_file():
                media_file_count += 1
                total_bytes += entry.stat().st_size

    expired_qs = OutstandingToken.objects.filter(expires_at__lt=timezone.now())
    expired_tokens_count = expired_qs.count()
    purged_tokens_count = 0

    if purge_expired_tokens and expired_tokens_count > 0:
        purged_tokens_count = expired_tokens_count
        expired_qs.delete()
        expired_tokens_count = 0

    return {
        "database_connected": database_connected,
        "media_file_count": media_file_count,
        "media_storage_mb": round(total_bytes / (1024 * 1024), 4),
        "expired_tokens_count": expired_tokens_count,
        "purged_tokens_count": purged_tokens_count,
        "checked_at": timezone.now(),
    }