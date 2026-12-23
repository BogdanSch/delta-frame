from datetime import date
from uuid import UUID

from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import Http404, HttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from api.dtos.admin_ops import (
    DashboardAnalyticsResponseDTO,
    InspectionReportResponseDTO,
    ResolveMaintenanceRequestDTO,
    SystemHealthResponseDTO,
)
from api.dtos.common import ProblemDetailDTO
from api.dtos.tools import ToolDetailResponseDTO
from api.models import InspectionSession, Tool
from api.permissions import IsAdmin, IsInspector
from api.services import admin_ops, analytics
from api.services import tools as tool_service

def parse_iso_date(value: str | None, field_name: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise DjangoValidationError(
            f"'{field_name}' must be a valid ISO date (YYYY-MM-DD).",
            code="invalid_date",
        ) from exc

def parse_uuid(value: str | None, field_name: str) -> UUID | None:
    if not value:
        return None
    try:
        return UUID(value)
    except ValueError as exc:
        raise DjangoValidationError(
            f"'{field_name}' must be a valid UUID.",
            code="invalid_uuid",
        ) from exc

class AnalyticsDashboardView(APIView):
    permission_classes = [IsAuthenticated, IsInspector | IsAdmin]

    @extend_schema(
        tags=["Analytics"],
        responses={
            200: DashboardAnalyticsResponseDTO,
            401: ProblemDetailDTO,
            403: ProblemDetailDTO,
        },
    )
    def get(self, request):
        result = analytics.get_dashboard_summary()
        return Response(
            DashboardAnalyticsResponseDTO(result).data,
            status=status.HTTP_200_OK,
        )

class AdminResolveMaintenanceView(APIView):
    permission_classes = [IsAuthenticated, IsAdmin]

    @extend_schema(
        tags=["Admin Ops"],
        request=ResolveMaintenanceRequestDTO,
        responses={
            200: ToolDetailResponseDTO,
            400: ProblemDetailDTO,
            401: ProblemDetailDTO,
            403: ProblemDetailDTO,
            404: ProblemDetailDTO,
        },
    )
    def post(self, request, tool_id: UUID):
        dto = ResolveMaintenanceRequestDTO(data=request.data)
        dto.is_valid(raise_exception=True)

        try:
            tool = tool_service.get_tool_by_id(tool_id)
        except Tool.DoesNotExist as exc:
            raise Http404("Tool not found.") from exc

        updated_tool = admin_ops.resolve_tool_maintenance(
            tool,
            notes=dto.validated_data.get("notes", ""),
        )
        return Response(
            ToolDetailResponseDTO(updated_tool).data,
            status=status.HTTP_200_OK,
        )

class AdminInspectionReportView(APIView):
    permission_classes = [IsAuthenticated, IsAdmin]

    @extend_schema(
        tags=["Admin Ops"],
        parameters=[
            OpenApiParameter(name="date_from", type=date, required=False),
            OpenApiParameter(name="date_to", type=date, required=False),
            OpenApiParameter(name="tool_id", type=UUID, required=False),
            OpenApiParameter(
                name="conclusion",
                type=str,
                required=False,
                enum=[c[0] for c in InspectionSession.CONCLUSION_CHOICES],
            ),
            OpenApiParameter(
                name="export",
                type=str,
                required=False,
                enum=["json", "csv"],
            ),
        ],
        responses={
            200: InspectionReportResponseDTO,
            (200, "text/csv"): OpenApiTypes.BINARY,
            400: ProblemDetailDTO,
            401: ProblemDetailDTO,
            403: ProblemDetailDTO,
        },
    )
    def get(self, request):
        params = request.query_params
        date_from = parse_iso_date(params.get("date_from"), "date_from")
        date_to = parse_iso_date(params.get("date_to"), "date_to")
        tool_id = parse_uuid(params.get("tool_id"), "tool_id")
        conclusion = params.get("conclusion")
        export_format = (params.get("export") or "json").lower()

        rows = admin_ops.get_inspection_report(
            date_from=date_from,
            date_to=date_to,
            tool_id=tool_id,
            conclusion=conclusion,
        )

        if export_format == "csv":
            csv_body = admin_ops.render_inspection_report_csv(rows)
            response = HttpResponse(csv_body, content_type="text/csv; charset=utf-8")
            response["Content-Disposition"] = (
                'attachment; filename="inspection_report.csv"'
            )
            return response

        return Response(
            InspectionReportResponseDTO({"count": len(rows), "results": rows}).data,
            status=status.HTTP_200_OK,
        )

class AdminSystemHealthView(APIView):
    permission_classes = [IsAuthenticated, IsAdmin]

    @extend_schema(
        tags=["Admin Ops"],
        parameters=[
            OpenApiParameter(
                name="purge_expired_tokens",
                type=bool,
                required=False,
            ),
        ],
        responses={
            200: SystemHealthResponseDTO,
            401: ProblemDetailDTO,
            403: ProblemDetailDTO,
        },
    )
    def get(self, request):
        purge_param = request.query_params.get("purge_expired_tokens", "false")
        purge_expired_tokens = purge_param.lower() in ("true", "1", "yes")
        result = admin_ops.get_system_health(
            purge_expired_tokens=purge_expired_tokens
        )
        return Response(
            SystemHealthResponseDTO(result).data,
            status=status.HTTP_200_OK,
        )