from rest_framework import serializers

class DashboardAnalyticsResponseDTO(serializers.Serializer):
    tools_by_status = serializers.DictField(child=serializers.IntegerField())
    unapproved_defects_count = serializers.IntegerField()
    damaged_return_rate = serializers.FloatField()
    mean_approved_difference_index = serializers.FloatField()
    first_pass_telemetry_rate = serializers.FloatField()

class ResolveMaintenanceRequestDTO(serializers.Serializer):
    notes = serializers.CharField(required=False, allow_blank=True, default="")

class InspectionReportRowDTO(serializers.Serializer):
    session_id = serializers.UUIDField()
    tool_id = serializers.UUIDField()
    tool_qr_code = serializers.CharField()
    tool_name = serializers.CharField()
    inspector_username = serializers.CharField()
    worker_username = serializers.CharField()
    session_type = serializers.CharField()
    status = serializers.CharField()
    conclusion = serializers.CharField()
    created_at = serializers.DateTimeField()
    valid_telemetry_photos = serializers.IntegerField()
    total_photos = serializers.IntegerField()
    approved_defects_count = serializers.IntegerField()

class InspectionReportResponseDTO(serializers.Serializer):
    count = serializers.IntegerField()
    results = InspectionReportRowDTO(many=True)

class SystemHealthResponseDTO(serializers.Serializer):
    database_connected = serializers.BooleanField()
    media_file_count = serializers.IntegerField()
    media_storage_mb = serializers.FloatField()
    expired_tokens_count = serializers.IntegerField()
    purged_tokens_count = serializers.IntegerField()
    checked_at = serializers.DateTimeField()