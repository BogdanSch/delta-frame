import io
import json
import shutil
import tempfile
from datetime import timedelta
from unittest.mock import MagicMock, patch
from uuid import uuid4

import cv2
import numpy as np
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from google.genai import errors as genai_errors
from rest_framework.test import APIClient
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken

from api.models import CameraAngle, DefectAnalysis, InspectionSession, PhotoRecord, Tool
from api.services import camera_angles, defects, photos, sessions, tools, users

def _make_png_bytes(width: int = 120, height: int = 120, draw_box: bool = False) -> bytes:
    rng = np.random.default_rng(seed=42)
    img = rng.integers(80, 120, size=(height, width, 3), dtype=np.uint8)
    # Add deterministic structural texture so SSIM is well-defined
    cv2.rectangle(img, (10, 10), (110, 110), (180, 180, 180), 2)
    cv2.circle(img, (60, 60), 25, (60, 60, 60), 2)
    if draw_box:
        cv2.rectangle(img, (35, 35), (85, 85), (255, 255, 255), -1)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()

class UserServiceTests(TestCase):
    def test_create_list_update_and_deactivate_user(self):
        inspector = users.create_user(
            username="InspectorOne",
            password="secret",
            email="insp@example.com",
            role="INSPECTOR",
            first_name="Alex",
        )
        worker = users.create_user(
            username="worker_one",
            password="secret",
            role="WORKER",
        )

        self.assertTrue(inspector.check_password("secret"))
        self.assertEqual(list(users.list_users(role="INSPECTOR")), [inspector])
        self.assertEqual(
            list(users.list_users()),
            [inspector, worker],
        )
        self.assertEqual(users.get_user_by_id(inspector.id), inspector)

        with self.assertRaises(ValidationError) as ctx:
            users.create_user(username="inspectorone", password="x", role="WORKER")
        self.assertEqual(ctx.exception.code, "duplicate_username")

        with self.assertRaises(ValidationError) as ctx:
            users.create_user(username="badrole", password="x", role="SUPER")
        self.assertEqual(ctx.exception.code, "invalid_role")

        updated = users.update_user(
            worker,
            email="worker@example.com",
            password="newpassword",
            role="INSPECTOR",
        )
        self.assertEqual(updated.email, "worker@example.com")
        self.assertEqual(updated.role, "INSPECTOR")
        self.assertTrue(updated.check_password("newpassword"))

        deactivated = users.deactivate_user(worker)
        self.assertFalse(deactivated.is_active)
        self.assertEqual(list(users.list_users(is_active=True)), [inspector])
        self.assertEqual(list(users.list_users(is_active=False)), [worker])

