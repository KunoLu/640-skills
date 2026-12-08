"""Run the native unittest scope once, with complete, disjoint CI shards."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import sys
import time
import unittest
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
UPGRADE_MODULES = (
    "test_onboard_upgrade", "test_sbtd_upgrade_inventory",
    "test_sbtd_upgrade_engine", "test_sbtd_upgrade_hosts",
    "test_sbtd_upgrade_retirement",
    "test_sbtd_cleanup_upgrade", "test_sbtd_cleanup_upgrade_integration",
    "test_onboard_windows_platform",
)
MACOS_MODULES = UPGRADE_MODULES + (
    "test_onboard_multi_projects", "test_global_mcp_installation",
    "test_onboard_external_skills",
    "test_rc3_installer_boundaries",
)
BOUND_SCOPE_CASES = (
    "test_sbtd_retirement.RetirementProofTests.test_restore_rechecks_intent_and_completion_after_the_publish_callback",
    "test_sbtd_retirement.RetirementProofTests.test_disposal_refuses_a_changed_original_after_final_evidence_check",
    "test_sbtd_deployment_boundaries.DeploymentBoundaryTests.test_followup_refuses_unavailable_predecessor_after_registration_discovery",
    "test_sbtd_upgrade_engine.UpgradeEngineTests.test_launcher_upgrade_rechecks_selected_configs_after_withdrawal",
    "test_sbtd_upgrade_engine.UpgradeEngineTests.test_upgrade_retirement_persists_publication_before_disposing_original",
    "test_sbtd_cleanup_legacy.RetirementArtifactTests.test_cumulative_retirement_carries_earlier_witness_during_retry",
    "test_sbtd_cleanup_legacy.RetirementArtifactTests.test_composed_retirement_refuses_publication_without_saved_intent",
    "test_global_mcp_installation.GlobalRetirementTests.test_init_refuses_skill_repair_with_unproved_omp_startup_scope",
    "test_global_mcp_installation.GlobalRetirementTests.test_init_preserves_bundled_skill_edited_during_staging",
    "test_global_mcp_installation.GlobalRetirementTests.test_bundled_skill_returns_edited_original_before_publication",
    "test_global_mcp_installation.GlobalRetirementTests.test_reset_rechecks_withdrawn_directory_before_publication",
    "test_global_mcp_installation.GlobalRetirementTests.test_reset_preview_and_cutover_protect_execution_paths_not_data",
    "test_global_mcp_installation.GlobalRetirementTests.test_reset_rechecks_withdrawn_external_skill_before_publication",
    "test_global_mcp_installation.GlobalRetirementTests.test_reset_rechecks_withdrawn_external_alias_before_disposal",
    "test_global_mcp_installation.GlobalRetirementTests.test_omp_reset_restores_external_original_if_dotenv_appears_after_withdrawal",
    "test_onboard_caveman_maintenance.CavemanMaintenanceTests.test_reset_caveman_failure_restores_only_attempt_owned_targets",
    "test_global_mcp_installation.GlobalRetirementTests.test_ordinary_reset_rechecks_withdrawn_skill_link_before_publication",
    "test_sbtd_handoff.HandoffTests.test_private_handoff_requires_both_git_views",
    "test_sbtd_handoff.HandoffTests.test_selected_index_must_be_bound_before_private_save",
    "test_sbtd_handoff.HandoffTests.test_disagreeing_index_names_are_refused_before_reading_either_index",
    "test_sbtd_handoff.HandoffTests.test_nested_bounded_checkout_cannot_authorize_non_git_handoff",
    "test_sbtd_task_state.TaskStoreTests.test_unproved_git_image_keeps_both_ignore_modes",
    "test_sbtd_identity.DeveloperIdentityTests.test_linked_checkout_reads_real_main_identity_without_copying_it",
    "test_sbtd_migration_files.MigrationFileTests.test_guarded_package_refuses_unavailable_backup_after_publication_guard",
    "test_sbtd_identity.DeveloperIdentityTests.test_bounded_inheritance_does_not_run_git_in_main_checkout",
    "test_sbtd_identity.DeveloperIdentityTests.test_bounded_inheritance_pins_main_metadata_until_identity_is_read",
    "test_sbtd_identity.DeveloperIdentityTests.test_bounded_invalid_metadata_blocks_before_identity_use",
    "test_sbtd_identity.DeveloperIdentityTests.test_bounded_identity_refuses_checkout_supplied_git_before_launch",
    "test_sbtd_identity.DeveloperIdentityTests.test_bounded_identity_checks_main_head_before_authorizing_first_write",
    "test_sbtd_identity.DeveloperIdentityTests.test_bounded_identity_allows_git_under_an_unrelated_installation_root",
    "test_sbtd_identity.DeveloperIdentityTests.test_bounded_linked_checkout_blocks_replaced_main",
    "test_sbtd_identity.DeveloperIdentityTests.test_bounded_standard_layouts_do_not_discover_a_repository",
    "test_sbtd_identity.DeveloperIdentityTests.test_bounded_unsupported_layout_refuses_first_write",
    "test_sbtd_identity.DeveloperIdentityTests.test_bounded_migration_revision_uses_held_checkout",
    "test_global_mcp_installation.GlobalRetirementTests.test_withdrawn_link_checks_dependencies_of_recognized_registrations",
    "test_global_mcp_installation.GlobalRetirementTests.test_reset_preserves_bundled_skill_registered_during_final_tree_check",
    "test_global_mcp_installation.GlobalRetirementTests.test_bundled_skill_restores_exact_original_on_publication_read_failure",
    "test_onboard_caveman_maintenance.CavemanMaintenanceTests.test_first_run_omp_optional_caveman_uses_only_the_bound_skills_root",
    "test_sbtd_migration_history_regressions.HandoffIgnoreReplayTests.test_inherited_ignore_case_requires_protection_in_both_modes",
    "test_sbtd_handoff.HandoffTests.test_ambiguous_ignore_case_never_authorizes_a_private_handoff",
    "test_sbtd_upgrade_engine.UpgradeEngineTests.test_launcher_replacement_keeps_recoverable_native_original",
    "test_sbtd_retirement.RetirementProofTests.test_receipt_save_failure_retains_a_measured_completion_for_rollback",
    "test_sbtd_cleanup_legacy.RetirementArtifactTests.test_cumulative_retirement_preserves_witness_after_saved_copy_loss",
    "test_global_mcp_installation.GlobalRetirementTests.test_init_protects_selected_observation_domains_without_launcher_or_receipt",
    "test_global_mcp_installation.GlobalRetirementTests.test_init_rechecks_selected_observation_overlap_at_skill_withdrawal",
    "test_global_mcp_installation.GlobalRetirementTests.test_reset_rechecks_primary_observation_at_rules_backup_and_publication",
    "test_global_mcp_installation.GlobalRetirementTests.test_reset_rechecks_receipt_bound_observation_at_rules_publication",
    "test_global_mcp_installation.GlobalRetirementTests.test_reset_protects_explicit_observation_domains_without_launcher_or_receipt",
    "test_global_mcp_installation.GlobalRetirementTests.test_reset_rechecks_explicit_observation_overlap_at_writes",
    "test_sbtd_task_state.TaskStoreTests.test_default_user_excludes_do_not_authorize_local_state",
    "test_sbtd_migration_history_regressions.HandoffIgnoreReplayTests.test_ambient_excludes_do_not_protect_migration_handoffs",
    "test_sbtd_migration_rc3_deploy.Rc3DeployCutoverTests.test_followup_replacement_preserves_original_when_exact_backup_is_unavailable",
    "test_sbtd_migration_history_regressions.HandoffIgnoreReplayTests.test_bound_handoff_replay_keeps_nested_ignore_precedence_with_git_overrides",
    "test_sbtd_migration_history_regressions.HandoffIgnoreReplayTests.test_operator_handoff_replay_skips_misplaced_scratch_before_creation",
    "test_sbtd_deployment_boundaries.DeploymentBoundaryTests.test_direct_bound_smoke_rejects_home_project",
    "test_sbtd_deployment_boundaries.DeploymentBoundaryTests.test_direct_bound_smoke_refuses_before_optional_project_reads",
    "test_rc3_launcher_cutover.LauncherCutoverRepairTests.test_bound_withdrawal_rechecks_relative_execution_operands",
    "test_sbtd_retirement.RetirementProofTests.test_relative_execution_operands_need_a_proven_cwd",
    "test_sbtd_retirement.RetirementProofTests.test_rootless_omp_observes_only_launcher_operands_without_authority",
)
POSIX_CUTOVER_CASES = (
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_bash_optional_caveman_after_mcp_uses_setup_binding",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_bash_optional_caveman_after_mcp_refuses_changed_skills_root",
    "test_install_sh_agent_cli_flow.BashInstallerAgentCliFlowTests.test_bash_upgrade_refuses_v1_engine_before_writes",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_bash_omp_external_staging_keeps_parent_binding",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_bash_omp_bundled_staging_keeps_parent_binding",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_bash_omp_rules_staging_keeps_parent_binding",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_bash_omp_menu_refuses_old_contract_before_writes",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_bash_omp_refuses_unbound_created_parent",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_bash_omp_menu_preserves_bound_redirect",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_bash_omp_menu_refuses_dangling_redirect",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_bash_omp_menu_rechecks_redirect_at_publication",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_bash_omp_menu_preserves_in_place_save_during_render",
    "test_sbtd_trellis_uninstall.ExecuteTests.test_vendor_launch_rechecks_footprint_and_paths_after_batch_guard",
    "test_sbtd_trellis_uninstall.ExecuteTests.test_vendor_launch_rechecks_binding_after_final_guard",
)

MACOS_CASES = (
    "test_sbtd_retirement.RetirementProofTests.test_native_retirement_requires_intent_and_backup_at_cutover",
    "test_sbtd_upgrade_retirement.RealRetirementUpgradeTests.test_darwin_upgrade_rechecks_backup_and_intent_at_native_cutover",
    "test_sbtd_native_cleanup_privacy.DarwinCleanupPrivacyTests.test_direct_cleanup_retains_intact_native_tree_on_late_original_loss",
    "test_sbtd_native_cleanup_privacy.DarwinCleanupPrivacyTests.test_direct_cleanup_uses_one_private_sibling_when_vault_device_differs",
    "test_sbtd_native_cleanup_privacy.DarwinCleanupPrivacyTests.test_direct_cleanup_refuses_cross_volume_custody_in_checkout",
    "test_sbtd_migration_cleanup.CleanupMigrationTests.test_cleanup_vendor_rechecks_retained_asset_at_launch",
    "test_sbtd_cleanup_boundaries.DarwinVendorBackupPrivacyTests.test_legacy_vendor_rechecks_selected_registration_at_launch",
    "test_sbtd_cleanup_boundaries.LegacyCleanupScopeTests.test_darwin_nonvendor_backup_refuses_unproved_file_before_original_bytes",
    "test_sbtd_migration_rc3_graft.HistoricalFollowupTests.test_darwin_followup_file_restore_refuses_unproved_destination_before_bytes",
    "test_sbtd_followup_batch.FollowupPredecessorGateTests.test_darwin_replacement_recovery_refuses_unproved_destination_before_bytes",
    *BOUND_SCOPE_CASES,
    *POSIX_CUTOVER_CASES,
    "test_sbtd_migration_history_regressions.HandoffIgnoreReplayTests.test_darwin_handoff_replay_refuses_rule_and_placeholder_acls_before_bytes",
    "test_sbtd_cleanup_boundaries.DarwinVendorBackupPrivacyTests.test_vendor_preserves_live_changes_during_recursive_backup_proof",
    "test_sbtd_cleanup_boundaries.DarwinVendorBackupPrivacyTests.test_vendor_rechecks_backup_after_final_planner_replay",
    "test_sbtd_cleanup_boundaries.DarwinVendorBackupPrivacyTests.test_legacy_vendor_rechecks_primary_after_final_planner_replay",
    "test_sbtd_cleanup_upgrade_integration.CleanupUpgradeIntegrationTests.test_darwin_versioned_direct_skill_removal_proves_original_fd_before_bytes",
    "test_sbtd_migration_files.MigrationFileTests.test_darwin_fresh_and_replacement_restore_refuse_staging_holder_drift",
    "test_sbtd_native_cleanup_privacy.DarwinCleanupPrivacyTests.test_restore_rechecks_holder_before_mode_replay_and_publication",
    "test_sbtd_cleanup_boundaries.DarwinVendorBackupPrivacyTests.test_private_vendor_files_and_trees_are_copied_and_reused",
    "test_sbtd_cleanup_boundaries.DarwinVendorBackupPrivacyTests.test_vendor_refuses_acl_on_reused_holders_and_nested_originals",
    "test_sbtd_cleanup_boundaries.DarwinVendorBackupPrivacyTests.test_vendor_proves_new_directories_before_populating",
    "test_sbtd_cleanup_boundaries.DarwinVendorBackupPrivacyTests.test_vendor_proves_file_fd_and_actual_vault_before_first_byte",
    "test_sbtd_cleanup_boundaries.DarwinVendorBackupPrivacyTests.test_vendor_refuses_privacy_revoked_after_final_caller_guard",
    "test_sbtd_cleanup_boundaries.DarwinVendorBackupPrivacyTests.test_legacy_cleanup_proves_primary_before_vendor_adapter",
    "test_sbtd_cleanup_boundaries.DarwinVendorBackupPrivacyTests.test_transition_primary_proves_its_intermediate_chain_before_copy",
    "test_sbtd_migration_cleanup.CleanupMigrationTests.test_cleanup_vendor_proves_manifest_vault_above_its_backup_base",
    "test_sbtd_migration_history_regressions.RetainedIgnorePrivacyTests.test_darwin_retained_ignore_replays_privately_outside_every_checkout",
    "test_sbtd_migration_history_regressions.RetainedIgnorePrivacyTests.test_darwin_retained_ignore_refuses_both_destination_acls_before_bytes",
    "test_sbtd_migration_history_regressions.RetainedIgnorePrivacyTests.test_darwin_retained_ignore_refuses_unproven_directory_chain",
    "test_sbtd_migration_history_regressions.RetainedIgnorePrivacyTests.test_darwin_retained_ignore_keeps_an_occupied_destination",
    "test_sbtd_deployment_boundaries.DeploymentBoundaryTests.test_darwin_bound_shadow_refuses_acls_before_writing_git_metadata",
    "test_sbtd_deployment_smoke.BoundMigrationSmokeTests.test_darwin_bound_smoke_refuses_unproved_child_home_before_launch",
    "test_sbtd_migration_history_regressions.OperatorHandoffPolicyTests.test_darwin_bound_inventory_and_handoff_refuse_acl_on_fresh_shadow",
    "test_sbtd_upgrade_hosts.HostPlatformNormalizationTests.test_custom_omp_plan_and_probe_ignore_unrelated_ambient_read_error",
    "test_sbtd_migration_rc3_deploy.Rc3DeployCutoverTests.test_partial_receipt_checks_no_touch_dependencies_of_successes",
    "test_sbtd_migration_rc3_deploy.Rc3DeployCutoverTests.test_partial_receipt_rechecks_no_touch_template_inside_shared_source",
    "test_sbtd_migration_rc3_deploy.Rc3DeployCutoverTests.test_no_touch_drift_after_smoke_blocks_deployment_publication",
    "test_sbtd_upgrade_hosts.HostPlatformNormalizationTests.test_custom_omp_plan_and_probe_ignore_unrelated_ambient_root_link",
    "test_sbtd_upgrade_hosts.HostPlatformNormalizationTests.test_custom_omp_probe_case_alias_inherits_only_selected_home_codex",
    "test_sbtd_upgrade_retirement.RealRetirementUpgradeTests.test_darwin_upgrade_retirement_checks_backup_acl_before_copy",
    "test_sbtd_upgrade_retirement.RealRetirementUpgradeTests.test_verify_unavailable_retirement_backup_keeps_independent_results",
    "test_sbtd_migration_history_regressions.OperatorHandoffPolicyTests.test_bound_handoff_uses_shadow_split_index_without_refreshing_live_metadata",
    "test_sbtd_task_state.TaskStoreTests.test_operator_git_preserves_parent_after_symlink_in_relative_path",
    "test_sbtd_migration_rc3_graft.PublicVerifyTests.test_darwin_mode_sidecar_acl_withholds_proof_but_keeps_byte_drift",
    "test_rc3_launcher_cutover.LauncherCutoverRepairTests.test_ordinary_project_setup_preserves_bsd_source_flags",
    "test_rc3_launcher_cutover.LauncherCutoverRepairTests.test_write_capture_rejects_bsd_flag_drift",
    "test_rc3_launcher_cutover.LauncherCutoverRepairTests.test_file_withdrawal_witness_precedes_posix_disposal",
    "test_sbtd_native_cleanup_privacy.DarwinCleanupPrivacyTests.test_restore_refuses_inherited_acl_before_copy",
    "test_sbtd_native_cleanup_privacy.DarwinCleanupPrivacyTests.test_checkpoint_requires_native_vault_privacy",
    "test_sbtd_native_cleanup_privacy.DarwinRetirementPrivacyTests.test_standalone_evidence_requires_native_privacy",
    "test_sbtd_native_cleanup_privacy.DarwinRetirementPrivacyTests.test_standalone_backup_checks_acl_before_copy",
    "test_sbtd_native_cleanup_privacy.DarwinRetirementPrivacyTests.test_standalone_intent_checks_acl_before_write",
    "test_sbtd_native_cleanup_privacy.DarwinRetirementPrivacyTests.test_standalone_retry_and_rollback_require_private_journals_and_backup",
    "test_sbtd_native_cleanup_privacy.DarwinRetirementPrivacyTests.test_standalone_cleanup_artifacts_require_native_privacy",
    "test_sbtd_cleanup_boundaries.VendorCleanupBoundaryTests.test_vendor_replay_cannot_leave_native_proof_stale_at_launch",
    "test_sbtd_deployment_boundaries.DeploymentBoundaryTests.test_project_rules_replacement_keeps_private_posix_mode",
    "test_sbtd_migration_history_regressions.OperatorHandoffPolicyTests.test_operator_index_blocks_plan_and_apply_of_absent_tracked_handoff",
    "test_sbtd_migration_history_regressions.HistoricalVerifyBoundaryTests.test_darwin_apply_originals_parent_with_acl_is_not_trusted",
    "test_rc3_host_capture_comparison.WriteCaptureBoundaryTests.test_nodump_change_is_visible_without_mode_or_content_drift",
    "test_sbtd_migration_files.MigrationFileTests.test_posix_restore_refuses_unrecorded_or_unreplayable_owner",
    "test_sbtd_cleanup_legacy.CleanupLegacyTests.test_nested_cleanup_candidates_across_directory_case_aliases_are_rejected",
    "test_sbtd_upgrade_retirement.RealRetirementUpgradeTests.test_omp_case_alias_withdrawal_survives_completed_removal",
    "test_global_mcp_installation.GlobalRetirementTests.test_reset_refuses_vault_inside_case_alias_of_replaced_skill",
    "test_sbtd_cleanup_legacy.RetirementArtifactTests.test_composed_omp_directory_alias_edits_once_and_rolls_back",
    "test_sbtd_migration_files.MigrationFileTests.test_guarded_directory_removal_preserves_late_native_metadata",
    "test_sbtd_migration_files.MigrationFileTests.test_guarded_directory_removal_preserves_late_byte_identical_replacement",
    "test_sbtd_cleanup_legacy.CleanupLegacyTests.test_darwin_cleanup_refuses_original_fork_and_wrong_sealed_mark_before_lock",
    "test_sbtd_cleanup_legacy.CleanupLegacyTests.test_darwin_directory_cleanup_keeps_late_resource_fork_on_next_member",
    "test_sbtd_cleanup_legacy.CleanupLegacyTests.test_darwin_vendor_refuses_late_native_drift_after_its_backups_exist",
    "test_sbtd_cleanup_legacy.CleanupLegacyTests.test_darwin_rollback_refuses_fork_drift_on_original_copies_and_live_files_without_writes",
    "test_sbtd_cleanup_legacy.CleanupLegacyTests.test_darwin_directory_rollback_rechecks_original_after_staging",
    "test_sbtd_cleanup_legacy.CleanupLegacyTests.test_darwin_rc2_retry_observes_pending_live_and_vendor_backup_without_granting_rollback",
    "test_sbtd_cleanup_legacy.CleanupLegacyTests.test_legacy_vendor_deleted_file_retries_forward_without_rollback",
    "test_sbtd_cleanup_legacy.CleanupLegacyTests.test_legacy_vendor_receipt_retries_without_claiming_unknown_modes",
    "test_sbtd_cleanup_legacy.CleanupLegacyTests.test_posix_pending_file_owner_is_preflighted_before_any_cleanup",
    "test_sbtd_cleanup_legacy.CleanupLegacyTests.test_trellis_0617_project_codex_file_effects_preserve_neighbors",
    "test_sbtd_cleanup_legacy.RetirementArtifactTests.test_grouped_rollback_requires_each_originally_present_fixed_root_launcher",
    "test_sbtd_cleanup_legacy.RetirementArtifactTests.test_standalone_cleanup_preserves_launchers_needed_for_rollback",
    "test_sbtd_cleanup_legacy.CleanupLegacyTests.test_cleanup_preserves_unproven_launchers_in_selected_domains",
    "test_sbtd_cleanup_legacy.RetirementArtifactTests.test_reset_rollback_requires_originally_dangling_launcher_to_stay_absent",
    "test_sbtd_cleanup_legacy.RetirementArtifactTests.test_reset_rollback_rechecks_launcher_after_registration_staging",
    "test_sbtd_cleanup_legacy.RetirementArtifactTests.test_darwin_composed_retirement_rechecks_live_and_backup_after_staging",
    "test_sbtd_cleanup_legacy.RetirementArtifactTests.test_darwin_composed_retirement_preserves_witness_when_stage_disposal_fails",
    "test_sbtd_cleanup_upgrade_integration.CleanupUpgradeIntegrationTests.test_versioned_retained_package_transition_requires_preview_and_supports_limited_recovery",
    "test_sbtd_cleanup_upgrade_integration.CleanupUpgradeIntegrationTests.test_versioned_cleanup_finalizes_unknown_receipt_and_recovers_proven_sibling",
)

WINDOWS_STANDARD_USER_CASES = (
    "test_sbtd_migration_rc3_deploy.Rc3DeployCutoverTests.test_reconciliation_refuses_report_privacy_drift_with_unchanged_bytes",
)

WINDOWS_CASES = (
    *WINDOWS_STANDARD_USER_CASES,
    "test_sbtd_task_state.TaskStoreTests.test_windows_case_distinct_git_images_are_not_the_same_file",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_optional_caveman_after_mcp_uses_setup_binding",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_optional_caveman_after_mcp_refuses_changed_skills_root",
    "test_sbtd_retirement.RetirementProofTests.test_windows_disposal_refuses_changed_permissions_even_with_unchanged_stamp",
    "test_sbtd_migration_files.MigrationFileTests.test_private_receipt_can_be_published_while_its_evidence_is_held",
    "test_sbtd_retirement.RetirementProofTests.test_windows_retirement_keeps_original_when_disposal_evidence_changes",
    "test_sbtd_cleanup_legacy.RetirementArtifactTests.test_windows_composed_retirement_keeps_original_without_durable_completion",
    "test_sbtd_deployment_boundaries.DeploymentBoundaryTests.test_windows_followup_requires_private_custody_at_acceptance",
    "test_sbtd_deployment_boundaries.DeploymentBoundaryTests.test_windows_reconciled_custody_follows_recorded_observer",
    "test_sbtd_deployment_boundaries.DeploymentBoundaryTests.test_windows_custody_requires_historical_member_proof_without_backfilling",
    "test_sbtd_windows_cleanup_tree.WindowsCleanupTreeTests.test_windows_recovery_keeps_failed_copy_outside_checkout",
    "test_sbtd_windows_cleanup_tree.WindowsCleanupTreeTests.test_windows_direct_cleanup_rechecks_bound_descendants_at_withdrawal",
    "test_sbtd_windows_cleanup_tree.WindowsCleanupTreeTests.test_windows_withdrawal_returns_exact_original_after_readback_refusal",
    "test_sbtd_windows_cleanup_tree.WindowsCleanupTreeTests.test_windows_restore_holds_original_and_sidecar_during_publication",
    "test_sbtd_deployment_boundaries.DeploymentBoundaryTests.test_windows_bound_deployment_creates_private_package_backup",
    "test_sbtd_deployment_boundaries.DeploymentBoundaryTests.test_windows_bound_deployment_refuses_unproven_package_backup",
    "test_sbtd_windows_cleanup_tree.WindowsCleanupTreeTests.test_windows_direct_cleanup_keeps_intact_tree_when_original_evidence_is_lost",
    "test_install_sh_agent_cli_flow.BashInstallerAgentCliFlowTests.test_powershell_upgrade_refuses_v1_engine_before_writes",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_omp_external_staging_keeps_parent_binding",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_omp_bundled_staging_keeps_parent_binding",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_omp_rules_staging_keeps_parent_binding",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_omp_menu_refuses_old_contract_before_writes",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_omp_refuses_unbound_created_parent",
    "test_sbtd_retirement.RetirementProofTests.test_native_retirement_requires_intent_and_backup_at_cutover",
    "test_sbtd_upgrade_retirement.RealRetirementUpgradeTests.test_windows_upgrade_rechecks_original_and_sidecar_at_native_cutovers",
    "test_sbtd_cleanup_upgrade_integration.CleanupUpgradeIntegrationTests.test_windows_v2_vendor_refuses_stale_launch_proofs",
    "test_sbtd_cleanup_upgrade_integration.CleanupUpgradeIntegrationTests.test_windows_transition_journal_refuses_late_candidate_proof_failure",
    "test_sbtd_probe_links.VerifyHostsProbeLinkTests.test_authorized_probe_passes_for_omp_host",
    "test_sbtd_probe_links.VerifyHostsProbeLinkTests.test_windows_omp_probe_refuses_unproved_directories_and_file_dacl_before_writes",
    *BOUND_SCOPE_CASES,
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_omp_menu_preserves_bound_redirect",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_omp_menu_refuses_dangling_redirect",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_omp_menu_rechecks_redirect_at_publication",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_omp_menu_preserves_in_place_save_during_render",
    "test_sbtd_cleanup_upgrade_integration.CleanupUpgradeIntegrationTests.test_windows_v2_vendor_reuses_original_on_retry_and_recovery",
    "test_sbtd_cleanup_upgrade_integration.CleanupUpgradeIntegrationTests.test_windows_v2_vendor_refuses_unbound_original_and_preserves_partial_outcome",
    "test_sbtd_upgrade_hosts.HostPlatformNormalizationTests.test_custom_omp_plan_and_probe_ignore_unrelated_ambient_read_error",
    "test_sbtd_migration_rc3_deploy.Rc3DeployCutoverTests.test_partial_receipt_checks_no_touch_dependencies_of_successes",
    "test_sbtd_migration_rc3_deploy.Rc3DeployCutoverTests.test_partial_receipt_rechecks_no_touch_template_inside_shared_source",
    "test_sbtd_migration_rc3_deploy.Rc3DeployCutoverTests.test_no_touch_drift_after_smoke_blocks_deployment_publication",
    "test_sbtd_cleanup_upgrade_integration.CleanupUpgradeIntegrationTests.test_cleanup_journal_disposal_failure_requires_reconciliation",
    "test_sbtd_cleanup_upgrade_integration.CleanupUpgradeIntegrationTests.test_recovery_journal_disposal_failure_requires_reconciliation",
    "test_sbtd_task_state.TaskStoreTests.test_operator_ignore_check_uses_the_selected_git",
    "test_sbtd_upgrade_hosts.HostPlatformNormalizationTests.test_custom_omp_plan_and_probe_ignore_unrelated_ambient_root_link",
    "test_sbtd_upgrade_hosts.HostPlatformNormalizationTests.test_custom_omp_probe_case_alias_inherits_only_selected_home_codex",
    "test_sbtd_upgrade_hosts.HostPlatformNormalizationTests.test_custom_omp_probe_refuses_case_distinct_profile_hardlink",
    "test_sbtd_upgrade_engine.UpgradeEngineTests.test_windows_upgrade_protects_case_distinct_bound_paths",
    "test_sbtd_upgrade_retirement.RealRetirementUpgradeTests.test_verify_unavailable_retirement_backup_keeps_independent_results",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_omp_mirror_when_setup_creates_root_for_global_agents",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_omp_mirror_when_setup_creates_root_for_skills",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_omp_setup_created_root_still_requires_mcp_consent",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_omp_mirror_refuses_unproved_agent_after_setup",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_omp_mirror_preserves_rules_added_after_setup",
    "test_rc3_launcher_cutover.LauncherCutoverRepairTests.test_windows_retirement_only_keeps_case_distinct_project_roots",
    "test_sbtd_migration_history_regressions.OperatorHandoffPolicyTests.test_bound_handoff_uses_shadow_split_index_without_refreshing_live_metadata",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_preflight_excludes_project_import_paths",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_omp_menu_creates_first_run_rules",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_omp_menu_preserves_operator_rules",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_omp_menu_respects_active_rules_root",
    "test_sbtd_cleanup_boundaries.LegacyCleanupScopeTests.test_windows_cleanup_keeps_case_distinct_project_roots",
    "test_sbtd_cleanup_boundaries.LegacyCleanupScopeTests.test_windows_cleanup_rejects_aliases_of_selected_project_roots",
    "test_sbtd_cleanup_upgrade_integration.CleanupUpgradeIntegrationTests.test_windows_transition_journal_privately_replaces_checkpoint",
    "test_sbtd_cleanup_upgrade_integration.CleanupUpgradeIntegrationTests.test_windows_transition_journal_refuses_unproven_privacy_without_writes",
    "test_sbtd_cleanup_upgrade_integration.CleanupUpgradeIntegrationTests.test_windows_transition_journal_compensates_or_retains_on_cutover_failure",
    "test_sbtd_cleanup_upgrade_integration.CleanupUpgradeIntegrationTests.test_windows_transition_journal_preserves_occupied_stage_name",
    "test_sbtd_deployment_smoke.DeploymentSmokeTests.test_windows_smoke_publishes_protected_json_and_markdown",
    "test_sbtd_deployment_smoke.DeploymentSmokeTests.test_windows_smoke_refuses_unproven_markdown_without_publishing_it",
    "test_sbtd_deployment_boundaries.DeploymentBoundaryTests.test_windows_bound_smoke_shadow_is_private_before_copy",
    "test_sbtd_deployment_boundaries.DeploymentBoundaryTests.test_operator_ignored_inventory_survives_deploy_reconcile_and_verify",
    "test_sbtd_upgrade_retirement.RealRetirementUpgradeTests.test_upgrade_accepts_physical_config_parent_alias",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_required_skill_failure_does_not_open_mcp_menu",
    "test_rc3_installer_boundaries.InstallerBoundaryTests.test_powershell_omp_menu_refuses_replaced_destination_with_same_state",
    "test_sbtd_native_cleanup_privacy.WindowsCleanupPrivacyTests.test_file_and_tree_holders_are_private_at_creation",
    "test_sbtd_cleanup_boundaries.LegacyCleanupScopeTests.test_windows_cleanup_keeps_case_distinct_profile_targets",
    "test_sbtd_deployment_boundaries.DeploymentBoundaryTests.test_windows_direct_bound_smoke_rejects_distinct_userprofile_project",
    "test_sbtd_migration_history_regressions.HistoricalVerifyBoundaryTests.test_cleaned_batch_reports_absence_and_independent_graft_drift",
    "test_sbtd_upgrade_retirement.RealRetirementUpgradeTests.test_upgrade_protects_distinct_case_selected_configuration_paths",
    "test_global_mcp_installation.GlobalRetirementTests.test_omp_reset_confirmation_uses_userprofile_for_both_preview_and_apply",
    "test_sbtd_cleanup_legacy.CleanupLegacyTests.test_windows_cleanup_protects_both_home_roots",
    "test_sbtd_cleanup_legacy.CleanupLegacyTests.test_windows_rc2_retry_keeps_historical_home_binding",
    "test_sbtd_omp_agents_target.BuildOperationsTargetTests.test_profile_targets_profile_agent_dir",
    "test_sbtd_migration_files.MigrationFileTests.test_windows_junction_is_rejected_before_snapshot_or_copy_reads_target",
    "test_sbtd_migration_files.MigrationFileTests.test_windows_private_directory_acl_gateway",
    "test_sbtd_migration_files.MigrationFileTests.test_windows_native_acl_proof_matches_the_powershell_oracle",
    "test_sbtd_migration_files.MigrationFileTests.test_windows_native_acl_distinguishes_empty_null_and_unreadable_dacls",
    "test_sbtd_migration_files.MigrationFileTests.test_historical_windows_tree_rechecks_earlier_child_metadata",
    "test_sbtd_migration_rc3_graft.PublicVerifyTests.test_public_verify_records_three_states_and_does_not_authorize_writes",
    "test_sbtd_project.ProjectMetadataTests.test_windows_containment_distinguishes_case_sensitive_project_roots",
    "test_sbtd_migration_files.MigrationFileTests.test_fresh_directory_reports_verified_publication_before_stage_disposal",
    "test_sbtd_migration_files.WindowsRetirementPermissionTests.test_native_edit_reports_verified_publication_before_held_original_disposal",
    "test_sbtd_windows_cleanup_tree.WindowsCleanupTreeTests.test_windows_cleanup_tree_restores_protected_nested_native_metadata",
    "test_sbtd_windows_cleanup_tree.WindowsCleanupTreeTests.test_windows_cleanup_tree_refuses_mode_acl_and_identity_only_drift",
    "test_sbtd_windows_cleanup_tree.WindowsCleanupTreeTests.test_windows_cleanup_tree_rechecks_private_native_proof_at_restore_cutover",
    "test_sbtd_windows_cleanup_tree.WindowsCleanupTreeTests.test_windows_cleanup_tree_refuses_file_or_directory_named_streams",
    "test_sbtd_windows_cleanup_tree.WindowsCleanupTreeTests.test_windows_cleanup_tree_reports_commit_before_holder_disposal",
    "test_sbtd_windows_cleanup_tree.WindowsCleanupTreeTests.test_windows_tree_refuses_ineligible_member_before_original_or_restore_staging",
    "test_sbtd_windows_cleanup_tree.WindowsCleanupTreeTests.test_windows_cleanup_tree_probes_live_delete_sharing_without_withdrawal",
    "test_sbtd_cleanup_legacy.RetirementArtifactTests.test_windows_cleanup_journals_verified_write_before_original_disposal",
    "test_sbtd_migration_files.WindowsRetirementPermissionTests.test_native_attribute_only_drift_blocks_before_withdrawal",
    "test_sbtd_migration_files.WindowsRetirementPermissionTests.test_unbound_or_unsupported_native_file_attributes_block_replay",
    "test_sbtd_migration_rc3_graft.PublicVerifyTests.test_signed_verify_accepts_archived_omp_scope_casing",
    "test_sbtd_cleanup_upgrade_integration.CleanupUpgradeIntegrationTests.test_versioned_retained_package_transition_requires_preview_and_supports_limited_recovery",
    "test_sbtd_cleanup_upgrade_integration.CleanupUpgradeIntegrationTests.test_versioned_cleanup_finalizes_unknown_receipt_and_recovers_proven_sibling",
    "test_sbtd_cleanup_upgrade_integration.CleanupUpgradeIntegrationTests.test_windows_versioned_cleanup_withholds_confirmation_for_nonprivate_tree",
    "test_sbtd_deployment_smoke.DeploymentSmokeTests.test_windows_smoke_rejects_both_configured_home_roots",
    "test_sbtd_deployment_smoke.DeploymentSmokeTests.test_windows_smoke_refuses_case_distinct_excludes_file",
    "test_sbtd_language_tooling.LanguageDetectionTests.test_bound_language_detection_skips_windows_junctions",
    "test_sbtd_migration_files.WindowsRetirementPermissionTests.test_exclusive_republication_is_required_before_live_withdrawal",
    "test_sbtd_migration_files.WindowsRetirementPermissionTests.test_failed_probe_cleanup_reports_its_actual_name",
    "test_sbtd_migration_files.WindowsRetirementPermissionTests.test_access_qualifiers_are_queried_and_not_replayed",
    "test_sbtd_migration_files.WindowsRetirementPermissionTests.test_native_file_guard_refuses_before_withdrawing_original",
    "test_sbtd_migration_files.WindowsRetirementPermissionTests.test_windows_stage_refuses_content_readers_before_materializing_candidate",
    "test_sbtd_migration_files.WindowsRetirementPermissionTests.test_windows_staged_acl_readback_drift_cannot_publish_or_witness",
    "test_sbtd_migration_files.WindowsRetirementPermissionTests.test_protected_file_permissions_survive_writes_removal_and_restore",
    "test_sbtd_migration_files.WindowsRetirementPermissionTests.test_unprotected_inherited_dacl_survives_a_write",
    "test_sbtd_migration_files.WindowsRetirementPermissionTests.test_null_and_empty_dacls_never_authorize_a_live_write",
    "test_sbtd_migration_files.WindowsRetirementPermissionTests.test_unassignable_owner_cannot_publish_a_candidate",
    "test_sbtd_migration_files.WindowsRetirementPermissionTests.test_publication_preserves_a_recreated_target_and_held_original",
    "test_sbtd_migration_files.WindowsRetirementPermissionTests.test_retirement_refuses_named_stream_without_modifying_either_stream",
    "test_sbtd_migration_files.WindowsRetirementPermissionTests.test_retirement_refuses_ntfs_extended_attributes",
    "test_sbtd_migration_files.WindowsRetirementPermissionTests.test_retirement_refuses_encryption_reported_by_held_handle",
    "test_sbtd_migration_files.WindowsRetirementPermissionTests.test_refuses_inherited_encryption_in_staged_candidate",
    "test_sbtd_migration_files.WindowsRetirementPermissionTests.test_write_and_removal_reject_a_byte_identical_replacement_at_exclusive_open",
    "test_sbtd_migration_files.WindowsRetirementPermissionTests.test_retains_held_original_on_acl_only_or_read_only_drift_after_publication",
    "test_sbtd_cleanup_legacy.CleanupLegacyTests.test_windows_legacy_rollback_requires_native_acl_evidence",
    "test_sbtd_upgrade_retirement.RealRetirementUpgradeTests.test_windows_native_retirement_edit_and_remove_restore_permissions",
    "test_sbtd_upgrade_retirement.RealRetirementUpgradeTests.test_windows_upgrade_preview_refuses_content_readable_retirement_without_plan",
    "test_sbtd_upgrade_retirement.RealRetirementUpgradeTests.test_windows_upgrade_recovers_verified_edit_when_original_disposal_fails",
    "test_sbtd_retirement.RetirementProofTests.test_windows_remove_and_restore_preserves_native_descriptor",
    "test_sbtd_retirement.RetirementProofTests.test_windows_retirement_artifacts_use_protected_dacls_without_inheritance",
    "test_sbtd_retirement.RetirementProofTests.test_windows_retirement_refuses_unproved_artifact_without_writing_bytes",
    "test_sbtd_cleanup_legacy.RetirementArtifactTests.test_windows_reset_retry_refuses_acl_only_drift",
    "test_sbtd_cleanup_legacy.RetirementArtifactTests.test_windows_retirement_refuses_content_read_acl_before_confirmation",
    "test_sbtd_cleanup_legacy.RetirementArtifactTests.test_windows_composed_cleanup_binds_acl_on_apply_retry_and_rollback",
    "test_sbtd_cleanup_legacy.RetirementArtifactTests.test_windows_vendor_overlap_blocks_before_execution",
    "test_sbtd_migration_files.MigrationFileTests.test_directory_removal_keeps_later_user_edit_and_new_file",
    "test_sbtd_migration_files.MigrationFileTests.test_directory_removal_preserves_replaced_capture_directory",
    "test_sbtd_migration_files.MigrationFileTests.test_directory_removal_reports_disappearing_holder_without_deleting_files",
    "test_sbtd_migration_files.MigrationFileTests.test_directory_removal_stops_when_holder_gains_unknown_content",
    "test_sbtd_migration_files.MigrationFileTests.test_conflicting_restore_reports_the_retained_object_without_overwriting",
    # The real cmd.exe shim execution pair is the only on-Windows proof of the
    # M03/M04 launcher fix; selection without execution must not pass.
    "test_onboard_windows_platform.WindowsShimExecutionTests.test_check_cli_tool_executes_cmd_shim_found_on_path",
    "test_onboard_windows_platform.WindowsShimExecutionTests.test_project_command_executes_cmd_shim_found_on_path",
)


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def select_cases(cases, target):
    """Keep native platform boundaries while eliminating overlapping selectors."""
    if target == "linux":
        return list(cases)
    selected = []
    for case in cases:
        identity = case.id()
        module = identity.split(".")[0]
        installer = module == "test_install_sh_agent_cli_flow"
        if target == "macos":
            keep = module in MACOS_MODULES or identity in MACOS_CASES or (
                installer and ".BashInstallerAgentCliFlowTests." in identity
            )
        else:
            keep = module in UPGRADE_MODULES or identity in WINDOWS_CASES or (
                installer and (".PowerShellInstallerAgentCliFlowTests." in identity or "powershell" in identity)
            )
        # Workflow contracts include native Git-ignore behavior, not only prose.
        keep = keep or module in (
            "test_workflow_contracts", "test_sbtd_probe_links",
            "test_sbtd_omp_sources", "test_sbtd_retirement",
        )
        if keep:
            selected.append(case)
    if target == "windows":
        missing = set(WINDOWS_CASES) - {case.id() for case in selected}
        if missing:
            raise ValueError(f"Required Windows cases missing: {sorted(missing)}")
    return selected


def fixture_unit(case):
    """Cases sharing a module or class fixture must run in one shard."""
    kind = type(case)
    module = sys.modules.get(kind.__module__)
    if hasattr(module, "setUpModule") or hasattr(module, "tearDownModule"):
        return kind.__module__
    base = unittest.TestCase
    if isinstance(case, base) and any(
        getattr(getattr(kind, name), "__func__", getattr(kind, name))
        is not getattr(base, name).__func__
        for name in ("setUpClass", "tearDownClass")
    ):
        return f"{kind.__module__}.{kind.__qualname__}"
    return case.id()


def fallback_weight(weights):
    """Median measured case seconds; never zero, so new tests still count."""
    known = sorted(weights.values())
    return max(known[len(known) // 2], 0.001) if known else 1.0


def unweighted(cases, weights):
    return sorted(case.id() for case in cases if case.id() not in weights)


def partition(cases, count, weights, *, standard_user_cases=()):
    """Balance fixture units. An optional final shard reserves complete standard-user units."""
    if count < 1:
        raise ValueError("Shard count must be positive")
    units = {}
    order = {}
    for index, case in enumerate(cases):
        identity = case.id()
        if identity in order:
            raise ValueError(f"Duplicate test identity: {identity}")
        order[identity] = index
        units.setdefault(fixture_unit(case), []).append(case)
    reserved = set(standard_user_cases)
    final = []
    if reserved:
        if count < 2 or not reserved.issubset(order):
            raise ValueError("Standard-user cases require a separate shard and complete discovery")
        for name, members in list(units.items()):
            ids = {case.id() for case in members}
            if ids & reserved:
                if not ids <= reserved:
                    raise ValueError("Cannot split a fixture between Windows identities")
                final.extend(units.pop(name))
        count -= 1
    fallback = fallback_weight(weights)
    unit_weights = {
        name: sum(weights.get(case.id(), fallback) for case in members)
        for name, members in units.items()
    }
    bins = [[] for _ in range(count)]
    totals = [0.0] * count
    for name in sorted(units, key=lambda name: (-unit_weights[name], name)):
        slot = min(range(count), key=lambda index: (totals[index], index))
        bins[slot].extend(units[name])
        totals[slot] += unit_weights[name]
    if reserved:
        bins.append(final)
    return [sorted(shard, key=lambda case: order[case.id()]) for shard in bins]


def latest_reports(directory, target):
    """Newest attempt of every shard report found under ``directory``."""
    candidates = {}
    for path in directory.rglob(f"{target}-*.json"):
        stem = path.stem.removeprefix(f"{target}-")
        if not stem.isdigit():
            continue
        if stem != str(int(stem)):
            raise ValueError(f"Noncanonical native shard filename: {path.name}")
        report = json.loads(path.read_text(encoding="utf-8"))
        attempt = report["run_attempt"]
        if type(attempt) is not int or attempt < 1:
            raise ValueError(f"Invalid native run attempt: {path}")
        candidates.setdefault(int(stem), []).append(report)
    newest = []
    for index in sorted(candidates):
        reports = candidates[index]
        attempt = max(report["run_attempt"] for report in reports)
        latest = [report for report in reports if report["run_attempt"] == attempt]
        if len(latest) != 1:
            raise ValueError(f"Ambiguous {target} shard {index} attempt {attempt}")
        newest.append(latest[0])
    return newest


def measured_weights(directory, target):
    """Per-case native seconds from one revision's complete, successful shards."""
    reports = latest_reports(directory, target)
    if not reports:
        raise FileNotFoundError(f"No {target} shard reports under {directory}")
    revisions = {report["source_sha"] for report in reports}
    if len(revisions) != 1:
        raise ValueError("Weights need successful shards from exactly one revision")
    sha = revisions.pop()
    if not sha:
        raise ValueError("Weights need an exact source revision")
    if len(reports) != reports[0]["shards"]:
        raise ValueError("Weights need exactly the declared shard set")
    verify_reports(directory, target, reports[0]["shards"], sha)
    seconds = {}
    for report in reports:
        measured = [row["id"] for row in report["cases"]]
        if len(measured) != len(set(measured)) or set(measured) != set(report["selected"]):
            raise ValueError("Weights need exactly one measurement per selected case")
        for row in report["cases"]:
            if row["id"] in seconds:
                raise ValueError("Weights contain a repeated measured case")
            seconds[row["id"]] = round(row["seconds"], 3)
    if set(seconds) != set(reports[0]["scope"]):
        raise ValueError("Weights need the complete measured scope")
    return sha, dict(sorted(seconds.items()))


