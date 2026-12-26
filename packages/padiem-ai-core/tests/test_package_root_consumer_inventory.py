from __future__ import annotations

import ast
from pathlib import Path

import padiem_ai_core as core


REPO_ROOT = Path(__file__).resolve().parents[3]
SKIP_PARTS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "dist",
    "build",
    "__pycache__",
}

EXPECTED_RUNTIME_ROOT_IMPORTS = {
    "apps/korean-ai-code-agent/src/kagent/external_coding_agent.py": frozenset(
        {
            "AgentContinuationState",
            "ApprovalOutcome",
            "ApprovalPause",
            "ApprovalRequirement",
            "ContinuationStatus",
            "VerifiedApprovalDecision",
        }
    ),
    "apps/korean-ai-code-agent/src/kagent/github_draft_pr.py": frozenset(
        {"ApprovalOutcome", "VerifiedApprovalDecision"}
    ),
    "apps/korean-ai-code-agent/src/kagent/github_pr_outbox.py": frozenset(
        {"ApprovalOutcome", "VerifiedApprovalDecision"}
    ),
    "apps/korean-ai-code-agent/src/kagent/ops_customer_quote_send.py": frozenset(
        {"ApprovalOutcome", "VerifiedApprovalDecision"}
    ),
    # #9124: the PC result rules the executor shares with the Chat host, a real module of the package.
    "apps/korean-ai-code-agent/src/kagent/local_agent_result_payload.py": frozenset(
        {"pc_result_text"}
    ),
    "apps/korean-ai-code-agent/src/kagent/ops_delivery_communication.py": frozenset(
        {"ApprovalOutcome", "VerifiedApprovalDecision"}
    ),
    "apps/korean-ai-code-agent/src/kagent/p01_adapter.py": frozenset(
        {
            "AgentProfile",
            "ExecutionContext",
            "ExecutionRequest",
            "OrchestrationEvent",
            "OrchestrationEventKind",
            "OrchestrationRequest",
            "OrchestrationResult",
        }
    ),
    "apps/korean-ai-code-agent/src/kagent/p01_approval_continuation.py": frozenset(
        {
            "OrchestrationError",
            "OrchestrationResult",
            "orchestration_result_from_public",
        }
    ),
    "apps/korean-ai-code-agent/src/kagent/p01_orchestration_client.py": frozenset(
        {
            "OrchestrationError",
            "OrchestrationRequest",
            "OrchestrationResult",
            "orchestration_result_from_public",
        }
    ),
    "apps/korean-ai-code-agent/src/kagent/p01_resume.py": frozenset(
        {
            "ApprovalOutcome",
            "ApprovalPause",
            "OrchestrationError",
            "OrchestrationEvent",
            "OrchestrationEventKind",
            "OrchestrationResult",
            "OrchestrationResumeRequest",
        }
    ),
    "apps/living-learning/app/ai/padiem_core.py": frozenset(
        {
            "AgentProfile",
            "B14ExecutionClient",
            "B14ExecutionConfig",
            "ErrorClass",
            "ExecutionRequest",
            "ExecutionResult",
            "ExecutionRuntime",
            "ExecutionRuntimeError",
        }
    ),
    "apps/padiem-ai-engine/app/approval_smoke_binding.py": frozenset(
        {
            "AgentExecutionBudget",
            "ApprovalPolicy",
            "BoundedAgentDefinition",
            "ToolAuthorizationContext",
            "ToolRegistrySnapshot",
            "ToolResourcePolicy",
            "ToolRuntime",
            "ToolRuntimeBinding",
            "ToolSideEffect",
            "ToolSpec",
            "TrustedAgentRuntimePolicy",
            "compile_agent_profile",
        }
    ),
    "apps/padiem-ai-engine/app/cloudflare_transport.py": frozenset(
        {
            "B14_CHAT_COMPLETIONS_PATH",
            "B14_STREAM_PREVIEW_PATH",
        }
    ),
    "apps/padiem-ai-engine/app/context_permission_wire.py": frozenset(
        {"ExecutionRequest"}
    ),
    "apps/padiem-ai-engine/app/continuation_binding.py": frozenset(
        {"ApprovalPause"}
    ),
    "apps/padiem-ai-engine/app/continuation_identity.py": frozenset(
        {
            "AgentPlan",
            "AgentRecoveryPolicy",
            "ExecutionContext",
            "ExecutionRequest",
            "request_fingerprint",
        }
    ),
    "apps/padiem-ai-engine/app/evidence_projection.py": frozenset(
        {
            "AcceptedVerification",
            "Evidence",
            "EvidenceGraph",
            "ExecutionResult",
            "GroundedResearchResult",
            "GroundedSynthesisResult",
            "OrchestrationResult",
            "StreamingExecutionEvent",
            "project_grounded_citations",
        }
    ),
    "apps/padiem-ai-engine/app/execution_admission_service.py": frozenset(
        {
            "ExecutionContext",
            "OrchestrationError",
            "OrchestrationRequest",
            "OrchestrationResumeRequest",
            "OrchestrationRunner",
        }
    ),
    "apps/padiem-ai-engine/app/execution_context_wire.py": frozenset(
        {"ExecutionContext"}
    ),
    "apps/padiem-ai-engine/app/idempotency_binding.py": frozenset(
        {
            "B14RouteMetadata",
            "ExecutionResult",
            "IdempotencyConflictError",
            "RunMetadata",
            "RunStatus",
            "UsageMetadata",
        }
    ),
    "apps/padiem-ai-engine/app/orchestration_identity_service.py": frozenset(
        {
            "ExecutionContext",
            "IdempotencyConflictError",
            "OrchestrationError",
            "OrchestrationRequest",
            "OrchestrationResumeRequest",
            "OrchestrationRunner",
        }
    ),
    "apps/padiem-ai-engine/app/orchestration_service.py": frozenset(
        {
            "AgentPlan",
            "AgentPlanStep",
            "AgentPlannerError",
            "AgentProfile",
            "AgentRecoveryError",
            "AgentRecoveryPolicy",
            "ApprovalOutcome",
            "ApprovalPause",
            "ApprovalRequirement",
            "BoundedAgentDefinition",
            "CompiledAgentProfile",
            "ExecutionContext",
            "ExecutionRequest",
            "ExecutionResult",
            "IdempotencyConflictError",
            "OrchestrationError",
            "OrchestrationEvent",
            "OrchestrationRequest",
            "OrchestrationResult",
            "OrchestrationResumeRequest",
            "OrchestrationRunner",
            "ToolAuthorizationContext",
            "VerifiedApprovalDecision",
            "request_fingerprint",
        }
    ),
    "apps/padiem-ai-engine/app/service.py": frozenset(
        {
            "AgentProfile",
            "ExecutionContext",
            "ExecutionRequest",
            "ExecutionResult",
            "ExecutionRuntimeError",
            "IdempotencyConflictError",
        }
    ),
    "apps/padiem-ai-engine/app/streaming_service.py": frozenset(
        {
            "ExecutionContext",
            "ExecutionRequest",
            "ExecutionRuntimeError",
            "StreamingExecutionEvent",
        }
    ),
    "apps/padiem-ai-engine/worker.py": frozenset(
        {
            "B14ExecutionClient",
            "B14StreamingClient",
            "ExecutionRuntime",
            "StreamingExecutionRuntime",
        }
    ),
    "apps/padiem-ai-engine/worker_identity.py": frozenset(
        {
            "B14ExecutionClient",
            "B14StreamingClient",
            "ExecutionRuntime",
            "StreamingExecutionRuntime",
        }
    ),
    "apps/padiem-ai-engine/app/connector_bindings.py": frozenset(
        {
            "AgentExecutionBudget",
            "BoundedAgentDefinition",
            "GMAIL_CANONICAL_TOOL_IDS",
            "GMAIL_CONNECTOR_ID",
            "GMAIL_CREATE_DRAFT_TOOL_ID",
            "GMAIL_DELETE_DRAFT_TOOL_ID",
            "GMAIL_DRAFT_CANONICAL_TOOL_IDS",
            "GmailReadPort",
            "ToolAuthorizationContext",
            "ToolRegistrySnapshot",
            "ToolResourcePolicy",
            "ToolRuntime",
            "ToolRuntimeBinding",
            "TrustedAgentRuntimePolicy",
            "compile_agent_profile",
            "gmail_draft_tool_specs",
            "gmail_read_tool_specs",
        }
    ),
    "apps/padiem-chat/app/b14_client.py": frozenset(
        {
            "AgentProfile",
            "B14ExecutionClient",
            "B14ExecutionConfig",
            "B14PostJSONTransport",
            "B14StreamingClient",
            "B14TransportResponse",
            "ExecutionRequest",
            "ExecutionRuntime",
            "ExecutionRuntimeError",
            "MAX_B14_RESPONSE_BYTES",
            "MultimodalExecutionRequest",
            "MultimodalExecutionRuntime",
            "StreamingExecutionRuntime",
        }
    ),
    "apps/padiem-chat/app/evidence.py": frozenset({"Evidence"}),
    "apps/padiem-chat/app/grounding.py": frozenset({"Evidence"}),
    "apps/padiem-chat/app/task_modes.py": frozenset({"AgentProfile"}),
    "apps/padiem-chat/app/web_tools.py": frozenset({"Evidence"}),
}