class ToolAndCameraAngleServiceTests(TestCase):
    def setUp(self):
        self.inspector = users.create_user(
            username="insp1", password="pw", role="INSPECTOR"
        )

    def test_tool_crud_and_qr_lookup(self):
        tool = tools.create_tool(name="  Torque Wrench  ", description="1/2 inch")
        self.assertEqual(tool.name, "Torque Wrench")
        self.assertTrue(tool.qr_code.startswith("DF-"))

        fetched = tools.get_tool_by_qr(f"  {tool.qr_code.lower()}  ")
        self.assertEqual(fetched.id, tool.id)
        self.assertEqual(tools.get_tool_by_id(tool.id).id, tool.id)
        self.assertEqual(list(tools.list_tools(status="AVAILABLE")), [tool])

        original_qr = tool.qr_code
        updated = tools.update_tool(
            tool, qr_code="HACKED", name="  Calibrated Wrench ", status="IN_USE"
        )
        self.assertEqual(updated.qr_code, original_qr)
        self.assertEqual(updated.name, "Calibrated Wrench")
        self.assertEqual(updated.status, "IN_USE")

        with self.assertRaises(ValidationError) as ctx:
            tools.delete_tool(updated)
        self.assertEqual(ctx.exception.code, "tool_in_use")

        tools.update_tool(updated, status="AVAILABLE")
        InspectionSession.objects.create(
            tool=updated,
            inspector=self.inspector,
            session_type="ISSUANCE",
            created_at=timezone.now(),
        )
        with self.assertRaises(ValidationError) as ctx:
            tools.delete_tool(updated)
        self.assertEqual(ctx.exception.code, "tool_has_history")

        deletable = tools.create_tool(name="Temp Tool")
        tools.delete_tool(deletable)
        self.assertFalse(Tool.objects.filter(id=deletable.id).exists())

    def test_camera_angle_crud_and_uniqueness(self):
        tool = tools.create_tool(name="Drill")
        front = camera_angles.create_camera_angle(
            tool=tool,
            name=" Front ",
            target_distance_cm=25.0,
            target_lux=400,
        )
        back = camera_angles.create_camera_angle(
            tool=tool,
            name="Back",
            target_distance_cm=25.0,
            target_lux=400,
        )

        self.assertEqual(
            list(camera_angles.list_angles_for_tool(tool.id)),
            [back, front],
        )
        self.assertEqual(camera_angles.get_angle_by_id(front.id).tool_id, tool.id)

        with self.assertRaises(ValidationError) as ctx:
            camera_angles.create_camera_angle(
                tool=tool, name="front", target_distance_cm=20.0, target_lux=300
            )
        self.assertEqual(ctx.exception.code, "duplicate_angle")

        with self.assertRaises(ValidationError) as ctx:
            camera_angles.update_camera_angle(front, name="BACK")
        self.assertEqual(ctx.exception.code, "duplicate_angle")

        updated = camera_angles.update_camera_angle(front, target_lux=500)
        self.assertEqual(updated.target_lux, 500)

        camera_angles.delete_camera_angle(back)
        self.assertFalse(CameraAngle.objects.filter(id=back.id).exists())