def required_native_cases(target, identities):
    """Critical native checks must execute, not merely be selected and skipped."""
    required = set()
    case_sensitive = "test_sbtd_upgrade_inventory.PhysicalTargetPlanTests.test_case_sensitive_onboard_provider_uses_selected_installation"
    if target == "windows":
        required.update(WINDOWS_CASES)
        required.update((
            case_sensitive,
            "test_sbtd_upgrade_hosts.ShellResourceTests.test_selected_profile_is_neither_read_nor_executed_in_probe",
            "test_sbtd_upgrade_hosts.ShellResourceTests.test_windows_profile_is_not_rewritten_by_upgrade",
        ))
        required.update(identity for identity in identities
                        if identity.startswith("test_install_sh_agent_cli_flow.") and "powershell" in identity)
    elif target == "macos":
        required.update(MACOS_CASES)
    elif target == "linux":
        required.update((
            case_sensitive,
            *BOUND_SCOPE_CASES,
            *POSIX_CUTOVER_CASES,
            "test_sbtd_cleanup_legacy.CleanupLegacyTests.test_linux_vendor_refuses_saved_content_during_final_mode_check",
            "test_sbtd_cleanup_legacy.CleanupLegacyTests.test_linux_vendor_requires_original_and_registration_at_launch",
            "test_sbtd_deployment_boundaries.DeploymentBoundaryTests.test_followup_rechecks_recorded_omp_profile_and_selected_codex_hooks",
            "test_global_mcp_installation.GlobalRetirementTests.test_upgrade_holds_exact_retirement_locks_through_withdrawal_and_receipt",
            "test_sbtd_migration_rc3_graft.HistoricalFollowupTests.test_signed_followup_rechecks_the_bound_omp_profile_not_only_active_omp",
            "test_sbtd_cleanup_boundaries.LinuxVendorBackupTests.test_standalone_vendor_rechecks_live_scope_after_backup_scans",
            "test_sbtd_retirement.RetirementProofTests.test_native_retirement_requires_intent_and_backup_at_cutover",
            "test_sbtd_upgrade_retirement.RealRetirementUpgradeTests.test_linux_upgrade_retirement_refuses_named_acl_on_staged_file",
            "test_sbtd_upgrade_retirement.RealRetirementUpgradeTests.test_linux_upgrade_retirement_rechecks_private_original_at_mutation",
            "test_sbtd_upgrade_retirement.RealRetirementUpgradeTests.test_linux_retirement_edit_binds_the_saved_attempt_at_publication",
            "test_sbtd_upgrade_retirement.RealRetirementUpgradeTests.test_linux_edit_recovers_from_pre_disposal_witness_without_final_commit",
            "test_sbtd_migration_plan.MigrationAgentsNoTouchTests.test_project_only_ignore_write_is_refused_when_history_moves",
            "test_sbtd_upgrade_hosts.HostPlatformNormalizationTests.test_custom_omp_plan_and_probe_ignore_unrelated_ambient_read_error",
            "test_sbtd_migration_rc3_deploy.Rc3DeployCutoverTests.test_partial_receipt_checks_no_touch_dependencies_of_successes",
            "test_sbtd_migration_rc3_deploy.Rc3DeployCutoverTests.test_partial_receipt_rechecks_no_touch_template_inside_shared_source",
            "test_sbtd_migration_rc3_deploy.Rc3DeployCutoverTests.test_no_touch_drift_after_smoke_blocks_deployment_publication",
            "test_sbtd_upgrade_hosts.HostPlatformNormalizationTests.test_custom_omp_probe_refuses_case_distinct_profile_hardlink",
            "test_sbtd_migration_rc3_deploy.Rc3DeployCutoverTests.test_partial_omp_receipt_checks_only_successful_projects_and_their_dependencies",
            "test_sbtd_reconciliation_followup.ReconciledPredecessorFollowupTests.test_followup_reconcile_rechecks_report_and_provenance_after_final_scan",
            "test_sbtd_reconciliation_followup.ReconciledPredecessorFollowupTests.test_verify_rechecks_current_evidence_after_final_host_scan",
            "test_onboard_contracts.PathAliasContainmentTests.test_public_contract_keeps_distinct_case_sensitive_targets_separate",
            "test_sbtd_cleanup_upgrade_integration.CleanupUpgradeIntegrationTests.test_versioned_cleanup_refuses_unproven_linux_metadata",
            "test_sbtd_cleanup_legacy.RetirementArtifactTests.test_linux_standalone_retirement_refuses_named_access_acl_without_writes",
            "test_sbtd_cleanup_legacy.RetirementArtifactTests.test_linux_composed_retirement_rechecks_file_acl_after_staging",
            "test_sbtd_cleanup_legacy.CleanupLegacyTests.test_linux_cleanup_checks_tree_access_and_default_acls_and_restores_plain_tree",
            "test_sbtd_cleanup_legacy.CleanupLegacyTests.test_linux_cleanup_retains_acl_added_during_tree_withdrawal",
        ))
    return required