# Python also permits importing an owning submodule by name from the package.
# Track those consumers separately from the symbols in the public root API.
EXPECTED_ROOT_SUBMODULE_IMPORTS = {
    ("apps/padiem-chat/tests/test_9099_document_tier_limits.py", "pc_tool_limits"),
    ("apps/padiem-chat/tests/test_9099_document_tier_limits.py", "tier_limits"),
    ("packages/padiem-ai-core/tests/test_tier_limits.py", "pc_tool_limits"),
    ("packages/padiem-ai-core/tests/test_tier_limits.py", "tier_limits"),
    ("apps/padiem-chat/tests/test_9099_util_quote_and_export_limits.py", "pc_tool_limits"),
    ("apps/padiem-chat/tests/test_9099_util_quote_and_export_limits.py", "tier_limits"),
    # #9299 added this direct submodule import; pc_gateway.py is a real module of the package.
    ("apps/padiem-chat/tests/test_9124_connector_direct_door.py", "pc_gateway"),
    # #9346 decision proof that the BYOK probe allowance is not a tier limit.
    ("apps/padiem-chat/tests/test_9346_byok_key_lifecycle.py", "tier_limits"),
    ("apps/padiem-chat/tests/test_claw_runs_read_cost_261202.py", "pc_tool_limits"),
    # #9379 (ops 102): the copy-parts test replaces output_store._sync_directory to count each
    # folder sync; output_store.py is a real module of the package.
    ("apps/padiem-mesh-queue/tests/test_261203_output_copy_parts_102.py", "output_store"),
    # #10214 (chat swallowed-failure batch 27): the test patches extract_docx_text on this submodule.
    ("apps/padiem-chat/tests/test_10034_chat_remaining_batch27_swallowed_failure.py", "document_normalization"),
    # #10249: the file lane's direct-path tests read the header rules from pc_file_op_wire.py, a
    # real module of the package (the helper's copy and the queue are held equal to it).
    ("apps/padiem-chat/tests/test_261222_pc_file_direct_chat.py", "pc_file_op_wire"),
    ("apps/padiem-mesh-queue/tests/test_261222_helper_file_reads.py", "pc_file_op_wire"),
    ("apps/claw-connect/tests/test_261222_helper_file_ops.py", "pc_file_op_wire"),
    ("apps/claw-connect/tests/test_261222_helper_file_ops_powershell_parity.py", "pc_file_op_wire"),
    # #9124: the same rules for the second slice (name searches, deep listings, line reads).
    ("apps/padiem-chat/tests/test_261222_pc_file_direct_search_chat.py", "pc_file_op_wire"),
    ("apps/claw-connect/tests/test_261222_helper_file_search.py", "pc_file_op_wire"),
    # #9124: the same rules for the changes (write, edit, new folder), and the shared door take.
    ("apps/padiem-chat/tests/_support/pc_helper_door_take.py", "pc_file_op_wire"),
    ("apps/padiem-chat/tests/test_261224_pc_file_write_direct_chat.py", "pc_file_op_wire"),
    ("apps/padiem-mesh-queue/tests/test_261224_helper_file_writes.py", "pc_file_op_wire"),
    ("apps/padiem-mesh-queue/tests/_support/queue_helper_pc.py", "pc_file_op_wire"),
    # #9124: the same rules for one whole file.
    ("apps/padiem-mesh-queue/tests/test_261224_helper_whole_file.py", "pc_file_op_wire"),
    ("apps/padiem-mesh-queue/tests/test_261224_helper_whole_file_e2e.py", "pc_file_op_wire"),
    ("apps/padiem-mesh-queue/tests/test_261225_helper_direct_console_line.py", "pc_file_op_wire"),
    ("apps/claw-connect/tests/test_261224_helper_whole_file.py", "pc_file_op_wire"),
    # #9124: the same rules for a part of a document and the searches inside files.
    ("apps/padiem-mesh-queue/tests/test_261224_helper_document_e2e.py", "pc_file_op_wire"),
    ("apps/padiem-mesh-queue/tests/test_261224_helper_source_files.py", "pc_file_op_wire"),
    ("apps/padiem-mesh-queue/tests/test_261224_helper_large_write_e2e.py", "pc_file_op_wire"),
    ("apps/padiem-mesh-queue/tests/test_261224_helper_large_edit_e2e.py", "pc_file_op_wire"),
    ("apps/padiem-mesh-queue/tests/test_261224_helper_status_e2e.py", "pc_helper_ready"),
    ("apps/padiem-chat/tests/test_261225_admin_pc_update_failure.py", "pc_helper_ready"),
    ("apps/padiem-chat/tests/test_261224_pc_large_write_door.py", "pc_file_op_wire"),
    ("apps/claw-connect/tests/test_261224_helper_document_parser.py", "pc_file_op_wire"),
    ("apps/claw-connect/tests/test_261224_helper_file_write.py", "pc_file_op_wire"),
    ("apps/claw-connect/tests/test_261224_helper_file_move.py", "pc_file_op_wire"),
    ("apps/claw-connect/tests/test_261224_helper_file_write_powershell_parity.py", "pc_file_op_wire"),
    # #9124: the PC result rules the executor shares with the Chat host.
    ("apps/korean-ai-code-agent/src/kagent/local_agent_result_payload.py", "pc_result_text"),
    ("packages/padiem-ai-core/tests/test_261224_pc_file_result.py", "pc_file_result"),
}