class SessionPhotoAndDefectServiceTests(TestCase):
    def setUp(self):
        self.media_dir = tempfile.mkdtemp()
        self.override = override_settings(MEDIA_ROOT=self.media_dir)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.addCleanup(shutil.rmtree, self.media_dir, True)

        self.inspector = users.create_user(
            username="insp", password="pw", role="INSPECTOR"
        )
        self.worker = users.create_user(
            username="work", password="pw", role="WORKER"
        )
        self.tool = tools.create_tool(name="Hammer Drill")
        self.angle = camera_angles.create_camera_angle(
            tool=self.tool,
            name="Front",
            target_distance_cm=25.0,
            target_lux=400,
            tolerance_margin_cm=2.5,
        )
        self.other_tool = tools.create_tool(name="Other Tool")
        self.other_angle = camera_angles.create_camera_angle(
            tool=self.other_tool,
            name="Front",
            target_distance_cm=25.0,
            target_lux=400,
        )

    def _dummy_image(self, name="frame.png", draw_box=False):
        return SimpleUploadedFile(
            name, _make_png_bytes(draw_box=draw_box), content_type="image/png"
        )

    def test_session_sync_complete_and_delete_guards(self):
        with self.assertRaises(ValidationError) as ctx:
            sessions.create_or_sync_session(
                tool=self.tool,
                inspector=self.worker,
                session_type="ISSUANCE",
            )
        self.assertEqual(ctx.exception.code, "invalid_inspector_role")

        client_id = uuid4()
        client_ts = timezone.now() - timedelta(minutes=10)
        issuance, created = sessions.create_or_sync_session(
            session_id=client_id,
            tool=self.tool,
            inspector=self.inspector,
            worker=self.worker,
            session_type="ISSUANCE",
            created_at=client_ts,
        )
        self.assertTrue(created)
        self.assertEqual(issuance.status, "SYNCED")
        self.assertEqual(issuance.created_at, client_ts)

        # Idempotent re-sync of the same session_id
        issuance_again, created_again = sessions.create_or_sync_session(
            session_id=client_id,
            tool=self.tool,
            inspector=self.inspector,
            worker=self.worker,
            session_type="ISSUANCE",
            created_at=client_ts,
        )
        self.assertFalse(created_again)
        self.assertEqual(issuance_again.id, client_id)

        with self.assertRaises(ValidationError) as ctx:
            sessions.delete_session(issuance)
        self.assertEqual(ctx.exception.code, "session_locked")

        # Cannot complete without photos
        with self.assertRaises(ValidationError) as ctx:
            sessions.complete_session(issuance, conclusion="CLEAN")
        self.assertEqual(ctx.exception.code, "no_photos_recorded")

        photos.record_photo(
            session=issuance,
            angle=self.angle,
            image_file=self._dummy_image("issuance.png"),
            source_device="IOT",
            measured_distance_cm=25.0,
            measured_lux=400,
        )

        completed_issuance = sessions.complete_session(issuance, conclusion="CLEAN")
        self.tool.refresh_from_db()
        self.assertEqual(completed_issuance.status, "COMPLETED")
        self.assertEqual(self.tool.status, "IN_USE")

        with self.assertRaises(ValidationError) as ctx:
            sessions.update_session(completed_issuance, conclusion="DAMAGED")
        self.assertEqual(ctx.exception.code, "session_locked")

        # Cannot start a new ISSUANCE while tool is IN_USE
        with self.assertRaises(ValidationError) as ctx:
            sessions.create_or_sync_session(
                tool=self.tool,
                inspector=self.inspector,
                session_type="ISSUANCE",
            )
        self.assertEqual(ctx.exception.code, "tool_unavailable")

        # RETURN -> DAMAGED -> MAINTENANCE (requires approved defects)
        ret_session, _ = sessions.create_or_sync_session(
            tool=self.tool,
            inspector=self.inspector,
            worker=self.worker,
            session_type="RETURN",
        )
        photos.record_photo(
            session=ret_session,
            angle=self.angle,
            image_file=self._dummy_image("return.png"),
            source_device="IOT",
            measured_distance_cm=25.0,
            measured_lux=400,
        )
        with self.assertRaises(ValidationError) as ctx:
            sessions.complete_session(ret_session, conclusion="DAMAGED")
        self.assertEqual(ctx.exception.code, "unapproved_defects")

        analysis = defects.list_defects(session_id=ret_session.id).get()
        defects.approve_defect_analysis(analysis, description="Approved")

        sessions.complete_session(ret_session, conclusion="DAMAGED")
        self.tool.refresh_from_db()
        self.assertEqual(self.tool.status, "MAINTENANCE")

        # PENDING session can be deleted
        pending = InspectionSession.objects.create(
            tool=self.other_tool,
            inspector=self.inspector,
            session_type="ISSUANCE",
            status="PENDING",
            created_at=timezone.now(),
        )
        sessions.delete_session(pending)
        self.assertFalse(InspectionSession.objects.filter(id=pending.id).exists())

    def test_photo_recording_pairing_and_defect_lifecycle(self):
        issuance, _ = sessions.create_or_sync_session(
            tool=self.tool,
            inspector=self.inspector,
            worker=self.worker,
            session_type="ISSUANCE",
        )

        with self.assertRaises(ValidationError) as ctx:
            photos.record_photo(
                session=issuance,
                angle=self.other_angle,
                image_file=self._dummy_image(),
                source_device="IOT",
                measured_distance_cm=25.0,
                measured_lux=400,
            )
        self.assertEqual(ctx.exception.code, "angle_tool_mismatch")

        before_photo = photos.record_photo(
            session=issuance,
            angle=self.angle,
            image_file=self._dummy_image("before.png"),
            source_device="IOT",
            measured_distance_cm=26.5,
            measured_lux=410,
        )
        self.assertTrue(before_photo.is_telemetry_valid)

        # Lux outside +-25% tolerance invalidates telemetry even when distance is exact
        bad_lux_photo = photos.record_photo(
            session=issuance,
            angle=self.angle,
            image_file=self._dummy_image("badlux.png"),
            source_device="IOT",
            measured_distance_cm=25.0,
            measured_lux=600,
        )
        self.assertFalse(bad_lux_photo.is_telemetry_valid)

        # Re-upload replaces cleanly without violating unique_session_angle_photo
        # and schedules deletion of the replaced file on commit
        replaced_file_name = bad_lux_photo.image_file.name
        with self.captureOnCommitCallbacks(execute=True):
            before_photo_2 = photos.record_photo(
                session=issuance,
                angle=self.angle,
                image_file=self._dummy_image("before2.png"),
                source_device="IOT",
                measured_distance_cm=25.0,
                measured_lux=400,
            )
        self.assertEqual(before_photo_2.id, before_photo.id)
        self.assertTrue(before_photo_2.is_telemetry_valid)
        self.assertFalse(before_photo_2.image_file.storage.exists(replaced_file_name))
        self.assertTrue(
            before_photo_2.image_file.storage.exists(before_photo_2.image_file.name)
        )
        self.assertEqual(
            list(photos.list_photos_for_session(issuance.id)), [before_photo_2]
        )

        sessions.complete_session(issuance, conclusion="CLEAN")

        ret_session, _ = sessions.create_or_sync_session(
            tool=self.tool,
            inspector=self.inspector,
            worker=self.worker,
            session_type="RETURN",
        )
        after_photo = photos.record_photo(
            session=ret_session,
            angle=self.angle,
            image_file=self._dummy_image("after.png"),
            source_device="MOBILE",
            measured_distance_cm=32.0,
            measured_lux=390,
        )
        self.assertFalse(after_photo.is_telemetry_valid)

        # RETURN photo automatically paired with issuance baseline
        analysis = defects.list_defects(session_id=ret_session.id).get()
        self.assertEqual(analysis.before_photo_id, before_photo_2.id)
        self.assertEqual(analysis.after_photo_id, after_photo.id)

        # Referenced photo/angle cannot be deleted
        with self.assertRaises(ValidationError) as ctx:
            photos.delete_photo(before_photo_2)
        self.assertEqual(ctx.exception.code, "photo_in_use")

        with self.assertRaises(ValidationError) as ctx:
            camera_angles.delete_camera_angle(self.angle)
        self.assertEqual(ctx.exception.code, "angle_in_use")

        # Update CV/LLM results and approve
        updated = defects.update_analysis_results(
            analysis,
            difference_index=0.42,
            description="Scratch on housing",
            bounding_boxes=[{"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.4}],
        )
        self.assertEqual(updated.difference_index, 0.42)

        approved = defects.approve_defect_analysis(
            updated, description="Confirmed scratch on housing"
        )
        self.assertTrue(approved.is_approved_by_human)
        self.assertEqual(approved.description, "Confirmed scratch on housing")

        with self.assertRaises(ValidationError) as ctx:
            defects.delete_defect_analysis(approved)
        self.assertEqual(ctx.exception.code, "analysis_approved")

class AuthEndpointTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def _registration_payload(self, **overrides):
        payload = {
            "username": "NewWorker",
            "password": "StrongPass123!",
            "email": "worker@example.com",
            "first_name": "New",
            "last_name": "Worker",
        }
        payload.update(overrides)
        return payload

    def test_register_creates_worker_and_rejects_taken_or_weak_credentials(self):
        response = self.client.post(
            "/api/v1/auth/register/",
            {**self._registration_payload(), "role": "ADMIN"},
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["role"], "WORKER")

        duplicate = self.client.post(
            "/api/v1/auth/register/",
            self._registration_payload(username="newworker"),
            format="json",
        )
        self.assertEqual(duplicate.status_code, 400)
        self.assertEqual(duplicate.data["code"], "username_taken")

        weak_password = self.client.post(
            "/api/v1/auth/register/",
            self._registration_payload(username="another", password="123"),
            format="json",
        )
        self.assertEqual(weak_password.status_code, 400)
        self.assertEqual(weak_password.data["code"], "weak_password")

    def test_login_rotates_refresh_token_and_logout_blacklists_it(self):
        user = users.create_user(
            username="authuser", password="StrongPass123!", role="WORKER"
        )
        login = self.client.post(
            "/api/v1/auth/login/",
            {"username": "authuser", "password": "StrongPass123!"},
            format="json",
        )
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.data["user"]["id"], user.id)

        original_refresh = login.data["refresh"]
        refresh = self.client.post(
            "/api/v1/auth/token/refresh/",
            {"refresh": original_refresh},
            format="json",
        )
        self.assertEqual(refresh.status_code, 200)
        self.assertIn("refresh", refresh.data)

        replay = self.client.post(
            "/api/v1/auth/token/refresh/",
            {"refresh": original_refresh},
            format="json",
        )
        self.assertEqual(replay.status_code, 401)
        self.assertEqual(replay.data["code"], "invalid_refresh_token")

        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.data['access']}"
        )
        logout = self.client.post(
            "/api/v1/auth/logout/",
            {"refresh": refresh.data["refresh"]},
            format="json",
        )
        self.assertEqual(logout.status_code, 204)

        after_logout = self.client.post(
            "/api/v1/auth/token/refresh/",
            {"refresh": refresh.data["refresh"]},
            format="json",
        )
        self.assertEqual(after_logout.status_code, 401)

    def test_login_rejects_inactive_accounts(self):
        user = users.create_user(
            username="inactive", password="StrongPass123!", role="WORKER"
        )
        users.deactivate_user(user)

        response = self.client.post(
            "/api/v1/auth/login/",
            {"username": "inactive", "password": "StrongPass123!"},
            format="json",
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data["code"], "invalid_credentials")

