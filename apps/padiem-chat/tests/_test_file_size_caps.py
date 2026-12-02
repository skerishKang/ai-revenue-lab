"""시험 파일 크기 개별 상한 사전 (#9347).

작성 시점(main 73816b58) 저장소 전체 시험 파일 중 이미 1,000 줄을 넘은 파일의
개별 상한이다. 값은 "지금 줄 수 + 100" 이며 상한 상향 금지.
줄 수는 실제 줄 수(splitlines)로 센다.

이 파일 자체는 데이터 사전이라 가드 대상에서 이름으로 제외한다.
"""

TEST_FILE_CAPS = {
    '.github/tests/test_b14_candidate_live_smoke.py': 1143,  # 지금 1043 + 100
    '.github/tests/test_b14_production_deploy_gate.py': 1930,  # 지금 1830 + 100
    '.github/tests/test_b54_engine_caller_registry_base_v1_b54_kagent_removal_gate.py': 1237,  # 지금 1137 + 100
    '.github/tests/test_b54_engine_caller_registry_overlay_rotation_gate.py': 1568,  # 지금 1468 + 100
    '.github/tests/test_b54_engine_caller_registry_v1_provision_gate.py': 1595,  # 지금 1495 + 100
    '.github/tests/test_b54_engine_deploy_gate_smoke.py': 1188,  # 지금 1088 + 100
    '.github/tests/test_b54_engine_pre_deploy_anchor_gate.py': 1149,  # 지금 1049 + 100
    '.github/tests/test_b54_engine_served_version_guard.py': 1429,  # 지금 1329 + 100
    '.github/tests/test_b62_ci_impact_scope_3989.py': 1292,  # 지금 1192 + 100
    '.github/tests/test_b62_claw_live_config_activation.py': 1967,  # 지금 1867 + 100
    '.github/tests/test_b62_d1_migrate_gate.py': 1137,  # 지금 1037 + 100
    '.github/tests/test_b66_cgi_final_handoff_smoke.py': 1151,  # 지금 1051 + 100
    'apps/b66-quote-adapter/tests/test_extraction_routing.py': 1118,  # 지금 1018 + 100
    'apps/claw-connect/tests/test_7564_install_lockdown_windows.py': 1201,  # 지금 1101 + 100
    'apps/claw-connect/tests/test_enrollment_contract.py': 1270,  # 지금 1170 + 100
    'apps/korean-ai-code-agent/tests/test_4139_mesh_command_executor.py': 1300,  # 지금 1200 + 100
    'apps/korean-ai-code-agent/tests/test_4139_oracle_mesh_executor.py': 1147,  # 지금 1047 + 100
    'apps/korean-ai-code-agent/tests/test_7987_mesh_helper_ready.py': 1707,  # 지금 1607 + 100
    'apps/korean-ai-code-agent/tests/test_claw_automation_scheduler_runtime.py': 1568,  # 지금 1468 + 100
    'apps/korean-ai-code-agent/tests/test_claw_skill_registry.py': 1175,  # 지금 1075 + 100
    'apps/korean-ai-code-agent/tests/test_dev_environment_3108.py': 1325,  # 지금 1225 + 100
    'apps/korean-ai-code-agent/tests/test_document_parser_process_isolation.py': 1235,  # 지금 1135 + 100
    'apps/korean-ai-code-agent/tests/test_e2b_provider_transport.py': 1414,  # 지금 1314 + 100
    'apps/korean-ai-code-agent/tests/test_hwpx_skill_edit.py': 1117,  # 지금 1017 + 100
    'apps/korean-ai-code-agent/tests/test_hwpx_skill_template_fill.py': 1129,  # 지금 1029 + 100
    'apps/korean-ai-code-agent/tests/test_image_ocr_2828.py': 2878,  # 지금 2778 + 100
    'apps/korean-ai-code-agent/tests/test_local_agent_durable_run_store.py': 1159,  # 지금 1059 + 100
    'apps/korean-ai-code-agent/tests/test_p01_orchestration_client.py': 1104,  # 지금 1004 + 100
    'apps/korean-ai-code-agent/tests/test_telegram_artifact_delivery.py': 1275,  # 지금 1175 + 100
    'apps/korean-ai-platform/tests/test_5318_b14_call_ledger.py': 1968,  # 지금 1868 + 100
    'apps/korean-ai-platform/tests/test_alpha1.py': 2133,  # 지금 2033 + 100
    'apps/korean-ai-platform/tests/test_streaming_gateway.py': 1278,  # 지금 1178 + 100
    'apps/living-fiction/tests/test_ai_openai_compat.py': 1167,  # 지금 1067 + 100
    'apps/living-fiction/tests/test_phase2b_acceptance.py': 1277,  # 지금 1177 + 100
    'apps/living-fiction/tests/test_structured_evidence_adversarial.py': 1336,  # 지금 1236 + 100
    'apps/living-travel/tests/integration/test_audit.py': 1690,  # 지금 1590 + 100
    'apps/padiem-ai-engine/tests/test_identity_enforcement.py': 1119,  # 지금 1019 + 100
    'apps/padiem-ai-engine/tests/test_orchestration_service.py': 2569,  # 지금 2469 + 100
    'apps/padiem-chat/tests/test_3933_b54_first_turn_grant.py': 1122,  # 지금 1022 + 100
    'apps/padiem-chat/tests/test_4139_mesh_command.py': 1117,  # 지금 1017 + 100
    'apps/padiem-chat/tests/test_5015_pc_work_context.py': 1613,  # 지금 1513 + 100
    'apps/padiem-chat/tests/test_5121_multi_provider_byok.py': 1498,  # 지금 1398 + 100
    'apps/padiem-chat/tests/test_5222_account_model_selection.py': 1123,  # 지금 1023 + 100
    'apps/padiem-chat/tests/test_5559_5561_5560_chat_claw_ui_261022.py': 1171,  # 지금 1071 + 100
    'apps/padiem-chat/tests/test_5574_frontend_pc_route_harness.py': 1487,  # 지금 1387 + 100
    'apps/padiem-chat/tests/test_5895_pc_file_exchange.py': 1126,  # 지금 1026 + 100
    'apps/padiem-chat/tests/test_7078_b_local_session_verify.py': 1202,  # 지금 1102 + 100
    'apps/padiem-chat/tests/test_8008_glass_composition_computed.py': 1538,  # 지금 1438 + 100
    'apps/padiem-chat/tests/test_8359_maintenance_host.py': 1264,  # 지금 1164 + 100
    'apps/padiem-chat/tests/test_account_deletion_261103.py': 1562,  # 지금 1462 + 100
    'apps/padiem-chat/tests/test_b54_claw_execute_progress_ui.py': 1126,  # 지금 1026 + 100
    'apps/padiem-chat/tests/test_b54_claw_execute_retry_ui.py': 1379,  # 지금 1279 + 100
    'apps/padiem-chat/tests/test_b54_connectors_surface_truthful.py': 1107,  # 지금 1007 + 100
    'apps/padiem-chat/tests/test_b62_3084_web_connect_this_computer.py': 1112,  # 지금 1012 + 100
    'apps/padiem-chat/tests/test_b62_3094_local_access_source_adapter.py': 1234,  # 지금 1134 + 100
    'apps/padiem-chat/tests/test_b62_connector_status_authenticated.py': 1237,  # 지금 1137 + 100
    'apps/padiem-chat/tests/test_b66_ai_conversation_4466.py': 1177,  # 지금 1077 + 100
    'apps/padiem-chat/tests/test_b66_template_source.py': 1364,  # 지금 1264 + 100
    'apps/padiem-chat/tests/test_calendar_ui_appointment_create.py': 1437,  # 지금 1337 + 100
    'apps/padiem-chat/tests/test_claw_automation_async_composition_seam.py': 1106,  # 지금 1006 + 100
    'apps/padiem-chat/tests/test_claw_automation_background_execution.py': 1230,  # 지금 1130 + 100
    'apps/padiem-chat/tests/test_claw_automation_due_workspace_discovery.py': 1248,  # 지금 1148 + 100
    'apps/padiem-chat/tests/test_claw_execution.py': 2461,  # 지금 2361 + 100
    'apps/padiem-chat/tests/test_claw_local_task_result_projection.py': 1924,  # 지금 1824 + 100
    'apps/padiem-chat/tests/test_oracle_mesh_read_return.py': 1709,  # 지금 1609 + 100
    'apps/padiem-chat/tests/test_padiem_calendar_phase_a.py': 1619,  # 지금 1519 + 100
    'apps/padiem-chat/tests/test_password_auth.py': 1865,  # 지금 1765 + 100
    'apps/padiem-chat/tests/test_public_streaming.py': 1155,  # 지금 1055 + 100
    'apps/padiem-chat/tests/test_r5_step5_conversation_module_7216.py': 1323,  # 지금 1223 + 100
    'apps/padiem-chat/tests/test_voice_composer_4643.py': 1377,  # 지금 1277 + 100
    'apps/padiem-council-apps/tests/_council_harness.js': 3044,  # 지금 2944 + 100
    'apps/padiem-desktop-shell/tests/support-bundle.test.ts': 1186,  # 지금 1086 + 100
    'apps/padiem-voice-stt/tests/test_voice_stt_worker_dispatch.py': 1439,  # 지금 1339 + 100
    'apps/personal-edition/tests/integration/test_generation_pipeline.py': 2069,  # 지금 1969 + 100
    'apps/personal-edition/tests/integration/test_generation_request_repository.py': 1193,  # 지금 1093 + 100
    'apps/personal-edition/tests/integration/test_participant_uiux.py': 1540,  # 지금 1440 + 100
    'apps/personal-edition/tests/integration/test_pg_migrations.py': 1595,  # 지금 1495 + 100
    'apps/personal-edition/tests/integration/test_web_workflow.py': 2874,  # 지금 2774 + 100
    'apps/personal-edition/tests/unit/test_db_runtime.py': 1131,  # 지금 1031 + 100
    'apps/personal-edition/tests/unit/test_external_provider.py': 1232,  # 지금 1132 + 100
    'apps/personal-video-archive/tests/integration/test_cto_acceptance.py': 1560,  # 지금 1460 + 100
    'apps/personal-video-archive/tests/test_static_preview.py': 1157,  # 지금 1057 + 100
    'deploy/host-com2/tests/test_deploy_from_main.py': 2753,  # 지금 2653 + 100
    'packages/padiem-ai-core/tests/test_document_normalization.py': 1167,  # 지금 1067 + 100
    'packages/padiem-control-plane/tests/test_connector_workspace_read_resolver.py': 1188,  # 지금 1088 + 100
    'packages/padiem-control-plane/tests/test_google_oauth_workspace_connector_state.py': 1561,  # 지금 1461 + 100
    'packages/padiem-control-plane/tests/test_local_agent_pc_access.py': 1151,  # 지금 1051 + 100
    'packages/padiem-control-plane/tests/test_padiem_connector_enrollment.py': 1689,  # 지금 1589 + 100
    'reference/business-67-padiem-legal-v1/tests/verify_browser.py': 1300,  # 지금 1200 + 100
    'tests/e2e/web_desktop_harness.py': 1117,  # 지금 1017 + 100
}
