from rest_framework import serializers

from api.dtos.sessions import SessionDetailResponseDTO
from api.models import InspectionSession

class BatchSyncPhotoMetaDTO(serializers.Serializer):
    id = serializers.UUIDField(required=False)
    angle_id = serializers.IntegerField(min_value=1)
    file_field = serializers.CharField(max_length=100)
    source_device = serializers.ChoiceField(choices=["IOT", "MOBILE"])
    measured_distance_cm = serializers.FloatField(min_value=0.0)
    measured_lux = serializers.IntegerField(min_value=0)
    timestamp = serializers.DateTimeField(required=False)

class BatchSyncManifestDTO(serializers.Serializer):
    id = serializers.UUIDField()
    tool_id = serializers.UUIDField()
    worker_id = serializers.IntegerField(required=False, allow_null=True)
    session_type = serializers.ChoiceField(
        choices=[c[0] for c in InspectionSession.SESSION_TYPE_CHOICES]
    )
    created_at = serializers.DateTimeField()
    complete = serializers.BooleanField(required=False, default=False)
    conclusion = serializers.ChoiceField(
        choices=[c[0] for c in InspectionSession.CONCLUSION_CHOICES],
        required=False,
        allow_null=True,
    )
    photos = BatchSyncPhotoMetaDTO(many=True, required=False, default=list)

class BatchSyncMultipartRequestDTO(serializers.Serializer):
    manifest = serializers.CharField(
        help_text="JSON-encoded BatchSyncManifestDTO payload."
    )

class BatchSyncResponseDTO(serializers.Serializer):
    session = SessionDetailResponseDTO()
    synced_photos_count = serializers.IntegerField()
    created_defects_count = serializers.IntegerField()

class SyncStatusResponseDTO(serializers.Serializer):
    station_id = serializers.IntegerField()
    station_username = serializers.CharField()
    server_time = serializers.DateTimeField()
    overdue_threshold_hours = serializers.IntegerField()
    last_synced_at = serializers.DateTimeField(allow_null=True)
    is_overdue = serializers.BooleanField()