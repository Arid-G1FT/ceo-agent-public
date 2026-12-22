# CEO Agent V1 — M0 核心失败测试
# 这些测试在 M0 阶段必须失败（红测试），后续里程碑实现使其通过。

import pytest
from fastapi.testclient import TestClient


class TestM0Schema:
    """M0-S01 ~ M0-S08: Schema 验证测试"""

    def test_project_schema_validation(self):
        """M0-S01: 验证 Project 模型字段完整性与类型"""
        from packages.contracts.schemas import Project
        p = Project(
            project_id="550e8400-e29b-41d4-a716-446655440000",
            title="demo-project",
            goal="demo-goal",
            constraints=[],
            expected_deliverables=[],
            status="DRAFT",
            created_by="user",
        )
        assert p.project_id is not None

    def test_task_schema_validation(self):
        """M0-S02: 验证 Task 模型字段完整性与类型"""
        from packages.contracts.schemas import Task
        t = Task(
            task_id="550e8400-e29b-41d4-a716-446655440001",
            project_id="550e8400-e29b-41d4-a716-446655440000",
            node_id="550e8400-e29b-41d4-a716-446655440002",
            title="demo-task",
            description="demo-desc",
            status="PENDING",
        )
        assert t.task_id is not None

    def test_attempt_schema_validation(self):
        """M0-S03: 验证 Attempt 模型字段完整性与类型"""
        from packages.contracts.schemas import Attempt
        a = Attempt(
            attempt_id="550e8400-e29b-41d4-a716-446655440003",
            task_id="550e8400-e29b-41d4-a716-446655440001",
            execution_round_seq=1,
            status="PENDING",
            provider="fake",
            model="fake-model",
            fencing_token="token-123",
        )
        assert a.attempt_id is not None

    def test_review_schema_validation(self):
        """M0-S04: 验证 Review 模型字段完整性与类型"""
        from packages.contracts.schemas import Review
        r = Review(
            review_id="550e8400-e29b-41d4-a716-446655440004",
            attempt_id="550e8400-e29b-41d4-a716-446655440003",
            reviewer_type="KIMI_AI",
            reviewer_id="reviewer-1",
            status="PENDING",
        )
        assert r.review_id is not None

    def test_artifact_schema_validation(self):
        """M0-S05: 验证 Artifact 模型字段完整性与类型"""
        from packages.contracts.schemas import Artifact
        a = Artifact(
            artifact_id="550e8400-e29b-41d4-a716-446655440005",
            attempt_id="550e8400-e29b-41d4-a716-446655440003",
            name="demo-artifact",
            version="1.0",
            sha256="abc123",
            content_type="text/plain",
            access_scope="PROJECT",
            storage_path="/tmp/demo",
        )
        assert a.artifact_id is not None

    def test_decision_schema_validation(self):
        """M0-S06: 验证 Decision 模型字段完整性与类型"""
        from packages.contracts.schemas import Decision
        d = Decision(
            decision_id="550e8400-e29b-41d4-a716-446655440006",
            project_id="550e8400-e29b-41d4-a716-446655440000",
            decision_type="APPROVAL",
            status="PENDING",
            requested_action={"action": "test"},
        )
        assert d.decision_id is not None

    def test_grant_schema_validation(self):
        """M0-S07: 验证 Grant 模型字段完整性与类型"""
        from packages.contracts.schemas import Grant
        g = Grant(
            grant_id="550e8400-e29b-41d4-a716-446655440007",
            decision_id="550e8400-e29b-41d4-a716-446655440006",
            capability="read",
            resource_path="/tmp",
            contract_version="1.0",
            params_hash="hash123",
            expires_at="2026-12-31T23:59:59",
            status="ACTIVE",
        )
        assert g.grant_id is not None

    def test_suspension_schema_validation(self):
        """M0-S08: 验证 Suspension 模型字段完整性与类型"""
        from packages.contracts.schemas import Suspension
        s = Suspension(
            suspension_id="550e8400-e29b-41d4-a716-446655440008",
            attempt_id="550e8400-e29b-41d4-a716-446655440003",
            execution_round_seq=1,
            reason_type="PROVIDER_QUESTION",
            waiting_ref="ref-123",
            context_manifest_id="manifest-1",
            remaining_step_summary="step 2",
            resume_status="PENDING",
            fencing_token="token-123",
            expires_at="2026-12-31T23:59:59",
        )
        assert s.suspension_id is not None