def unpassed_required(required, records):
    return sorted(set(required) - {row["id"] for row in records if row["status"] == "passed"})


class RecordedResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.records = []
        self.row = None

    def startTest(self, test):
        self.started = time.monotonic()
        self.row = {"id": test.id(), "status": "passed"}
        super().startTest(test)

    def addSkip(self, test, reason):
        if self.row is not None:
            self.row.update(status="skipped", reason=reason)
        super().addSkip(test, reason)

    def addError(self, test, error):
        if self.row is not None:
            self.row.update(status="error")
        super().addError(test, error)

    def addFailure(self, test, error):
        self.row.update(status="failed")
        super().addFailure(test, error)

    def addSubTest(self, test, subtest, error):
        if error is not None:
            self.row.update(status="failed-subtest")
        super().addSubTest(test, subtest, error)

    def addExpectedFailure(self, test, error):
        self.row.update(status="expected-failure")
        super().addExpectedFailure(test, error)

    def addUnexpectedSuccess(self, test):
        self.row.update(status="unexpected-success")
        super().addUnexpectedSuccess(test)

    def stopTest(self, test):
        self.row["seconds"] = time.monotonic() - self.started
        self.records.append(self.row)
        self.row = None
        super().stopTest(test)


def verify_reports(directory, target, count, sha, *, standard_user_cases=()):
    """Fail closed on absent, foreign-revision, overlapping or incomplete shards."""
    if not sha:
        raise ValueError("An exact validation SHA is required")
    scope = None
    selected = []
    for index in range(1, count + 1):
        candidates = []
        for path in directory.rglob(f"{target}-{index}.json"):
            report = json.loads(path.read_text(encoding="utf-8"))
            attempt = report["run_attempt"]
            if type(attempt) is not int or attempt < 1 or report["source_sha"] != sha:
                raise ValueError(f"Invalid native run identity: {path}")
            candidates.append((attempt, path, report))
        if not candidates:
            raise FileNotFoundError(f"Missing {target} shard {index}")
        newest = max(item[0] for item in candidates)
        latest = [item for item in candidates if item[0] == newest]
        if len(latest) != 1:
            raise ValueError(f"Ambiguous {target} shard {index} attempt {newest}")
        _, path, report = latest[0]
        if (report["source_sha"] != sha or report["platform"] != target
                or report["shard"] != index or report["shards"] != count
                or report["successful"] is not True):
            raise ValueError(f"Unsuccessful or mismatched shard: {path.name}")
        if standard_user_cases and index == count:
            expected = set(standard_user_cases)
            rows = report.get("cases", [])
            if (report.get("windows_standard_user") is not True
                    or report.get("skipped") != 0 or set(report["selected"]) != expected
                    or len(rows) != len(expected)
                    or {row["id"] for row in rows if row["status"] == "passed"} != expected):
                raise ValueError("Missing successful native standard-user evidence")
        if scope is None:
            scope = report["scope"]
        if report["scope"] != scope or not report["selected"]:
            raise ValueError(f"Inconsistent or empty shard: {path.name}")
        selected.extend(report["selected"])
    if scope is None or len(scope) != len(set(scope)):
        raise ValueError("Invalid full scope")
    if len(selected) != len(set(selected)) or set(selected) != set(scope):
        raise ValueError("Shard union is incomplete or overlapping")
    return len(scope)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", choices=("linux", "macos", "windows"), required=True)
    parser.add_argument("--shard", type=int, default=1)
    parser.add_argument("--shards", type=int, default=1)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--list", action="store_true", help="Emit selected IDs without executing tests")
    parser.add_argument("--verify-reports", action="store_true", help="Verify the complete downloaded shard union")
    parser.add_argument("--windows-standard-user-shard", action="store_true",
                        help="Reserve the final Windows shard for tests requiring a real non-admin account")
    parser.add_argument("--refresh-weights", action="store_true",
                        help="Rewrite this platform's scheduling weights from downloaded shard reports")
    args = parser.parse_args()
    if not 1 <= args.shard <= args.shards:
        parser.error("shard must be in 1..shards")
    if args.windows_standard_user_shard and (args.platform != "windows" or args.shards < 2):
        parser.error("A standard-user shard requires Windows and at least two shards")
    reserved = WINDOWS_STANDARD_USER_CASES if args.windows_standard_user_shard else ()
    weights_path = ROOT / ".github" / "test-weights.json"
    if args.refresh_weights:
        sha, seconds = measured_weights(args.output, args.platform)
        weights = json.loads(weights_path.read_text(encoding="utf-8"))
        weights[args.platform] = seconds
        weights["_measurement"][args.platform] = {"source_sha": sha, "cases": len(seconds)}
        weights_path.write_text(json.dumps(weights, indent=2) + "\n", encoding="utf-8")
        print(f"Recorded {len(seconds)} {args.platform} case weights from {sha}")
        return 0
    if args.verify_reports:
        count = verify_reports(args.output, args.platform, args.shards, os.environ.get("VALIDATION_SHA"),
                               standard_user_cases=reserved)
        print(f"Verified {count} distinct tests across all {args.shards} successful {args.platform} shards")
        return 0
    sys.path.insert(0, str(ROOT))
    loader = unittest.TestLoader()
    discovered = list(flatten(loader.discover(str(ROOT / "tests"), pattern="test_*.py")))
    if loader.errors:
        parser.error("Test discovery failed:\n" + "\n".join(loader.errors))
    cases = select_cases(discovered, args.platform)
    weights = json.loads(weights_path.read_text(encoding="utf-8")).get(args.platform, {})
    shards = partition(cases, args.shards, weights, standard_user_cases=reserved)
    selected = shards[args.shard - 1]
    if not selected:
        parser.error("Empty required shard")
    args.output.mkdir(parents=True, exist_ok=True)
    prefix = args.output / f"{args.platform}-{args.shard}"
    started = datetime.now(timezone.utc).isoformat()
    manifest = {"platform": args.platform, "shard": args.shard, "shards": args.shards,
                "scope": sorted(case.id() for case in cases), "selected": [case.id() for case in selected],
                "unweighted": unweighted(cases, weights) if args.shards > 1 else []}
    required = required_native_cases(args.platform, manifest["scope"])
    missing = required - set(manifest["scope"])
    if missing:
        parser.error(f"Required native cases missing from discovery: {sorted(missing)}")
    prefix.with_suffix(".inventory.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    if args.list:
        print(json.dumps(manifest, indent=2))
        return 0
    if reserved and args.shard == args.shards:
        import ctypes
        if os.name != "nt" or ctypes.windll.shell32.IsUserAnAdmin():
            parser.error("The standard-user shard must run natively under a non-admin Windows account")
        manifest["windows_standard_user"] = True
    tick = time.monotonic()
    result = unittest.TextTestRunner(verbosity=2, resultclass=RecordedResult).run(unittest.TestSuite(selected))
    native_failures = unpassed_required(required.intersection(manifest["selected"]), result.records)
    successful = result.wasSuccessful() and not native_failures
    if manifest.get("windows_standard_user") and result.skipped:
        successful = False
    report = {**manifest, "started_at": started, "finished_at": datetime.now(timezone.utc).isoformat(),
              "seconds": time.monotonic() - tick, "python": sys.version, "environment": platform.platform(),
              "source_sha": os.environ.get("VALIDATION_SHA"), "successful": successful,
              "evidence_source": "ci" if os.environ.get("GITHUB_ACTIONS") == "true" else "developer-local",
              "run_attempt": int(os.environ.get("GITHUB_RUN_ATTEMPT", "1")),
              "tests": result.testsRun, "skipped": len(result.skipped), "cases": result.records,
              "required_native_failures": native_failures,
              "skip_details": [(test.id(), reason) for test, reason in result.skipped],
              "failures": [(test.id(), message) for test, message in result.failures + result.errors]}
    prefix.with_suffix(".json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    prefix.with_suffix(".md").write_text(
        f"# 原生 CI 分片验证\n\n- 结果：{'通过' if successful else '失败'}\n"
        f"- 平台／分片：{args.platform} {args.shard}/{args.shards}\n"
        f"- SHA：`{report['source_sha']}`\n- 测试：{result.testsRun}；skip：{len(result.skipped)}\n"
        f"- 原生运行 attempt：{report['run_attempt']}；聚合允许同 SHA 的成功分片保留其真实较早 attempt。\n"
        f"- 耗时：{report['seconds']:.3f} 秒\n- 逐例结果、skip 原因及失败详情：同 stem JSON。\n"
        f"- 缺少调度权重的用例：{len(manifest['unweighted'])}（按中位数估算，仍全部执行；清单见 inventory）。\n"
        f"- Evidence Source: {report['evidence_source']}；rtk: skipped-for-report。\n"
        "- 仅证明此分片；全部必需分片及最低 TOML 依赖检查通过才通过聚合门禁。\n",
        encoding="utf-8",
    )
    print(f"Shard {args.shard}/{args.shards}: {result.testsRun} tests in {report['seconds']:.3f}s")
    if native_failures:
        print("Required native checks did not pass: " + ", ".join(native_failures), file=sys.stderr)
    return 0 if successful else 1


if __name__ == "__main__":
    raise SystemExit(main())
