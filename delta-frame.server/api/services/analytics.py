from django.db.models import Avg, Count, Q
from api.models import DefectAnalysis, InspectionSession, PhotoRecord, Tool

def get_dashboard_summary() -> dict:
    """Compute operational KPIs and telemetry validation analytics in single-pass queries."""
    tools_by_status = {status_key: 0 for status_key, _ in Tool.STATUS_CHOICES}
    for row in Tool.objects.values("status").annotate(total=Count("id")):
        tools_by_status[row["status"]] = row["total"]

    unapproved_defects_count = DefectAnalysis.objects.filter(
        is_approved_by_human=False
    ).count()

    return_stats = InspectionSession.objects.filter(
        session_type="RETURN",
        status="COMPLETED",
    ).aggregate(
        total=Count("id"),
        damaged=Count("id", filter=Q(conclusion="DAMAGED")),
    )
    total_returns = return_stats["total"] or 0
    damaged_returns = return_stats["damaged"] or 0
    damaged_return_rate = round((damaged_returns / max(total_returns, 1)) * 100.0, 2)

    mean_diff = (
        DefectAnalysis.objects.filter(is_approved_by_human=True)
        .aggregate(avg_diff=Avg("difference_index"))
        .get("avg_diff")
    )
    mean_approved_difference_index = round(float(mean_diff or 0.0), 4)

    iot_stats = PhotoRecord.objects.filter(source_device="IOT").aggregate(
        total=Count("id"),
        valid=Count("id", filter=Q(is_telemetry_valid=True)),
    )
    total_iot = iot_stats["total"] or 0
    valid_iot = iot_stats["valid"] or 0
    first_pass_telemetry_rate = round((valid_iot / max(total_iot, 1)) * 100.0, 2)

    return {
        "tools_by_status": tools_by_status,
        "unapproved_defects_count": unapproved_defects_count,
        "damaged_return_rate": damaged_return_rate,
        "mean_approved_difference_index": mean_approved_difference_index,
        "first_pass_telemetry_rate": first_pass_telemetry_rate,
    }
