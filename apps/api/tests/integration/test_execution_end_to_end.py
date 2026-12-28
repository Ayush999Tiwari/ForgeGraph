import json
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from docker.errors import DockerException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from forgegraph_api.core import execution_orchestrator
from forgegraph_api.core.sandbox import docker_sandbox_provider
from forgegraph_api.models.agent_plan import ExecutionPlan, ExecutionPlanStep
from forgegraph_api.models.conversation import Conversation
from forgegraph_api.models.execution import Execution
from forgegraph_api.models.sandbox import Sandbox
from forgegraph_api.models.user import User


class FakeMessage:
    def __init__(self, content=None, tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls

    def model_dump(self, exclude_none=True):
        result = {"role": "assistant"}
        if self.content is not None:
            result["content"] = self.content
        if self.tool_calls is not None:
            result["tool_calls"] = self.tool_calls
        return result


class FakeResponse:
    def __init__(self, content=None, tool_calls=None):
        self.choices = [
            SimpleNamespace(
                message=FakeMessage(content, tool_calls),
                finish_reason="tool_calls" if tool_calls else "stop",
            )
        ]
        self.usage = None
        self._hidden_params = {}


def _tool_call(call_id: str, name: str, arguments: dict) -> dict:
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(arguments),
        },
    }


@pytest.mark.asyncio
async def test_execution_runs_plan_tools_in_real_docker_sandbox(
    test_engine,
    tmp_path,
    monkeypatch,
):
    try:
        docker_sandbox_provider.client.ping()
    except DockerException as exc:
        if os.getenv("CI"):
            pytest.fail(f"Docker is required for the CI end-to-end test: {exc}")
        pytest.skip(f"Docker is unavailable: {exc}")

    session_factory = async_sessionmaker(
        test_engine,
        expire_on_commit=False,
    )
    monkeypatch.setattr(
        "forgegraph_api.core.sandbox.SessionLocal",
        session_factory,
    )

    workspace = tmp_path / "execution-workspace"
    workspace.mkdir()
    artifacts = tmp_path / "artifacts"
    monkeypatch.setenv("FORGEGRAPH_ARTIFACTS_DIR", str(artifacts))
    monkeypatch.setattr(
        execution_orchestrator,
        "create_execution_workspace",
        lambda execution_id, claim_generation: workspace,
    )

    async def no_repository_context(**kwargs):
        return []

    monkeypatch.setattr(
        execution_orchestrator,
        "retrieve_execution_repository_context",
        no_repository_context,
    )

    plan = {
        "goal": "Create and compile a small Python module.",
        "risk_level": "low",
        "requires_human_approval": False,
        "steps": [
            {
                "id": "create-module",
                "type": "implement",
                "description": "Create hello.py with a greet function.",
                "depends_on": [],
                "expected_files": [],
                "acceptance_criteria": [
                    "hello.py defines greet(name) and returns a greeting."
                ],
                "verification_required": False,
            }
        ],
    }
    execution_id = uuid4()
    call_count = 0

    async def fake_generate_completion(messages, **kwargs):
        nonlocal call_count
        call_count += 1

        if call_count == 1:
            return FakeResponse(content=json.dumps(plan))

        if call_count == 2:
            return FakeResponse(
                tool_calls=[
                    _tool_call(
                        "e2e-write-hello",
                        "write_file",
                        {
                            "path": "hello.py",
                            "content": (
                                "def greet(name: str) -> str:\n"
                                "    return f\"Hello, {name}!\"\n"
                            ),
                        },
                    ),
                    _tool_call(
                        "e2e-write-test",
                        "write_file",
                        {
                            "path": "test_hello.py",
                            "content": (
                                "import unittest\n"
                                "from hello import greet\n\n"
                                "class TestGreet(unittest.TestCase):\n"
                                "    def test_greet(self):\n"
                                "        self.assertEqual(greet('Ayush'), 'Hello, Ayush!')\n"
                            ),
                        },
                    ),
                ]
            )

        if call_count == 3:
            return FakeResponse(
                content=json.dumps(
                    {
                        "confirmed": [
                            "Created hello.py with the requested greet function."
                        ],
                        "inferred": [],
                        "missing_evidence": [],
                    }
                )
            )

        if call_count == 4:
            return FakeResponse(
                tool_calls=[
                    _tool_call(
                        "e2e-test-hello",
                        "run_command",
                        {
                            "command": ["python", "-m", "unittest", "-q"],
                            "timeout_seconds": 30,
                        },
                    ),
                    _tool_call(
                        "e2e-compile-hello",
                        "run_command",
                        {
                            "command": [
                                "python",
                                "-m",
                                "compileall",
                                "-q",
                                "hello.py",
                                "test_hello.py",
                            ],
                            "timeout_seconds": 30,
                        },
                    ),
                ]
            )

        if call_count == 5:
            return FakeResponse(
                content=json.dumps(
                    {
                        "verification_passed": True,
                        "tests_passed": True,
                        "build_passed": True,
                        "summary": (
                            "The unittest suite and Python compilation both passed."
                        ),
                        "acceptance_criteria_results": [
                            {
                                "criterion": "hello.py defines greet(name) and returns a greeting.",
                                "passed": True,
                                "evidence": (
                                    "unittest confirmed the greeting; compileall exited with 0."
                                ),
                                "source_step_keys": ["create-module"],
                            }
                        ],
                    }
                )
            )

        if call_count == 6:
            return FakeResponse(
                content="Created hello.py and successfully compiled it in Docker."
            )

        async with session_factory() as debug_db:
            failed_steps = await debug_db.execute(
                select(
                    ExecutionPlanStep.step_key,
                    ExecutionPlanStep.error_message,
                )
                .join(
                    ExecutionPlan,
                    ExecutionPlan.id == ExecutionPlanStep.plan_id,
                )
                .where(ExecutionPlan.execution_id == execution_id)
            )
            failure_details = failed_steps.all()

        raise AssertionError(
            f"Unexpected LLM call {call_count}; "
            f"prior step errors={failure_details}; "
            f"messages={messages[-2:]}"
        )

    monkeypatch.setattr(
        execution_orchestrator,
        "generate_completion",
        fake_generate_completion,
    )

    async with session_factory() as db:
        user = User(
            email=f"{execution_id}@forgegraph-e2e.local",
            password_hash="e2e-test-hash",
            is_active=True,
        )
        db.add(user)
        await db.flush()

        conversation = Conversation(
            user_id=user.id,
            title="Docker end-to-end execution",
        )
        db.add(conversation)
        await db.flush()

        execution = Execution(
            id=execution_id,
            conversation_id=conversation.id,
            status="queued",
            input="Create hello.py with a greet function and verify it compiles.",
            runtime_profile="python",
            claim_generation=0,
        )
        db.add(execution)
        await db.commit()

        result = await execution_orchestrator.process_execution(
            db,
            execution_id,
            session_factory,
        )

        assert result["status"] == "completed"
        assert call_count == 6
        assert (workspace / "hello.py").read_text(encoding="utf-8") == (
            "def greet(name: str) -> str:\n"
            "    return f\"Hello, {name}!\"\n"
        )
        assert (workspace / "test_hello.py").is_file()

        await db.refresh(execution)
        assert execution.status == "completed"

        output = json.loads(execution.output)
        assert output["verification_passed"] is True
        assert len(output["commands_executed"]) == 2
        assert all(
            command["exit_code"] == 0
            for command in output["commands_executed"]
        )
        assert output["artifacts"]["artifact_count"] == 2

        sandbox_result = await db.execute(
            select(Sandbox).where(Sandbox.execution_id == execution_id)
        )
        sandbox = sandbox_result.scalar_one()
        assert sandbox.status == "removed"
        assert docker_sandbox_provider.get_state(sandbox.container_id).value == "removed"

    assert Path(artifacts).is_dir()