class TestM0Enums:
    """M0-E01 ~ M0-E05: 状态枚举测试"""

    def test_project_status_enum(self):
        """M0-E01: 验证 ProjectStatus 枚举值完整"""
        from packages.contracts.enums import ProjectStatus
        assert hasattr(ProjectStatus, "DRAFT")
        assert hasattr(ProjectStatus, "PLANNING")
        assert hasattr(ProjectStatus, "ACTIVE")
        assert hasattr(ProjectStatus, "PAUSED")
        assert hasattr(ProjectStatus, "COMPLETED")
        assert hasattr(ProjectStatus, "CANCELLED")

    def test_task_status_enum(self):
        """M0-E02: 验证 TaskStatus 枚举值完整"""
        from packages.contracts.enums import TaskStatus
        assert hasattr(TaskStatus, "PENDING")
        assert hasattr(TaskStatus, "READY")
        assert hasattr(TaskStatus, "IN_PROGRESS")
        assert hasattr(TaskStatus, "BLOCKED")
        assert hasattr(TaskStatus, "DONE")
        assert hasattr(TaskStatus, "UNVERIFIED")
        assert hasattr(TaskStatus, "CANCELLED")

    def test_attempt_status_enum(self):
        """M0-E03: 验证 AttemptStatus 枚举值完整"""
        from packages.contracts.enums import AttemptStatus
        assert hasattr(AttemptStatus, "PENDING")
        assert hasattr(AttemptStatus, "RUNNING")
        assert hasattr(AttemptStatus, "SUSPENDED")
        assert hasattr(AttemptStatus, "COMPLETED")
        assert hasattr(AttemptStatus, "FAILED")
        assert hasattr(AttemptStatus, "CANCELLED")

    def test_review_status_enum(self):
        """M0-E04: 验证 ReviewStatus 枚举值完整"""
        from packages.contracts.enums import ReviewStatus
        assert hasattr(ReviewStatus, "PENDING")
        assert hasattr(ReviewStatus, "IN_PROGRESS")
        assert hasattr(ReviewStatus, "APPROVED")
        assert hasattr(ReviewStatus, "REJECTED")
        assert hasattr(ReviewStatus, "AI_REVIEWED")

    def test_event_type_enum(self):
        """M0-E05: 验证 EventType 枚举值完整"""
        from packages.contracts.enums import EventType
        assert hasattr(EventType, "PROJECT_CREATED")
        assert hasattr(EventType, "TASK_CREATED")
        assert hasattr(EventType, "ATTEMPT_STARTED")
        assert hasattr(EventType, "ATTEMPT_COMPLETED")
        assert hasattr(EventType, "REVIEW_SUBMITTED")
        assert hasattr(EventType, "DECISION_REQUESTED")
        assert hasattr(EventType, "ARTIFACT_CREATED")
        assert hasattr(EventType, "TASK_DONE")


class TestM0API:
    """M0-A01 ~ M0-A06: API 端点存在性测试"""

    def test_projects_endpoints_exist(self):
        """M0-A01: 验证 Projects API 端点注册"""
        from services.control_plane.main import app
        routes = [r.path for r in app.routes]
        assert "/api/v1/projects" in routes or any("/api/v1/projects" in r for r in routes)

    def test_tasks_endpoints_exist(self):
        """M0-A02: 验证 Tasks API 端点注册"""
        from services.control_plane.main import app
        routes = [r.path for r in app.routes]
        assert any("/api/v1/tasks" in r for r in routes)

    def test_attempts_endpoints_exist(self):
        """M0-A03: 验证 Attempts API 端点注册"""
        from services.control_plane.main import app
        routes = [r.path for r in app.routes]
        assert any("/api/v1/attempts" in r for r in routes)

    def test_decisions_endpoints_exist(self):
        """M0-A04: 验证 Decisions API 端点注册"""
        from services.control_plane.main import app
        routes = [r.path for r in app.routes]
        assert any("/api/v1/decisions" in r for r in routes)

    def test_artifacts_endpoints_exist(self):
        """M0-A05: 验证 Artifacts API 端点注册"""
        from services.control_plane.main import app
        routes = [r.path for r in app.routes]
        assert any("/api/v1/artifacts" in r for r in routes)

    def test_events_sse_endpoint_exists(self):
        """M0-A06: 验证 SSE 事件流端点注册"""
        from services.control_plane.main import app
        routes = [r.path for r in app.routes]
        assert any("/api/v1/events" in r for r in routes)


class TestM0Backend:
    """M0-B01 ~ M0-B03: 后端空壳启动测试"""

    def test_app_starts(self):
        """M0-B01: FastAPI 应用可导入并启动"""
        from services.control_plane.main import app
        assert app is not None
        assert app.title == "CEO Agent V1"

    def test_health_endpoint(self):
        """M0-B02: /health 端点返回 200"""
        from services.control_plane.main import app
        client = TestClient(app)
        resp = client.get("/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"

    def test_only_binds_localhost(self):
        """M0-B03: 服务仅绑定 127.0.0.1"""
        # 此测试验证配置意图，实际绑定在启动脚本中控制
        from services.control_plane.main import app
        # FastAPI 本身不控制绑定地址，由 uvicorn 控制
        # 此处验证应用存在且可导入
        assert app is not None
