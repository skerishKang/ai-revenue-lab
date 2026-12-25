/* Admin operations center: one PC's helper state in plain words (#8192).
   The two ways a PC reports (its own helper, or the server's look at it) reach
   this file in the same fields, so they read the same. admin-ops.js draws the
   table; this file only chooses the words and which rows need somebody. */
(function () {
  "use strict";

  const NO_REPORT = "정보 없음", NOT_SEEN = "확인 안 됨";
  const RECORDS = new Map([["broken", "설치 기록 깨짐"], ["missing", "설치 기록 없음"],
    ["unknown", "설치 기록 " + NOT_SEEN]]);
  const RESULTS = new Map([["current", "최신"], ["pending", "확인 중"], ["success", "업데이트 완료"],
    ["hash_mismatch", "해시 불일치"], ["signature_mismatch", "서명 불일치"],
    ["download_failed", "내려받기 실패"], ["manifest_rejected", "버전 정보 거부"], ["deferred", "대기"],
    ["rollback", "롤백"], ["available", "새 버전 있음"], ["registration_failed", "자동 업데이트 등록 실패"],
    ["drift_repaired", "달라진 파일을 고침"], ["drift_repair_limited", "파일이 자꾸 달라져 고치기를 멈춤"],
    ["run_failed", "업데이트 실패"]]);
  const PROBLEMS = new Set(["hash_mismatch", "signature_mismatch", "download_failed", "manifest_rejected",
    "rollback", "registration_failed", "drift_repair_limited", "run_failed"]);
  const STEPS = new Map([["run", "시작"], ["status", "설치 기록 확인"], ["manifest", "새 버전 확인"],
    ["download", "내려받기"], ["hash", "받은 파일 확인"], ["replace", "새 파일로 바꾸기"]]);
  const REASONS = new Map();
  for (const [text, words] of [
    ["설치 기록이 깨짐", "invalid_install_record install_record_empty install_record_encoding install_record_truncated install_record_unreadable"],
    ["하던 업데이트의 상태를 확인하지 못함", "unverified_transaction update_journal_empty update_journal_encoding update_journal_truncated update_journal_unreadable"],
    ["설치된 파일이 기록과 다름", "installed_digest_mismatch drift_repair_unavailable drift_version_unknown"],
    ["파일이 자꾸 달라져 고치기를 멈춤", "drift_repair_limited"],
    ["도우미나 문서 파서 파일이 없음", "installed_pair_missing"],
    ["폴더나 파일의 권한이 안전하지 않음", "unsafe_owner_or_inheritance unsafe_write_access root_acl_unverified status_acl_changed replacement_acl_changed"],
    ["폴더나 파일이 다른 곳을 가리킴", "reparse_point pair_link_refused"],
    ["도우미 예약 작업이 설치한 모양과 다름", "unexpected_helper_task helper_task_unrecognized"],
    ["서버의 버전 정보가 올바르지 않음", "invalid_manifest invalid_manifest_path inconsistent_minimum partial_paired_manifest paired_manifest_invalid invalid_update_url unknown_version"],
    ["내려받지 못함", "update_redirect_or_response official_sha_unavailable"],
    ["내려받기 시간이 초과됨", "update_download_timeout"],
    ["내려받는 파일이 너무 큼", "update_too_large"],
    ["받은 파일이 발표한 파일과 다름", "candidate_digest_mismatch staged_digest_mismatch paired_manifest_hash_mismatch"],
    ["새 파일로 바꾸지 못함", "replace_failed replacement_digest_mismatch pair_replace_unverified paired_install_unverified"],
    ["전에 남은 파일 때문에 멈춤", "unexpected_backup unexpected_candidate unexpected_staging_file foreign_pair_file untrusted_existing_pair"],
    ["원래 파일을 보관하지 못함", "backup_copy_mismatch drift_backup_mismatch"],
    ["이전 버전으로 되돌리지 못함", "rollback_acl_changed rollback_backup_missing rollback_digest_mismatch rollback_helper_digest_mismatch rollback_manifest_digest_mismatch rollback_parser_digest_mismatch rollback_waiting"],
    ["실행 중인 도우미를 확인하지 못함", "process_path_unknown"],
    ["다른 업데이트가 이미 돌고 있음", "event_already_exists"],
  ]) for (const word of words.split(" ")) REASONS.set(word, text);

  function failure(item) {
    const step = item.update_failed_step, why = item.update_failed_error;
    const stopped = step ? "멈춘 단계: " + (STEPS.get(step) || step) + ", " : "";
    const reason = REASONS.has(why) ? "까닭: " + REASONS.get(why) : "까닭 모름" + (why ? " - " + why : "");
    return " (" + stopped + reason + ")";
  }

  function helper(item) {
    if (!item.received_at && !item.helper_version && !item.helper_build) return NO_REPORT;
    const record = RECORDS.get(item.install_record);
    if (record) return record;
    const version = item.helper_version
      ? item.helper_version + (item.helper_build ? " (" + item.helper_build + ")" : "")
      : item.helper_build || "버전 " + NOT_SEEN;
    const result = RESULTS.get(item.update_result);
    if (!result) return version;
    return version + " · " + result +
      (item.update_registration_error ? " (" + item.update_registration_error + ")" : "") +
      (item.update_result === "run_failed" ? failure(item) : "");
  }

  function problem(item) {
    return RECORDS.has(item.install_record) || PROBLEMS.has(item.update_result);
  }

  window.PadiemOpsPc = {
    helper, problem,
    missing: (item) => (item.received_at ? NOT_SEEN : NO_REPORT),
    /* Rows that need somebody first; every other order stays as the server gave it. */
    order: (items) => [...items.filter(problem), ...items.filter((item) => !problem(item))],
  };
})();
