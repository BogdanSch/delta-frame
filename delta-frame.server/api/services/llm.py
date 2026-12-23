import json
import mimetypes

from django.conf import settings
from django.core.exceptions import ValidationError
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from api.exceptions import VisionLLMUnavailableError
from api.models import DefectAnalysis, PhotoRecord

SYSTEM_PROMPT = """
    You are an objective industrial equipment inspection assistant for DeltaFrame platform.
    Compare the baseline (before) image and the return (after) image of a tool.
    Write a concise, neutral, factual summary describing ONLY observable physical differences (e.g., scratches, dents, chips, cracks, missing parts, or surface residue).
    Do not speculate about blame, fault, or who caused any damage.
    If telemetry validity is false, include a brief neutral note that capture distanceor ambient lighting deviated from calibration targets.
"""

def read_image_bytes(photo: PhotoRecord) -> tuple[bytes, str]:
    try:
        with photo.image_file.open("rb") as fh:
            data = fh.read()
    except OSError as exc:
        raise ValidationError(
            "Unable to open inspection image file for Vision LLM analysis.",
            code="missing_image_file",
        ) from exc

    mime_type, _ = mimetypes.guess_type(photo.image_file.name or "")
    return data, mime_type or "image/jpeg"

def build_telemetry_prompt(analysis: DefectAnalysis) -> str:
    before = analysis.before_photo
    after = analysis.after_photo
    context = {
        "camera_angle": analysis.angle.name,
        "difference_index": analysis.difference_index,
        "bounding_boxes": analysis.bounding_boxes,
        "before_telemetry": {
            "measured_distance_cm": before.measured_distance_cm,
            "measured_lux": before.measured_lux,
            "is_telemetry_valid": before.is_telemetry_valid,
        },
        "after_telemetry": {
            "measured_distance_cm": after.measured_distance_cm,
            "measured_lux": after.measured_lux,
            "is_telemetry_valid": after.is_telemetry_valid,
        },
    }
    return (
        "Image 1 is the baseline (ISSUANCE) capture and Image 2 is the return (RETURN) capture.\n"
        f"Structured telemetry context:\n{json.dumps(context, indent=2)}\n\n"
        "Provide a neutral 2-4 sentence physical condition summary."
    )

def generate_neutral_draft(analysis: DefectAnalysis) -> dict:
    """Generate an unapproved neutral defect description using Gemini Vision or mock mode."""
    if analysis.is_approved_by_human:
        raise ValidationError(
            "Approved defect analyses cannot be regenerated.",
            code="defect_already_approved",
        )

    if settings.VISION_LLM_MOCK_MODE or len(settings.GEMINI_API_KEY) == 0:
        telemetry_valid = (
            analysis.before_photo.is_telemetry_valid
            and analysis.after_photo.is_telemetry_valid
        )
        telemetry_note = (
            ""
            if telemetry_valid
            else " Note: capture telemetry deviated from calibrated distance or lux tolerances."
        )
        description = (
            f"Automated visual comparison for angle '{analysis.angle.name}' measured a "
            f"difference index of {analysis.difference_index:.4f} across "
            f"{len(analysis.bounding_boxes)} localized region(s).{telemetry_note}"
        )
    else:
        before_bytes, before_mime = read_image_bytes(analysis.before_photo)
        after_bytes, after_mime = read_image_bytes(analysis.after_photo)

        client = genai.Client(api_key=settings.GEMINI_API_KEY)
        before_part = types.Part.from_bytes(data=before_bytes, mime_type=before_mime)
        after_part = types.Part.from_bytes(data=after_bytes, mime_type=after_mime)
        prompt = build_telemetry_prompt(analysis)

        try:
            response = client.models.generate_content(
                model=settings.GEMINI_VISION_MODEL,
                contents=[before_part, after_part, prompt],
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    temperature=0.2,
                ),
            )
        except genai_errors.APIError as exc:
            raise VisionLLMUnavailableError(
                f"Gemini Vision request failed: {exc}"
            ) from exc

        description = (response.text or "").strip()
        if not description:
            raise VisionLLMUnavailableError(
                "Gemini Vision returned an empty description."
            )

    analysis.description = description
    analysis.is_approved_by_human = False
    analysis.save(update_fields=["description", "is_approved_by_human"])

    return {
        "defect_id": analysis.id,
        "description": analysis.description,
        "is_approved_by_human": analysis.is_approved_by_human,
    }
