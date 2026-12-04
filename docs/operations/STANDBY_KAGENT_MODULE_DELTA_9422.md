# #9422 — standby Python module comparison at pinned release

Pinned commit: **f085fdaefd0f3fd72bcac7d75637c1c26925418b**.

The reference inventory compares the installed **kagent Python source tree**
against the corresponding repository package at the pinned commit, using
Git blob hashes. The installed source has no Git checkout metadata; no
installed source is mutated for this inventory.

| Python file delta | Count |
| --- | ---: |
| Same relative name, different blob | 79 |
| Present only in pinned release | 69 |
| Present only in installed tree | 0 |

The standalone monitor module matches the pinned commit exactly. Existing
service units, the deployment-specific waiting wrapper, and secret
configuration are host-managed and were **not** treated as source-tree files.

A separate versioned candidate is mandatory. Copying only the executor
and controller files would omit the newly extracted dependencies.

## Changed files (79)

- __init__.py
- adapters.py
- agent_human_control.py
- browser_control_actions.py
- browser_control_observation.py
- calendar_contracts.py
- claw_automation.py
- claw_memory.py
- connections_center.py
- connector_platform.py
- connector_projection.py
- connector_trust.py
- contracts.py
- control_plane_broker_conformance.py
- document_export.py
- document_intake.py
- document_parser_contract.py
- document_parser_isolation.py
- dropbox_contracts.py
- e2b_provider_transport.py
- e2b_sandbox.py
- external_coding_agent.py
- file_intake_safety.py
- github_read_contracts.py
- gmail_connector.py
- gmail_contracts.py
- google_drive_artifact_upload.py
- google_drive_connector.py
- google_drive_multipart_transport.py
- google_drive_scope.py
- google_oauth_authority.py
- image_ocr_isolation.py
- kakao_business_contracts.py
- local_agent.py
- local_agent_broker_pairing_client.py
- local_agent_broker_pairing_handoff_entry.py
- local_agent_broker_production_entry.py
- local_agent_mesh_failover.py
- local_agent_meshcentral_command_port.py
- local_agent_meshcentral_desktop_port.py
- local_agent_meshcentral_private_reader.py
- local_agent_oracle_mesh_executor.py
- local_agent_oracle_mesh_read.py
- local_agent_resident_process.py
- local_agent_server_projection.py
- local_agent_verified_text_result.py
- local_agent_worktree_state.py
- local_resident_verified_text_delivery.py
- manual_intake.py
- mcp_transport.py
- notion_contracts.py
- onedrive_contracts.py
- ops_contracts.py
- ops_customer_quote.py
- ops_customer_quote_send.py
- ops_delivery_tracking.py
- ops_executive_brief.py
- ops_inbox.py
- ops_quote_compare_flow.py
- p01_adapter.py
- p01_approval_continuation.py
- p01_orchestration_client.py
- p01_resume.py
- p01_run_flow.py
- postgres_connector.py
- registered_document_skills.py
- run_persistence.py
- sandbox_conformance_harness.py
- sandbox_policy.py
- slack_contracts.py
- supervised_windows_excel_pdf.py
- supervised_windows_legacy_xls_pdf.py
- telegram_artifact_delivery.py
- telegram_contracts.py
- telegram_document_transport.py
- ui_events.py
- verification_commands.py
- verified_engine_text_read_plan_source.py
- windows_local_executor.py

## New files (69)

- connector_version_compat.py
- document_selection_child.py
- local_agent_gate_left.py
- local_agent_helper_attachment.py
- local_agent_mesh_command_phases.py
- local_agent_mesh_concurrency.py
- local_agent_mesh_console_minute.py
- local_agent_mesh_drive_command.py
- local_agent_mesh_drive_inventory.py
- local_agent_mesh_drive_reporter.py
- local_agent_mesh_evidence.py
- local_agent_mesh_failover_wiring.py
- local_agent_mesh_helper_command.py
- local_agent_mesh_helper_ready.py
- local_agent_mesh_process_wiring.py
- local_agent_mesh_range_read.py
- local_agent_mesh_self_heal.py
- local_agent_mesh_silent_release.py
- local_agent_mesh_silent_window.py
- local_agent_mesh_stall_watch.py
- local_agent_mesh_unexpected_failure.py
- local_agent_mesh_user_heartbeat.py
- local_agent_meshcentral_detached.py
- local_agent_meshcentral_dispatch_job.py
- local_agent_meshcentral_envelope.py
- local_agent_meshcentral_pid_handshake.py
- local_agent_meshcentral_process_port.py
- local_agent_meshcentral_resident_lane.py
- local_agent_meshcentral_staged_command.py
- local_agent_meshcentral_stop.py
- local_agent_meshcentral_sysinfo_port.py
- local_agent_oracle_background_shell.py
- local_agent_oracle_mesh_desktop_text.py
- local_agent_oracle_mesh_media.py
- local_agent_oracle_mesh_pending.py
- local_agent_oracle_user_mode.py
- local_agent_output_page.py
- local_agent_output_page_envelope.py
- local_agent_pc_image_preview.py
- local_agent_pc_image_transport.py
- local_agent_pc_job_folder_retention.py
- local_agent_pc_probe.py
- local_agent_production_request_port.py
- local_agent_queue_failover.py
- local_agent_result_payload.py
- local_agent_search_silent_cap.py
- local_agent_session_request.py
- local_agent_shell_streams.py
- local_agent_user_helper_guards.py
- local_agent_user_helper_outcome.py
- node_ref.py
- ops_product_listing.py
- ops_product_listing_channels.py
- ops_product_listing_cli.py
- ops_sales_order.py
- ops_sales_order_cli.py
- ops_sales_order_pilot.py
- pairing_tag_recarry.py
- pc_browser_child.py
- pc_browser_tools.py
- pc_correlation.py
- pc_document_binary_wire.py
- pc_file_search_adapter.py
- pc_query_adapter.py
- pc_remote_tools.py
- pc_self_heal_task.py
- pc_share_deadline.py
- presence_connected_carry.py
- reparse_guard.py

No installed Python module was observed as removed relative to the pinned
release. This is a **module-name/blob inventory**, not a guarantee of
application-level backwards compatibility, queue-data completeness or a
successful standby takeover.
