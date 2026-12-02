from uuid import UUID
from typing import cast

from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import Http404
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from api.dtos.common import ProblemDetailDTO
from api.dtos.placeholders import (
    BatchSyncRequestDTO,
    ComputeDiffResponseDTO,
    DashboardAnalyticsResponseDTO,
    GenerateDraftResponseDTO,
    SessionAnalyzeResponseDTO,
    SyncStatusResponseDTO,
)
from api.exceptions import NotImplementedAPIError
from api.models import DefectAnalysis, InspectionSession, Tool
from api.permissions import IsAdmin, IsInspector
from api.services import analytics, defects, llm, sessions, sync, tools


def get_defect(defect_id: UUID) -> DefectAnalysis:
    try:
        return defects.get_defect_by_id(defect_id)
    except DefectAnalysis.DoesNotExist as exc:
        raise Http404("Defect analysis not found.") from exc


def get_session(session_id: UUID) -> InspectionSession:
    try:
        return sessions.get_session_by_id(session_id)
    except InspectionSession.DoesNotExist as exc:
        raise Http404("Inspection session not found.") from exc


def get_tool(tool_id: UUID) -> Tool:
    try:
        return tools.get_tool_by_id(tool_id)
    except Tool.DoesNotExist as exc:
        raise Http404("Tool not found.") from exc


class ComputeDiffView(APIView):
    permission_classes = [IsAuthenticated, IsInspector | IsAdmin]

    @extend_schema(
        tags=["Defects"],
        request=None,
        responses={
            200: ComputeDiffResponseDTO,
            401: ProblemDetailDTO,
            403: ProblemDetailDTO,
            404: ProblemDetailDTO,
        },
    )
    def post(self, request, defect_id: UUID):
        analysis = get_defect(defect_id)
        result = defects.compute_difference_index(analysis)
        return Response(ComputeDiffResponseDTO(result).data, status=status.HTTP_200_OK)


class AnalyzeSessionView(APIView):
    permission_classes = [IsAuthenticated, IsInspector | IsAdmin]

    @extend_schema(
        tags=["Sessions"],
        request=None,
        responses={
            200: SessionAnalyzeResponseDTO,
            400: ProblemDetailDTO,
            401: ProblemDetailDTO,
            403: ProblemDetailDTO,
            404: ProblemDetailDTO,
        },
    )
    def post(self, request, session_id: UUID):
        session = get_session(session_id)
        if session.session_type != "RETURN":
            raise DjangoValidationError(
                "Only RETURN sessions can be analyzed.",
                code="invalid_session_type",
            )
        result = defects.analyze_session_defects(session)
        return Response(
            SessionAnalyzeResponseDTO(result).data, status=status.HTTP_200_OK
        )


class GenerateDraftView(APIView):
    permission_classes = [IsAuthenticated, IsInspector | IsAdmin]

    @extend_schema(
        tags=["Defects"],
        request=None,
        responses={
            200: GenerateDraftResponseDTO,
            401: ProblemDetailDTO,
            403: ProblemDetailDTO,
            404: ProblemDetailDTO,
        },
    )
    def post(self, request, defect_id: UUID):
        analysis = get_defect(defect_id)
        result = llm.generate_neutral_draft(analysis)
        return Response(
            GenerateDraftResponseDTO(result).data, status=status.HTTP_200_OK
        )


class BatchSyncView(APIView):
    permission_classes = [IsAuthenticated, IsInspector | IsAdmin]

    @extend_schema(
        tags=["Sessions"],
        request=BatchSyncRequestDTO,
        responses={
            400: ProblemDetailDTO,
            401: ProblemDetailDTO,
            403: ProblemDetailDTO,
            501: ProblemDetailDTO,
        },
    )
    def post(self, request):
        dto = BatchSyncRequestDTO(data=request.data)
        dto.is_valid(raise_exception=True)
        sessions.batch_sync_session(cast(dict[str, object], dto.validated_data))
        raise NotImplementedAPIError(code="batch_sync_not_implemented")


class SyncStatusView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["Sync"],
        responses={200: SyncStatusResponseDTO, 401: ProblemDetailDTO},
    )
    def get(self, request):
        result = sync.get_sync_status()
        return Response(SyncStatusResponseDTO(result).data, status=status.HTTP_200_OK)


class QrImageView(APIView):
    permission_classes = [IsAuthenticated, IsInspector | IsAdmin]

    @extend_schema(
        tags=["Tools"],
        responses={
            200: OpenApiTypes.BINARY,
            401: ProblemDetailDTO,
            403: ProblemDetailDTO,
            404: ProblemDetailDTO,
            501: ProblemDetailDTO,
        },
    )
    def get(self, request, tool_id: UUID):
        tool = get_tool(tool_id)
        tools.render_qr_image(tool)
        raise NotImplementedAPIError(code="qr_render_not_implemented")


class DashboardAnalyticsView(APIView):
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
