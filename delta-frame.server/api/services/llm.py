from api.models import DefectAnalysis


def generate_neutral_draft(analysis: DefectAnalysis) -> dict:
    """Return a neutral, unapproved description placeholder."""
    return {
        "defect_id": analysis.id,
        "description": (
            "[Placeholder] Visual comparison summary pending Vision LLM integration."
        ),
        "is_approved_by_human": False,
    }
