from uuid import UUID

import cv2
import numpy as np
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import QuerySet
from skimage.metrics import structural_similarity
from api.models import CameraAngle, DefectAnalysis, InspectionSession, PhotoRecord

def validate_difference_index(difference_index: float) -> None:
    if not (0.0 <= difference_index <= 1.0):
        raise ValidationError(
            "difference_index must be between 0.0 and 1.0.",
            code="invalid_difference_index",
        )

def read_grayscale(image_field) -> np.ndarray:
    try:
        with image_field.open("rb") as fh:
            raw_bytes = fh.read()
    except OSError as exc:
        raise ValidationError(
            "Unable to open inspection image file.",
            code="missing_image_file",
        ) from exc

    arr = np.frombuffer(raw_bytes, dtype=np.uint8)
    gray = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
    if gray is None:
        raise ValidationError(
            "Unable to decode inspection image file.",
            code="invalid_image",
        )
    return gray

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
    description: str = "",
    bounding_boxes: list[dict] | None = None,
) -> DefectAnalysis:
    try:
        session = InspectionSession.objects.select_related("tool").get(id=session_id)
        angle = CameraAngle.objects.get(id=angle_id)
        before_photo = PhotoRecord.objects.select_related("session").get(
            id=before_photo_id
        )
        after_photo = PhotoRecord.objects.select_related("session").get(
            id=after_photo_id
        )
    except (
        InspectionSession.DoesNotExist,
        CameraAngle.DoesNotExist,
        PhotoRecord.DoesNotExist,
    ) as exc:
        raise ValidationError(
            "One or more referenced resources (session, angle, before_photo, after_photo) do not exist.",
            code="related_resource_not_found",
        ) from exc

    if angle.tool_id != session.tool_id:
        raise ValidationError(
            "Camera angle does not belong to the inspection session tool.",
            code="angle_tool_mismatch",
        )

    if before_photo.angle_id != angle.id or after_photo.angle_id != angle.id:
        raise ValidationError(
            "Both before_photo and after_photo must match the specified camera angle.",
            code="photo_angle_mismatch",
        )

    if (
        before_photo.session.tool_id != session.tool_id
        or after_photo.session_id != session.id
    ):
        raise ValidationError(
            "after_photo must belong to this session and before_photo must belong to the same tool.",
            code="photo_session_mismatch",
        )

    if DefectAnalysis.objects.filter(session=session, angle=angle).exists():
        raise ValidationError(
            "A defect analysis already exists for this session and camera angle.",
            code="duplicate_session_angle_analysis",
        )

    if hasattr(after_photo, "analysis_as_after"):
        raise ValidationError(
            "The specified after_photo is already linked to another defect analysis.",
            code="after_photo_already_analyzed",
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
    """Compute SSIM dissimilarity and normalized defect bounding boxes for a DefectAnalysis."""
    if analysis.is_approved_by_human:
        raise ValidationError(
            "Approved defect analyses cannot be recomputed.",
            code="defect_already_approved",
        )

    before_gray = read_grayscale(analysis.before_photo.image_file)
    after_gray = read_grayscale(analysis.after_photo.image_file)

    height, width = before_gray.shape[:2]
    if after_gray.shape[:2] != (height, width):
        interp = (
            cv2.INTER_AREA
            if (after_gray.shape[0] > height or after_gray.shape[1] > width)
            else cv2.INTER_LINEAR
        )
        after_gray = cv2.resize(after_gray, (width, height), interpolation=interp)

    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    before_proc = cv2.GaussianBlur(clahe.apply(before_gray), (5, 5), sigmaX=1.0)
    after_proc = cv2.GaussianBlur(clahe.apply(after_gray), (5, 5), sigmaX=1.0)

    min_dim = min(height, width)
    win_size = 7 if min_dim >= 7 else max(3, min_dim if min_dim % 2 == 1 else min_dim - 1)
    ssim_score, ssim_map = structural_similarity(
        before_proc,
        after_proc,
        full=True,
        data_range=255,
        win_size=win_size,
    )

    difference_index = round(float(np.clip(1.0 - float(ssim_score), 0.0, 1.0)), 4)

    dissim = np.clip((1.0 - ssim_map) * 255.0, 0.0, 255.0).astype(np.uint8)
    otsu_thresh, _ = cv2.threshold(
        dissim, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU
    )
    effective_thresh = max(
        float(otsu_thresh), float(settings.CV_DIFF_FLOOR_THRESHOLD)
    )
    _, binary_mask = cv2.threshold(
        dissim, effective_thresh, 255, cv2.THRESH_BINARY
    )

    kernel = np.ones((3, 3), dtype=np.uint8)
    binary_mask = cv2.morphologyEx(binary_mask, cv2.MORPH_CLOSE, kernel)
    binary_mask = cv2.morphologyEx(binary_mask, cv2.MORPH_OPEN, kernel)

    contours, _ = cv2.findContours(
        binary_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
    )
    min_contour_area = settings.CV_MIN_CONTOUR_AREA_RATIO * float(width * height)

    bounding_boxes: list[dict] = []
    for contour in contours:
        if cv2.contourArea(contour) < min_contour_area:
            continue
        x, y, bw, bh = cv2.boundingRect(contour)
        region = dissim[y : y + bh, x : x + bw]
        confidence = round(float(np.mean(region) / 255.0), 3) if region.size else 0.0
        bounding_boxes.append(
            {
                "x": round(x / width, 3),
                "y": round(y / height, 3),
                "w": round(bw / width, 3),
                "h": round(bh / height, 3),
                "confidence": confidence,
            }
        )

    analysis.difference_index = difference_index
    analysis.bounding_boxes = bounding_boxes
    analysis.save(update_fields=["difference_index", "bounding_boxes"])

    return {
        "defect_id": analysis.id,
        "difference_index": difference_index,
        "bounding_boxes": bounding_boxes,
    }

def analyze_session_defects(session: InspectionSession) -> dict:
    """Compute CV metrics for all unapproved defect analyses in a RETURN session."""
    if session.session_type != "RETURN":
        raise ValidationError(
            "Only RETURN sessions can be analyzed.",
            code="invalid_session_type",
        )

    analyses = session.defect_analyses.select_related(
        "before_photo", "after_photo", "angle"
    ).all()

    results: list[dict] = []
    skipped_count = 0
    for analysis in analyses:
        if analysis.is_approved_by_human:
            skipped_count += 1
            continue
        results.append(compute_difference_index(analysis))

    return {
        "session_id": session.id,
        "analyzed_count": len(results),
        "skipped_count": skipped_count,
        "results": results,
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