def _iter_python_files() -> list[Path]:
    files: list[Path] = []
    for path in REPO_ROOT.rglob("*.py"):
        relative = path.relative_to(REPO_ROOT)
        if any(part in SKIP_PARTS for part in relative.parts):
            continue
        files.append(path)
    return sorted(files)


def _record(
    inventory: list[dict[str, object]],
    *,
    path: Path,
    line: int,
    kind: str,
    names: list[str],
) -> None:
    inventory.append(
        {
            "path": path.relative_to(REPO_ROOT).as_posix(),
            "line": line,
            "kind": kind,
            "names": sorted(names),
        }
    )


def collect_package_root_consumers() -> list[dict[str, object]]:
    inventory: list[dict[str, object]] = []

    for path in _iter_python_files():
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (SyntaxError, UnicodeDecodeError):
            continue
        except FileNotFoundError:
            # #4070 race guard. `_iter_python_files()` lists the tree first and
            # this loop reads each entry afterwards, so a file that another
            # concurrently running suite creates transiently (and deletes) can
            # disappear between the two passes. This inventory audits committed
            # sources; a path that no longer exists contributes nothing, so skip
            # it rather than failing the whole fail-closed CI lane.
            continue

        module_aliases: set[str] = set()

        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "padiem_ai_core":
                _record(
                    inventory,
                    path=path,
                    line=node.lineno,
                    kind="from_root",
                    names=[alias.name for alias in node.names],
                )

            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "padiem_ai_core":
                        local_name = alias.asname or "padiem_ai_core"
                        module_aliases.add(local_name)
                        _record(
                            inventory,
                            path=path,
                            line=node.lineno,
                            kind="module_import",
                            names=[local_name],
                        )

            if isinstance(node, ast.Call) and node.args:
                first_arg = node.args[0]
                if not isinstance(first_arg, ast.Constant) or first_arg.value != "padiem_ai_core":
                    continue

                if (
                    isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "importlib"
                    and node.func.attr == "import_module"
                ):
                    _record(
                        inventory,
                        path=path,
                        line=node.lineno,
                        kind="dynamic_module_import",
                        names=["padiem_ai_core"],
                    )
                elif isinstance(node.func, ast.Name) and node.func.id == "__import__":
                    _record(
                        inventory,
                        path=path,
                        line=node.lineno,
                        kind="dynamic_module_import",
                        names=["padiem_ai_core"],
                    )

        if module_aliases:
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id in module_aliases
                ):
                    _record(
                        inventory,
                        path=path,
                        line=node.lineno,
                        kind="root_attribute",
                        names=[node.attr],
                    )

                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "getattr"
                    and len(node.args) >= 2
                    and isinstance(node.args[0], ast.Name)
                    and node.args[0].id in module_aliases
                    and isinstance(node.args[1], ast.Constant)
                    and isinstance(node.args[1].value, str)
                ):
                    _record(
                        inventory,
                        path=path,
                        line=node.lineno,
                        kind="dynamic_root_attribute",
                        names=[node.args[1].value],
                    )

    return sorted(
        inventory,
        key=lambda item: (
            str(item["path"]),
            int(item["line"]),
            str(item["kind"]),
            tuple(item["names"]),
        ),
    )


