from django.urls import path
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularRedocView,
    SpectacularSwaggerView,
)
from rest_framework_simplejwt.views import TokenObtainPairView

from api.views import admin_ops, auth, defects, photos, sessions, sync, tools, users

urlpatterns = [
    path("api/v1/auth/register/", auth.RegisterView.as_view(), name="auth-register"),
    path("api/v1/auth/login/", auth.LoginView.as_view(), name="auth-login"),
    path("api/v1/auth/logout/", auth.LogoutView.as_view(), name="auth-logout"),
    path("api/v1/auth/token/", TokenObtainPairView.as_view(), name="token-obtain"),
    path(
        "api/v1/auth/token/refresh/",
        auth.TokenRefreshView.as_view(),
        name="token-refresh",
    ),
    path("api/schema/", SpectacularAPIView.as_view(), name="openapi-schema"),
    path(
        "api/docs/",
        SpectacularSwaggerView.as_view(url_name="openapi-schema"),
        name="swagger-ui",
    ),
    path(
        "api/redoc/",
        SpectacularRedocView.as_view(url_name="openapi-schema"),
        name="redoc-ui",
    ),
    path("api/v1/users/me/", users.UserMeView.as_view(), name="user-me"),
    path("api/v1/users/", users.UserListCreateView.as_view(), name="user-list"),
    path(
        "api/v1/users/<int:user_id>/",
        users.UserDetailView.as_view(),
        name="user-detail",
    ),
    path("api/v1/tools/", tools.ToolListCreateView.as_view(), name="tool-list"),
    path(
        "api/v1/tools/by-qr/<str:qr_code>/",
        tools.ToolByQrView.as_view(),
        name="tool-by-qr",
    ),
    path(
        "api/v1/tools/<uuid:tool_id>/",
        tools.ToolDetailView.as_view(),
        name="tool-detail",
    ),
    path(
        "api/v1/tools/<uuid:tool_id>/qr-image/",
        tools.ToolQrImageView.as_view(),
        name="tool-qr-image",
    ),
    path(
        "api/v1/camera-angles/",
        tools.CameraAngleListCreateView.as_view(),
        name="angle-list",
    ),
    path(
        "api/v1/camera-angles/<int:angle_id>/",
        tools.CameraAngleDetailView.as_view(),
        name="angle-detail",
    ),
    path(
        "api/v1/sessions/",
        sessions.SessionListCreateView.as_view(),
        name="session-list",
    ),
    path(
        "api/v1/sessions/sync/",
        sessions.SessionSyncView.as_view(),
        name="session-sync",
    ),
    path(
        "api/v1/sessions/batch-sync/",
        sync.BatchSyncView.as_view(),
        name="session-batch-sync",
    ),
    path(
        "api/v1/sessions/<uuid:session_id>/analyze/",
        sessions.SessionAnalyzeView.as_view(),
        name="session-analyze",
    ),
    path(
        "api/v1/sessions/<uuid:session_id>/",
        sessions.SessionDetailView.as_view(),
        name="session-detail",
    ),
    path(
        "api/v1/sessions/<uuid:session_id>/complete/",
        sessions.SessionCompleteView.as_view(),
        name="session-complete",
    ),
    path(
        "api/v1/photos/",
        photos.PhotoListUploadView.as_view(),
        name="photo-list",
    ),
    path(
        "api/v1/photos/<uuid:photo_id>/",
        photos.PhotoDetailView.as_view(),
        name="photo-detail",
    ),
    path("api/v1/defects/", defects.DefectListCreateView.as_view(), name="defect-list"),
    path(
        "api/v1/defects/<uuid:defect_id>/",
        defects.DefectDetailView.as_view(),
        name="defect-detail",
    ),
    path(
        "api/v1/defects/<uuid:defect_id>/approve/",
        defects.DefectApproveView.as_view(),
        name="defect-approve",
    ),
    path(
        "api/v1/defects/<uuid:defect_id>/compute-diff/",
        defects.DefectComputeDiffView.as_view(),
        name="defect-compute-diff",
    ),
    path(
        "api/v1/defects/<uuid:defect_id>/generate-draft/",
        defects.DefectGenerateDraftView.as_view(),
        name="defect-generate-draft",
    ),
    path(
        "api/v1/sync/status/",
        sync.SyncStatusView.as_view(),
        name="sync-status",
    ),
    path(
        "api/v1/analytics/dashboard/",
        admin_ops.AnalyticsDashboardView.as_view(),
        name="analytics-dashboard",
    ),
    path(
        "api/v1/admin/tools/<uuid:tool_id>/resolve-maintenance/",
        admin_ops.AdminResolveMaintenanceView.as_view(),
        name="admin-resolve-maintenance",
    ),
    path(
        "api/v1/admin/reports/inspections/",
        admin_ops.AdminInspectionReportView.as_view(),
        name="admin-inspection-report",
    ),
    path(
        "api/v1/admin/system-health/",
        admin_ops.AdminSystemHealthView.as_view(),
        name="admin-system-health",
    ),
]
