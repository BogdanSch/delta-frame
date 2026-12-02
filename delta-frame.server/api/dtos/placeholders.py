from rest_framework import serializers
from api.dtos.sessions import SyncSessionRequestDTO

class ComputeDiffResponseDTO(serializers.Serializer):
    defect_id = serializers.UUIDField()
    difference_index = serializers.FloatField()
    bounding_boxes = serializers.ListField(child=serializers.DictField())
    is_placeholder = serializers.BooleanField()

class SessionAnalyzeResponseDTO(serializers.Serializer):
    session_id = serializers.UUIDField()
    analyzed_count = serializers.IntegerField()
    results = serializers.ListField(child=serializers.DictField())

class GenerateDraftResponseDTO(serializers.Serializer):
    defect_id = serializers.UUIDField()
    description = serializers.CharField()
    is_approved_by_human = serializers.BooleanField()

class BatchSyncRequestDTO(serializers.Serializer):
    session = SyncSessionRequestDTO()
    photos = serializers.ListField(child=serializers.DictField())

class SyncStatusResponseDTO(serializers.Serializer):
    server_time = serializers.DateTimeField()
    sync_healthy = serializers.BooleanField()
    overdue_threshold_hours = serializers.IntegerField()

class DashboardAnalyticsResponseDTO(serializers.Serializer):
    tools_by_status = serializers.DictField(child=serializers.IntegerField())
    unapproved_defects_count = serializers.IntegerField()
    recent_damaged_returns = serializers.IntegerField()
    first_pass_geometry_rate = serializers.FloatField()