class Labwork3FeatureTests(TestCase):
    def setUp(self):
        self.media_dir = tempfile.mkdtemp()
        self.override = override_settings(MEDIA_ROOT=self.media_dir)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.addCleanup(shutil.rmtree, self.media_dir, True)

        self.client = APIClient()
        self.admin = users.create_user(
            username="admin_op", password="pw", role="ADMIN"
        )
        self.inspector = users.create_user(
            username="station_workshop_01", password="pw", role="INSPECTOR"
        )
        self.other_station = users.create_user(
            username="station_warehouse_02", password="pw", role="INSPECTOR"
        )
        self.worker = users.create_user(
            username="worker_op", password="pw", role="WORKER"
        )
        self.tool = tools.create_tool(name="Calibrated Impact Wrench")
        self.angle = camera_angles.create_camera_angle(
            tool=self.tool,
            name="Front",
            target_distance_cm=25.0,
            target_lux=400,
            tolerance_margin_cm=2.5,
        )

    def _upload_file(self, name="img.png", draw_box=False):
        return SimpleUploadedFile(
            name, _make_png_bytes(draw_box=draw_box), content_type="image/png"
        )

    def _create_paired_defect(self, *, draw_box: bool = True) -> tuple[InspectionSession, DefectAnalysis]:
        issuance, _ = sessions.create_or_sync_session(
            tool=self.tool,
            inspector=self.inspector,
            worker=self.worker,
            session_type="ISSUANCE",
        )
        photos.record_photo(
            session=issuance,
            angle=self.angle,
            image_file=self._upload_file("before.png", draw_box=False),
            source_device="IOT",
            measured_distance_cm=25.0,
            measured_lux=400,
        )
        sessions.complete_session(issuance, conclusion="CLEAN")

        ret_session, _ = sessions.create_or_sync_session(
            tool=self.tool,
            inspector=self.inspector,
            worker=self.worker,
            session_type="RETURN",
        )
        photos.record_photo(
            session=ret_session,
            angle=self.angle,
            image_file=self._upload_file("after.png", draw_box=draw_box),
            source_device="IOT",
            measured_distance_cm=25.0,
            measured_lux=400,
        )
        analysis = defects.list_defects(session_id=ret_session.id).get()
        return ret_session, analysis

    def test_cv_compute_diff_identical_vs_damaged_and_approval_guard(self):
        self.client.force_authenticate(self.inspector)

        # Identical images -> very low difference_index, empty bounding_boxes
        ret_same, analysis_same = self._create_paired_defect(draw_box=False)
        res_same = self.client.post(
            f"/api/v1/defects/{analysis_same.id}/compute-diff/", {}, format="json"
        )
        self.assertEqual(res_same.status_code, 200)
        self.assertLess(res_same.data["difference_index"], 0.02)
        self.assertEqual(res_same.data["bounding_boxes"], [])

        # Complete clean return so tool returns to AVAILABLE
        defects.approve_defect_analysis(analysis_same, description="Clean")
        sessions.complete_session(ret_same, conclusion="CLEAN")

        # Synthetic scratch/patch -> elevated difference_index and localized bounding boxes
        ret_dmg, analysis_dmg = self._create_paired_defect(draw_box=True)
        res_analyze = self.client.post(
            f"/api/v1/sessions/{ret_dmg.id}/analyze/", {}, format="json"
        )
        self.assertEqual(res_analyze.status_code, 200)
        self.assertEqual(res_analyze.data["analyzed_count"], 1)
        self.assertEqual(res_analyze.data["skipped_count"], 0)
        self.assertGreater(res_analyze.data["results"][0]["difference_index"], 0.05)
        self.assertGreaterEqual(len(res_analyze.data["results"][0]["bounding_boxes"]), 1)

        box = res_analyze.data["results"][0]["bounding_boxes"][0]
        for key in ("x", "y", "w", "h", "confidence"):
            self.assertIn(key, box)
            self.assertGreaterEqual(box[key], 0.0)
            self.assertLessEqual(box[key], 1.0)

        # Approved defects cannot be recomputed and are skipped during analyze
        defects.approve_defect_analysis(analysis_dmg, description="Verified damage")
        locked_resp = self.client.post(
            f"/api/v1/defects/{analysis_dmg.id}/compute-diff/", {}, format="json"
        )
        self.assertEqual(locked_resp.status_code, 400)
        self.assertEqual(locked_resp.data["code"], "defect_already_approved")

        res_reanalyze = self.client.post(
            f"/api/v1/sessions/{ret_dmg.id}/analyze/", {}, format="json"
        )
        self.assertEqual(res_reanalyze.status_code, 200)
        self.assertEqual(res_reanalyze.data["analyzed_count"], 0)
        self.assertEqual(res_reanalyze.data["skipped_count"], 1)

    def test_analyze_rejects_issuance_session(self):
        self.client.force_authenticate(self.inspector)
        issuance, _ = sessions.create_or_sync_session(
            tool=self.tool,
            inspector=self.inspector,
            worker=self.worker,
            session_type="ISSUANCE",
        )
        response = self.client.post(
            f"/api/v1/sessions/{issuance.id}/analyze/", {}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["code"], "invalid_session_type")

    @override_settings(GEMINI_API_KEY="fake-key", VISION_LLM_MOCK_MODE=False)
    @patch("api.services.llm.genai.Client")
    def test_gemini_vision_draft_and_error_handling(self, mock_client_cls):
        self.client.force_authenticate(self.inspector)
        _, analysis = self._create_paired_defect(draw_box=True)

        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = MagicMock(
            text="Surface scuffing observed near central housing."
        )
        mock_client_cls.return_value = mock_client

        resp = self.client.post(
            f"/api/v1/defects/{analysis.id}/generate-draft/", {}, format="json"
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.data["description"],
            "Surface scuffing observed near central housing.",
        )
        self.assertFalse(resp.data["is_approved_by_human"])
        mock_client.models.generate_content.assert_called_once()

        # APIError maps cleanly to 502 Problem Detail
        mock_client.models.generate_content.side_effect = genai_errors.APIError(
            503, {"error": {"message": "Upstream overloaded"}}
        )
        err_resp = self.client.post(
            f"/api/v1/defects/{analysis.id}/generate-draft/", {}, format="json"
        )
        self.assertEqual(err_resp.status_code, 502)
        self.assertEqual(err_resp.data["code"], "vision_llm_unavailable")

        # Approved defect rejects regeneration
        defects.approve_defect_analysis(analysis)
        approved_resp = self.client.post(
            f"/api/v1/defects/{analysis.id}/generate-draft/", {}, format="json"
        )
        self.assertEqual(approved_resp.status_code, 400)
        self.assertEqual(approved_resp.data["code"], "defect_already_approved")

    def test_session_completion_requires_worker_and_conclusion(self):
        session, _ = sessions.create_or_sync_session(
            tool=self.tool,
            inspector=self.inspector,
            worker=None,
            session_type="ISSUANCE",
        )
        photos.record_photo(
            session=session,
            angle=self.angle,
            image_file=self._upload_file("p1.png"),
            source_device="IOT",
            measured_distance_cm=25.0,
            measured_lux=400,
        )
        with self.assertRaises(ValidationError) as ctx:
            sessions.complete_session(session)
        self.assertEqual(ctx.exception.code, "worker_required")

        sessions.update_session(session, worker=self.worker)
        completed = sessions.complete_session(session)
        self.assertEqual(completed.conclusion, "CLEAN")

        ret_session, _ = sessions.create_or_sync_session(
            tool=self.tool,
            inspector=self.inspector,
            worker=None,
            session_type="RETURN",
        )
        photos.record_photo(
            session=ret_session,
            angle=self.angle,
            image_file=self._upload_file("p2.png"),
            source_device="IOT",
            measured_distance_cm=25.0,
            measured_lux=400,
        )
        with self.assertRaises(ValidationError) as ctx:
            sessions.complete_session(ret_session, conclusion="CLEAN")
        self.assertEqual(ctx.exception.code, "worker_required")

        sessions.update_session(ret_session, worker=self.worker)
        with self.assertRaises(ValidationError) as ctx:
            sessions.complete_session(ret_session, conclusion=None)
        self.assertEqual(ctx.exception.code, "conclusion_required")

    def test_batch_sync_idempotency_and_multi_station_sync_status(self):
        self.client.force_authenticate(self.inspector)
        session_id = str(uuid4())
        photo_id = str(uuid4())
        captured_at = (timezone.now() - timedelta(hours=10)).isoformat()

        manifest = {
            "id": session_id,
            "tool_id": str(self.tool.id),
            "worker_id": self.worker.id,
            "session_type": "ISSUANCE",
            "created_at": captured_at,
            "complete": False,
            "photos": [
                {
                    "id": photo_id,
                    "angle_id": self.angle.id,
                    "file_field": "photo_0",
                    "source_device": "IOT",
                    "measured_distance_cm": 25.0,
                    "measured_lux": 400,
                    "timestamp": captured_at,
                }
            ],
        }

        resp1 = self.client.post(
            "/api/v1/sessions/batch-sync/",
            {
                "manifest": json.dumps(manifest),
                "photo_0": self._upload_file("sync1.png"),
            },
            format="multipart",
        )
        self.assertEqual(resp1.status_code, 200)
        self.assertEqual(resp1.data["synced_photos_count"], 1)
        self.assertEqual(resp1.data["created_defects_count"], 0)

        # Retry identical batch-sync bundle idempotently
        resp2 = self.client.post(
            "/api/v1/sessions/batch-sync/",
            {
                "manifest": json.dumps(manifest),
                "photo_0": self._upload_file("sync1_retry.png"),
            },
            format="multipart",
        )
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(InspectionSession.objects.filter(id=session_id).count(), 1)
        self.assertEqual(PhotoRecord.objects.filter(session_id=session_id).count(), 1)

        # Station 1 synced 10h ago -> is_overdue=True
        status1 = self.client.get("/api/v1/sync/status/")
        self.assertEqual(status1.status_code, 200)
        self.assertEqual(status1.data["station_id"], self.inspector.id)
        self.assertTrue(status1.data["is_overdue"])

        # Station 2 has never synced -> isolated last_synced_at=None, is_overdue=False
        status2 = self.client.get(
            f"/api/v1/sync/status/?station_id={self.other_station.id}"
        )
        self.assertEqual(status2.status_code, 200)
        self.assertEqual(status2.data["station_id"], self.other_station.id)
        self.assertIsNone(status2.data["last_synced_at"])
        self.assertFalse(status2.data["is_overdue"])

    def test_qr_image_analytics_and_admin_ops_permissions(self):
        self.client.force_authenticate(self.inspector)
        qr_resp = self.client.get(f"/api/v1/tools/{self.tool.id}/qr-image/")
        self.assertEqual(qr_resp.status_code, 200)
        self.assertEqual(qr_resp["Content-Type"], "image/png")
        self.assertTrue(qr_resp.content.startswith(b"\x89PNG"))

        # Seed return + damaged completion + analytics
        ret_session, analysis = self._create_paired_defect(draw_box=True)
        defects.update_analysis_results(
            analysis, difference_index=0.5, description="Dent"
        )
        defects.approve_defect_analysis(analysis)
        sessions.complete_session(ret_session, conclusion="DAMAGED")

        dash_resp = self.client.get("/api/v1/analytics/dashboard/")
        self.assertEqual(dash_resp.status_code, 200)
        self.assertEqual(dash_resp.data["tools_by_status"]["MAINTENANCE"], 1)
        self.assertEqual(dash_resp.data["damaged_return_rate"], 100.0)
        self.assertEqual(dash_resp.data["mean_approved_difference_index"], 0.5)
        self.assertEqual(dash_resp.data["first_pass_telemetry_rate"], 100.0)

        # Non-admin receives 403 on /api/v1/admin/...
        forbidden = self.client.post(
            f"/api/v1/admin/tools/{self.tool.id}/resolve-maintenance/",
            {},
            format="json",
        )
        self.assertEqual(forbidden.status_code, 403)

        # Admin resolves maintenance, exports CSV report, and checks/purges expired tokens
        self.client.force_authenticate(self.admin)
        resolve_resp = self.client.post(
            f"/api/v1/admin/tools/{self.tool.id}/resolve-maintenance/",
            {"notes": "Replaced damaged guard"},
            format="json",
        )
        self.assertEqual(resolve_resp.status_code, 200)
        self.assertEqual(resolve_resp.data["status"], "AVAILABLE")
        self.assertEqual(resolve_resp.data["notes"], "Replaced damaged guard")
        self.tool.refresh_from_db()
        self.assertEqual(self.tool.notes, "Replaced damaged guard")

        csv_resp = self.client.get("/api/v1/admin/reports/inspections/?export=csv")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn("text/csv", csv_resp["Content-Type"])
        self.assertIn(self.tool.qr_code, csv_resp.content.decode("utf-8"))

        OutstandingToken.objects.create(
            user=self.worker,
            jti="expired-jti-1",
            token="expired-token",
            created_at=timezone.now() - timedelta(days=10),
            expires_at=timezone.now() - timedelta(days=1),
        )
        health_resp = self.client.get(
            "/api/v1/admin/system-health/?purge_expired_tokens=true"
        )
        self.assertEqual(health_resp.status_code, 200)
        self.assertTrue(health_resp.data["database_connected"])
        self.assertEqual(health_resp.data["purged_tokens_count"], 1)
        self.assertEqual(health_resp.data["expired_tokens_count"], 0)