from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import QuerySet
from api.models import CameraAngle, DefectAnalysis, InspectionSession, PhotoRecord

def validate_difference_index(difference_index: float) -> None:
    if not (0.0 <= difference_index <= 1.0):
        raise ValidationError(
            "difference_index must be between 0.0 and 1.0.",
            code="invalid_difference_index",
        )

def list_defects(
    *,
    session_id: UUID | None = None,
    tool_id: UUID | None = None,
    is_approved: bool | None = None,
) -> QuerySet[DefectAnalysis]:
    """List defect analyses filtered by session, tool, or human approval status."""
    queryset = DefectAnalysis.objects.select_related(
        "session__tool", "angle", "before_photo", "after_photo"
    )
    if session_id is not None:
        queryset = queryset.filter(session_id=session_id)
    if tool_id is not None:
        queryset = queryset.filter(session__tool_id=tool_id)
    if is_approved is not None:
        queryset = queryset.filter(is_approved_by_human=is_approved)
    return queryset


def get_defect_by_id(defect_id: UUID) -> DefectAnalysis:
    """Fetch a single defect analysis with related photos, angle, and session."""
    return DefectAnalysis.objects.select_related(
        "session__tool", "angle", "before_photo", "after_photo"
    ).get(pk=defect_id)

@transaction.atomic
def create_defect_analysis(
    *,
    session_id: UUID,
    angle_id: int,
    before_photo_id: UUID,
    after_photo_id: UUID,
    difference_index: float = 0.0,
    description: str = '',
    bounding_boxes: list[dict] | None = None,
) -> DefectAnalysis:
    try:
        session = InspectionSession.objects.select_related('tool').get(id=session_id)
        angle = CameraAngle.objects.get(id=angle_id)
        before_photo = PhotoRecord.objects.select_related('session').get(id=before_photo_id)
        after_photo = PhotoRecord.objects.select_related('session').get(id=after_photo_id)
    except (InspectionSession.DoesNotExist, CameraAngle.DoesNotExist, PhotoRecord.DoesNotExist) as exc:
        raise ValidationError(
            'One or more referenced resources (session, angle, before_photo, after_photo) do not exist.',
            code='related_resource_not_found',
        ) from exc

    if angle.tool_id != session.tool_id:
        raise ValidationError(
            'Camera angle does not belong to the inspection session tool.',
            code='angle_tool_mismatch',
        )

    if before_photo.angle_id != angle.id or after_photo.angle_id != angle.id:
        raise ValidationError(
            'Both before_photo and after_photo must match the specified camera angle.',
            code='photo_angle_mismatch',
        )

    if before_photo.session.tool_id != session.tool_id or after_photo.session_id != session.id:
        raise ValidationError(
            'after_photo must belong to this session and before_photo must belong to the same tool.',
            code='photo_session_mismatch',
        )

    if DefectAnalysis.objects.filter(session=session, angle=angle).exists():
        raise ValidationError(
            'A defect analysis already exists for this session and camera angle.',
            code='duplicate_session_angle_analysis',
        )

    if hasattr(after_photo, 'analysis_as_after'):
        raise ValidationError(
            'The specified after_photo is already linked to another defect analysis.',
            code='after_photo_already_analyzed',
        )

    return DefectAnalysis.objects.create(
        session=session,
        angle=angle,
        before_photo=before_photo,
        after_photo=after_photo,
        difference_index=difference_index,
        description=description,
        bounding_boxes=bounding_boxes or [],
        is_approved_by_human=False,
    )

def compute_difference_index(analysis: DefectAnalysis) -> dict:
    """Return a placeholder CV result without changing stored analysis values."""
    return {
        "defect_id": analysis.id,
        "difference_index": 0.0,
        "bounding_boxes": [],
        "is_placeholder": True,
    }

def analyze_session_defects(session: InspectionSession) -> dict:
    """Return a placeholder analysis result for an inspection session."""
    return {
        "session_id": session.id,
        "analyzed_count": 0,
        "results": [],
    }

def upsert_defect_analysis(
    *,
    session: InspectionSession,
    angle: CameraAngle,
    before_photo: PhotoRecord,
    after_photo: PhotoRecord,
    difference_index: float = 0.0,
    description: str = "",
    bounding_boxes: list | None = None,
) -> DefectAnalysis:
    """Create or update the defect analysis pair for a given (session, angle)."""
    if before_photo.angle_id != angle.id or after_photo.angle_id != angle.id:
        raise ValidationError(
            "Both before_photo and after_photo must belong to the specified angle.",
            code="angle_mismatch",
        )
    validate_difference_index(difference_index)

    analysis, _ = DefectAnalysis.objects.update_or_create(
        session=session,
        angle=angle,
        defaults={
            "before_photo": before_photo,
            "after_photo": after_photo,
            "difference_index": difference_index,
            "description": description,
            "bounding_boxes": [] if bounding_boxes is None else bounding_boxes,
        },
    )
    return analysis

def update_analysis_results(
    analysis: DefectAnalysis,
    *,
    difference_index: float,
    description: str = "",
    bounding_boxes: list | None = None,
) -> DefectAnalysis:
    """Populate CV/LLM comparison metrics on an existing defect analysis."""
    validate_difference_index(difference_index)
    analysis.difference_index = difference_index
    analysis.description = description
    analysis.bounding_boxes = [] if bounding_boxes is None else bounding_boxes
    analysis.save(
        update_fields=["difference_index", "description", "bounding_boxes"]
    )
    return analysis

def approve_defect_analysis(
    analysis: DefectAnalysis,
    *,
    description: str | None = None,
    bounding_boxes: list | None = None,
) -> DefectAnalysis:
    """Apply optional inspector edits and mark the defect analysis as approved."""
    if description is not None:
        analysis.description = description
    if bounding_boxes is not None:
        analysis.bounding_boxes = bounding_boxes
    analysis.is_approved_by_human = True
    analysis.save(
        update_fields=["description", "bounding_boxes", "is_approved_by_human"]
    )
    return analysis

def delete_defect_analysis(analysis: DefectAnalysis) -> None:
    """Delete an unapproved defect analysis; block deletion once approved."""
    if analysis.is_approved_by_human:
        raise ValidationError(
            "Approved defect analyses cannot be deleted.",
            code="analysis_approved",
        )
    analysis.delete()