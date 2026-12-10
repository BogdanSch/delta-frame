import json

from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import Http404
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from api.dtos.common import ProblemDetailDTO
from api.dtos.sync import (
    BatchSyncManifestDTO,
    BatchSyncMultipartRequestDTO,
    BatchSyncResponseDTO,
    SyncStatusResponseDTO,
)
from api.models import CameraAngle, Tool, User
from api.permissions import IsAdmin, IsInspector
from api.services import sync as sync_service


class BatchSyncView(APIView):
    permission_classes = [IsAuthenticated, IsInspector | IsAdmin]
    parser_classes = [MultiPartParser, FormParser]

    @extend_schema(
        tags=["Sessions"],
        request={"multipart/form-data": BatchSyncMultipartRequestDTO},
        responses={
            200: BatchSyncResponseDTO,
            400: ProblemDetailDTO,
            401: ProblemDetailDTO,
            403: ProblemDetailDTO,
            404: ProblemDetailDTO,
        },
    )
    def post(self, request):
        raw_manifest = request.data.get("manifest")
        if raw_manifest is None:
            raise DjangoValidationError(
                "Missing 'manifest' field in multipart payload.",
                code="missing_manifest",
            )

        if isinstance(raw_manifest, str):
            try:
                manifest_payload = json.loads(raw_manifest)
            except json.JSONDecodeError as exc:
                raise DjangoValidationError(
                    "Invalid JSON in 'manifest' field.",
                    code="invalid_manifest_json",
                ) from exc
        else:
            manifest_payload = raw_manifest

        dto = BatchSyncManifestDTO(data=manifest_payload)
        dto.is_valid(raise_exception=True)

        try:
            result = sync_service.batch_sync_session(
                manifest=dto.validated_data,
                files=request.FILES,
                inspector=request.user,
            )
        except (Tool.DoesNotExist, User.DoesNotExist, CameraAngle.DoesNotExist) as exc:
            raise Http404("Referenced tool, worker, or camera angle not found.") from exc

        return Response(BatchSyncResponseDTO(result).data, status=status.HTTP_200_OK)

class SyncStatusView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["Sync"],
        parameters=[
            OpenApiParameter(
                name="station_id",
                type=int,
                required=False,
                description="Optional station user ID; defaults to the authenticated user.",
            ),
        ],
        responses={
            200: SyncStatusResponseDTO,
            400: ProblemDetailDTO,
            401: ProblemDetailDTO,
            404: ProblemDetailDTO,
        },
    )
    def get(self, request):
        station_id_raw = request.query_params.get("station_id")
        station_id: int | None = None
        if station_id_raw is not None:
            try:
                station_id = int(station_id_raw)
            except ValueError as exc:
                raise DjangoValidationError(
                    "station_id must be a valid integer.",
                    code="invalid_station_id",
                ) from exc

        try:
            result = sync_service.get_sync_status(
                requesting_user=request.user,
                station_id=station_id,
            )
        except User.DoesNotExist as exc:
            raise Http404("Station user not found.") from exc

        return Response(SyncStatusResponseDTO(result).data, status=status.HTTP_200_OK)