def _is_test_path(path: str) -> bool:
    parts = Path(path).parts
    return "tests" in parts or Path(path).name.startswith("test_")


def _runtime_direct_root_imports(
    inventory: list[dict[str, object]],
) -> dict[str, frozenset[str]]:
    result: dict[str, set[str]] = {}
    for item in inventory:
        path = str(item["path"])
        if item["kind"] != "from_root" or _is_test_path(path):
            continue
        result.setdefault(path, set()).update(str(name) for name in item["names"])
    return {path: frozenset(names) for path, names in sorted(result.items())}


def test_runtime_package_root_consumers_match_compatibility_snapshot() -> None:
    inventory = collect_package_root_consumers()

    assert _runtime_direct_root_imports(inventory) == EXPECTED_RUNTIME_ROOT_IMPORTS

    runtime_non_direct = [
        item
        for item in inventory
        if not _is_test_path(str(item["path"])) and item["kind"] != "from_root"
    ]
    assert runtime_non_direct == []


def test_all_direct_root_imports_reference_declared_exports() -> None:
    exported = set(core.__all__)
    inventory = collect_package_root_consumers()

    direct_imports = [item for item in inventory if item["kind"] == "from_root"]
    assert direct_imports
    assert all("*" not in item["names"] for item in direct_imports)

    non_export_imports = {
        (str(item["path"]), str(name))
        for item in direct_imports
        for name in item["names"]
        if str(name) not in exported
    }
    assert non_export_imports == EXPECTED_ROOT_SUBMODULE_IMPORTS
    package_dir = Path(__file__).resolve().parents[1] / "padiem_ai_core"
    for _, module in non_export_imports:
        assert (package_dir / f"{module}.py").is_file()


def test_root_module_attribute_access_is_declared_or_audited_private_surface() -> None:
    exported = set(core.__all__)
    inventory = collect_package_root_consumers()
    allowed_private = {
        "__all__",
        "_TOOL_RUNTIME_EXPORTS",
        "_IMAGE_HELPER_EXPORTS",
    }

    undeclared = {
        str(name)
        for item in inventory
        if item["kind"] in {"root_attribute", "dynamic_root_attribute"}
        for name in item["names"]
        if str(name) not in exported and str(name) not in allowed_private
    }
    assert undeclared == set()


def test_no_dynamic_or_wildcard_package_root_imports() -> None:
    inventory = collect_package_root_consumers()

    assert [item for item in inventory if item["kind"] == "dynamic_module_import"] == []
    assert [
        item
        for item in inventory
        if item["kind"] == "from_root" and "*" in item["names"]
    ] == []
