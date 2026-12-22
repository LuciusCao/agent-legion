from server.app.services.failure_classification import (
    FAILURE_CATEGORIES,
    classify_failure,
    is_transient_retryable,
    resolve_failure_fields,
)
from shared.output_truncation import output_truncation_error


def test_category_vocabulary_is_fixed():
    assert set(FAILURE_CATEGORIES) == {"technical", "business", "unknown"}


def test_review_rejected_is_business():
    assert classify_failure(1, "review_rejected: key info item 2 is wrong") == (
        "business",
        "review_rejected",
    )


def test_exit_code_124_is_timeout():
    assert classify_failure(124, "") == ("technical", "timeout")


def test_agent_process_exited_124_message_is_timeout():
    assert classify_failure(None, "Agent process exited 124") == ("technical", "timeout")


def test_raw_terminated_is_provider_stream():
    assert classify_failure(1, "terminated") == ("technical", "provider_stream")


def test_terminated_matches_as_independent_word_only():
    assert classify_failure(1, "the run was terminated by signal") == (
        "technical",
        "provider_stream",
    )
    assert classify_failure(1, "preterminated state") == ("unknown", "unknown")


def test_connection_error_is_provider_stream():
    assert classify_failure(1, "Connection error.") == ("technical", "provider_stream")


def test_pi_wrapped_stream_errors_are_provider_stream():
    assert classify_failure(1, "Pi model call failed: terminated") == (
        "technical",
        "provider_stream",
    )
    assert classify_failure(1, "Pi model call failed: Connection error.") == (
        "technical",
        "provider_stream",
    )


def test_pi_model_call_failure_without_stream_pattern_is_provider_request():
    assert classify_failure(1, "Pi model call failed: HTTP 500 from provider") == (
        "technical",
        "provider_request",
    )


def test_cms_auth_errors():
    assert classify_failure(1, "CmsClientError: token refresh failed") == (
        "technical",
        "cms_auth",
    )
    assert classify_failure(1, "CMS token expired") == ("technical", "cms_auth")
    # intake_items fail-fast on in-band CMS error payloads (schema v34).
    assert classify_failure(
        1, "CmsClientError: CMS 返回错误: code=10015 message=JWT验证失败 (question_id=q-1)"
    ) == ("technical", "cms_auth")


def test_cms_empty_stem_is_business_source_missing():
    # 空题干是源数据本身不可用（CmsEmptyStemError）：重跑无用，也不是凭据问题。
    assert classify_failure(1, "CmsEmptyStemError: CMS 响应缺少题干 (question_id=q-1)") == (
        "business",
        "source_missing",
    )


def test_cms_transport_failures_are_transient_cms_request():
    # 5xx/超时/DNS 等传输层失败不是凭据问题，走 lease finish 的有限次重试。
    category, detail = classify_failure(
        1, "CmsClientError: CMS request failed: 500 Server Error: Internal Server Error"
    )
    assert (category, detail) == ("technical", "cms_request")
    assert is_transient_retryable(detail)


def test_cms_transport_timeout_is_cms_request_not_timeout():
    # CMS 读超时消息同时含 "timed out"：必须先命中 cms_request。
    category, detail = classify_failure(
        1,
        "CmsClientError: CMS request failed: HTTPSConnectionPool(host='cms.example', "
        "port=443): Read timed out. (read timeout=15)",
    )
    assert (category, detail) == ("technical", "cms_request")
    assert is_transient_retryable(detail)


def test_dispatch_connection_failures_are_technical_connection_config():
    assert classify_failure(None, "connection 'cms-internal' 不存在") == (
        "technical",
        "connection_config",
    )
    assert classify_failure(None, "connection 'cms-internal' 已停用") == (
        "technical",
        "connection_config",
    )
    assert classify_failure(
        None, "connection 'cms-internal' 获取 token 失败: CMS token request failed: down"
    ) == ("technical", "connection_config")
    # 包裹的原因里含 "timed out" 时也必须归 connection_config 而非 timeout。
    assert classify_failure(
        None,
        "connection 'cms-internal' 获取 token 失败: CMS token request failed: "
        "HTTPSConnectionPool(host='t.example', port=443): Read timed out.",
    ) == ("technical", "connection_config")


def test_resource_limit_errors():
    assert classify_failure(1, "OSError: [Errno 24] Too many open files") == (
        "technical",
        "resource_limit",
    )
    assert classify_failure(1, "Too many open files") == ("technical", "resource_limit")


def test_missing_outputs_is_output_missing():
    # A finished run without artifacts is technical: with a mature workflow the
    # pipeline, not the content, is the usual suspect.
    assert classify_failure(1, "Missing outputs: key_info.json") == (
        "technical",
        "output_missing",
    )
    assert classify_failure(1, "Agent Worker did not report output artifacts") == (
        "technical",
        "output_missing",
    )


def test_work_dir_missing_prep_failure_is_technical_work_dir_missing():
    """#1147：Worker prep 降级标记的「运行目录缺失」是基建事故（agent/运维
    删了运行目录），与「agent 无产出」（output_missing，执行问题）分流——
    值班可按 detail 路由。errno 文案不得把它吞成 execution_error。"""
    assert classify_failure(
        1,
        "[work-dir-missing] result preparation failed: [Errno 2] No such file or directory: "
        "'/var/lib/agent-worker/exec-1/job/runs/node_a/worker'; "
        "evidence preserved at /state/evidence/exec-1__node_a",
    ) == ("technical", "work_dir_missing")


def test_prep_failure_without_marker_stays_execution_error():
    """无 marker 的 prep 失败（目录健在、构建失败）保持 execution_error 归因。"""
    assert classify_failure(
        1, "result preparation failed: [Errno 2] No such file or directory: '/etc/missing'"
    ) == ("technical", "execution_error")


def test_output_truncation_is_technical_output_truncated():
    # #952: the per-call output limit (thinking included) left outputs missing.
    message = output_truncation_error(1, ["report.json"])
    assert classify_failure(0, message) == ("technical", "output_truncated")
    assert classify_failure(1, message) == ("technical", "output_truncated")


def test_unpack_failure_is_technical_execution_error():
    assert classify_failure(1, "failed to unpack Agent result: bad archive") == (
        "technical",
        "execution_error",
    )


def test_other_process_exit_codes_are_unknown_execution_error():
    assert classify_failure(2, "Agent process exited 2") == ("unknown", "execution_error")


def test_unrecognized_failures_fall_back_to_unknown():
    assert classify_failure(1, "something completely unexpected happened") == (
        "unknown",
        "unknown",
    )
    assert classify_failure(None, "") == ("unknown", "unknown")


def test_rule_priority_review_rejected_beats_stream_pattern():
    assert classify_failure(1, "review_rejected: output was terminated early") == (
        "business",
        "review_rejected",
    )


def test_rule_priority_timeout_beats_generic_exit():
    assert classify_failure(124, "Agent process exited 124") == ("technical", "timeout")


def test_skill_validator_rejection_is_business():
    assert classify_failure(
        1,
        "content review rejected by skill v1.0.2 validator: "
        "review_status/recommendation did not pass",
    ) == ("business", "review_rejected")


def test_timed_out_message_is_timeout():
    assert classify_failure(1, "openclaw command timed out") == ("technical", "timeout")
    assert classify_failure(1, "timed out") == ("technical", "timeout")


def test_executor_not_registered_is_technical():
    assert classify_failure(None, "Executor 'pi' is not registered") == (
        "technical",
        "executor_unregistered",
    )


def test_worker_interrupted_and_lease_expired_are_worker_orphaned():
    assert classify_failure(-1, "worker interrupted before restart") == (
        "technical",
        "worker_orphaned",
    )
    assert classify_failure(None, "lease expired") == ("technical", "worker_orphaned")


def test_disk_full_is_resource_limit():
    assert classify_failure(1, "[Errno 28] No space left on device: '/data/jobs/x'") == (
        "technical",
        "resource_limit",
    )
    assert classify_failure(1, "No space left on device") == (
        "technical",
        "resource_limit",
    )


def test_output_validation_rejected_is_business():
    assert classify_failure(
        1, "Output validation failed: Review rejected key_info items: ki_04858a24"
    ) == ("business", "review_rejected")


def test_missing_outputs_after_pi_run_is_output_missing():
    assert classify_failure(1, "Missing outputs after Pi run: key_info_raw.json") == (
        "technical",
        "output_missing",
    )
    assert classify_failure(1, "missing outputs: subtitles_reviewed.srt") == (
        "technical",
        "output_missing",
    )
    assert classify_failure(1, "Missing required file: subtitle_review_report.json") == (
        "technical",
        "output_missing",
    )


def test_heartbeat_expired_is_worker_orphaned():
    assert classify_failure(None, "Agent Worker heartbeat expired") == (
        "technical",
        "worker_orphaned",
    )


def test_stale_agent_definition_is_technical():
    assert classify_failure(
        None,
        "Agent definition 'generator-v1' was disabled or changed while the request was queued",
    ) == ("technical", "stale_definition")


def test_unresolved_manifest_model_is_technical():
    # 旧 guard 文案（agent 配置治理前）与现文案（provider/model 对）都归一类。
    assert classify_failure(
        None,
        "Agent request manifest has unresolved model '': no Worker could ever claim it; "
        "declare the model via the node/agent execution settings",
    ) == ("technical", "unresolved_model")
    assert classify_failure(
        None,
        "Agent request manifest has unresolved provider/model 'gateway'/'': no Worker "
        "could ever claim it; declare them via the node execution settings or the "
        "workspace defaults",
    ) == ("technical", "unresolved_model")


def test_http_502_is_provider_request():
    assert classify_failure(
        1, "HTTPError: 502 Server Error: Bad Gateway for url: http://account.internal/x"
    ) == ("technical", "provider_request")


def test_resolve_failure_fields_only_classifies_failed_runs():
    assert resolve_failure_fields("completed", 0, "") == ("", "")
    assert resolve_failure_fields("cancelled", 1, "terminated") == ("", "")


def test_resolve_failure_fields_prefers_declared_classification():
    assert resolve_failure_fields(
        "failed", None, "orphaned recovery", "technical", "worker_orphaned"
    ) == (
        "technical",
        "worker_orphaned",
    )


def test_resolve_failure_fields_classifies_when_undeclared():
    assert resolve_failure_fields("failed", 1, "terminated") == (
        "technical",
        "provider_stream",
    )


def test_output_validation_failure_is_business_output_invalid():
    assert classify_failure(
        1, "Output validation failed: related_key_info_id must be 'ki_{uuid}'"
    ) == ("business", "output_invalid")
    assert classify_failure(
        1,
        "Output validation failed: review_result.json: content review did not pass: "
        "review_status='pending_review'",
    ) == ("business", "output_invalid")


def test_agent_output_validation_contract_detail_cannot_fake_timeout():
    assert classify_failure(
        1,
        "Agent output validation failed (mode=contract); "
        "violations: report.md: required heading `## timed out`",
    ) == ("business", "output_invalid")


def test_agent_output_validation_existence_filename_cannot_fake_database():
    assert classify_failure(
        1,
        "Agent output validation failed (mode=existence); missing outputs: database is locked.json",
    ) == ("technical", "output_missing")


def test_agent_output_validation_mode_matrix():
    cases = [
        (
            "Agent output validation failed (mode=existence); missing outputs: output.json",
            ("technical", "output_missing"),
        ),
        (
            "Agent output validation failed (mode=contract); violations: "
            "output.json: too short: 5 characters after trimming; "
            "output.json: missing required heading `## Summary`",
            ("business", "output_invalid"),
        ),
        (
            "Agent output validation failed (mode=contract); violations: "
            "contract parse error: invalid contract structure; missing outputs: output.json",
            ("business", "output_invalid"),
        ),
        (
            "Agent output validation failed (mode=contract); violations: "
            "output.json: invalid JSON: expected value at line 1 column 1",
            ("business", "output_invalid"),
        ),
        (
            "Agent output validation failed (mode=contract); violations: "
            "output.json: failed to read file: Is a directory",
            ("business", "output_invalid"),
        ),
    ]
    for message, expected in cases:
        assert classify_failure(1, message) == expected, message


def test_agent_output_validation_redaction_failure_remains_unknown():
    assert classify_failure(1, "Agent output validation failed (redaction failed)") == (
        "unknown",
        "unknown",
    )


def test_validator_environment_failure_is_technical_validator_env():
    """The validator itself failing to run (ro skills mount, missing skill)
    is an environment fault, distinct from the output failing the contract."""
    assert classify_failure(
        1,
        "Validator error: [Errno 30] Read-only file system: "
        "'/root/.agents/skills/agent-legion/x/y.lock'",
    ) == ("technical", "validator_env")


def test_invalid_json_output_is_business_output_invalid():
    assert classify_failure(
        1, "invalid json interactions.json: Expecting ',' delimiter: line 15 column 17"
    ) == ("business", "output_invalid")


def test_interaction_contract_violation_is_business_output_invalid():
    assert classify_failure(1, "Interaction 1 is missing 'id'") == (
        "business",
        "output_invalid",
    )
    assert classify_failure(1, "Interaction 1 ('a7b9c3d2') is missing 'instruction'") == (
        "business",
        "output_invalid",
    )
    assert classify_failure(
        1, "Interaction 1 has unknown type ''. Expected one of: example_practice"
    ) == ("business", "output_invalid")


def test_transcription_provider_failure_is_business():
    # Agreed with operators: all transcription failures are source-data problems.
    assert classify_failure(
        1,
        "All transcription providers failed: whisper: subtitle entry too long: 65.8s; "
        "sensevoice: subtitle entry too long: 62.6s",
    ) == ("business", "transcription_input")
    assert classify_failure(
        1,
        "RuntimeError: All transcription providers failed: whisper: whisper error: "
        "whisper binary not found: whisper-cli",
    ) == ("business", "transcription_input")


def test_http_404_is_business_source_missing():
    assert classify_failure(
        1, "HTTPError: 404 Client Error: Not Found for url: https://cdn.example/x.mp4"
    ) == ("business", "source_missing")


def test_unresolvable_intake_inputs_are_business_source_missing():
    assert classify_failure(1, "RuntimeError: knowledge video not found: K404") == (
        "business",
        "source_missing",
    )
    assert classify_failure(1, "RuntimeError: no questions found for knowledge code: K404") == (
        "business",
        "source_missing",
    )


def test_cancelled_execution_is_technical_cancelled():
    assert classify_failure(None, "execution was cancelled") == ("technical", "cancelled")


def test_executor_binding_failures_are_technical():
    assert classify_failure(None, "No Executor binding") == ("technical", "executor_binding")
    assert classify_failure(None, "workspace node is not routed to an Agent") == (
        "technical",
        "executor_binding",
    )


def test_skill_setup_failures_are_technical_skill_config():
    assert classify_failure(
        None,
        "skill 'demo_video_workflow/review_subtitles' config differs from the published skill lock",
    ) == ("technical", "skill_config")
    assert classify_failure(
        None, "skill missing references/output-contract.md: 'demo_video_workflow/review_subtitles'"
    ) == ("technical", "skill_config")
    assert classify_failure(None, "git command failed: git -C /skills/x checkout abc123") == (
        "technical",
        "skill_config",
    )


def test_artifact_transfer_failures_are_technical():
    assert classify_failure(None, "artifact upload failed: HTTP 500: b'Internal Server Error'") == (
        "technical",
        "artifact_transfer",
    )
    assert classify_failure(None, "download failed: /api/agent-executions/e1/bundle: HTTP 500") == (
        "technical",
        "artifact_transfer",
    )


def test_lease_lost_is_technical():
    assert classify_failure(None, "lease was lost during execution") == (
        "technical",
        "lease_lost",
    )


def test_sqlite_legacy_errors_are_technical_database():
    assert classify_failure(None, "database is locked") == ("technical", "database")
    assert classify_failure(None, "cannot rollback - no transaction is active") == (
        "technical",
        "database",
    )
    assert classify_failure(None, "unable to open database file") == ("technical", "database")
    assert classify_failure(None, "database or disk is full") == ("technical", "database")


def test_network_transfer_errors_are_technical_network():
    assert classify_failure(
        None, "('Connection broken: IncompleteRead(11304257 bytes read)', IncompleteRead(...))"
    ) == ("technical", "network")
    assert classify_failure(None, "ChunkedEncodingError: ('Connection broken', ...)") == (
        "technical",
        "network",
    )


def test_legacy_process_failures_are_technical_execution_error():
    assert classify_failure(1, "openclaw command failed") == ("technical", "execution_error")
    assert classify_failure(
        1, "SQLite objects created in a thread can only be used in that same thread"
    ) == ("technical", "execution_error")
    assert classify_failure(1, "isolated handler did not return a result") == (
        "technical",
        "execution_error",
    )
    assert classify_failure(1, "'str' object has no attribute 'get'") == (
        "technical",
        "execution_error",
    )
    assert classify_failure(1, "[Errno 2] No such file or directory: '/data/run/x'") == (
        "technical",
        "execution_error",
    )


def test_pool_timeout_is_transient_technical():
    category, detail = classify_failure(1, "PoolTimeout: couldn't get a connection after 10.00 sec")
    assert category == "technical"
    assert detail == "db_pool_timeout"
    assert is_transient_retryable(detail)


def test_bare_pool_connection_timeout_is_transient_technical():
    category, detail = classify_failure(1, "couldn't get a connection after 10.00 sec")
    assert category == "technical"
    assert detail == "db_pool_timeout"
    assert is_transient_retryable(detail)


def test_velites_transient_http_502_is_provider_request():
    assert classify_failure(0, "provider call failed (transient): HTTP 502: ") == (
        "technical",
        "provider_request",
    )


def test_velites_deterministic_call_failure_is_provider_request():
    assert classify_failure(0, "provider call failed: HTTP 400: invalid request") == (
        "technical",
        "provider_request",
    )


def test_velites_provider_auth_failures_are_technical_not_transient():
    messages = (
        "provider call failed: HTTP 401: Unauthorized",
        "provider call failed: HTTP 200 error body: code=401: Authorization apikey is disabled",
        "provider call failed: HTTP 200 error body: invalid API key",
        "provider call failed: HTTP 200 error body: API key was revoked",
    )
    for message in messages:
        category, detail = classify_failure(1, message)
        assert (category, detail) == ("technical", "provider_request")
        assert not is_transient_retryable(detail)


def test_velites_transport_interruptions_are_provider_stream():
    assert classify_failure(
        0,
        "provider call failed (transient): transport error: error decoding response body "
        "(error reading a body from connection <== unexpected EOF during chunk size line)",
    ) == ("technical", "provider_stream")
    assert classify_failure(0, "provider call failed: stream error: 操作失败") == (
        "technical",
        "provider_stream",
    )


def test_velites_sensitive_finish_reason_is_business():
    # The provider's content filter stopped generation — retrying unchanged
    # infrastructure will not help, so this is business like review_rejected.
    assert classify_failure(0, "provider call failed: unexpected finish_reason `sensitive`") == (
        "business",
        "provider_content_filter",
    )


def test_non_transient_details_are_not_retryable():
    assert not is_transient_retryable("provider_stream")
    assert not is_transient_retryable("database")
    assert not is_transient_retryable("")


# -- #748 review P2：带 stderr 摘要的新 crash 消息形态不击穿分类器 --

# 六组输入矩阵：同一退出码在「裸退出码行」与「码行+摘要」两形态下归因必须
# 一致——摘要（agent stderr 自由文本）完全不参与规则匹配，既不能制造
# 假归因（timed out/terminated/Connection error/connection/CmsClientError
# 子串），也不能把既有码语义（124→timeout）挤掉；非 124 的崩溃码在两形态
# 下都落 unknown/execution_error（真正的崩溃原因在 agent_stderr_tail 里）。
_CRASH_MATRIX = [
    # (exit_code, bare message, summarized message, expected)
    (
        None,
        "Agent process exited 124",
        "Agent process exited 124: still working on it... request timed out mid-stream",
        ("technical", "timeout"),
    ),
    (
        1,
        "Agent process exited 3",
        "Agent process exited 3: ValueError: boom",
        ("unknown", "execution_error"),
    ),
    (
        1,
        "Agent process exited 4",
        "Agent process exited 4: the stream was terminated by peer at flush",
        ("unknown", "execution_error"),
    ),
    (
        1,
        "Agent process exited 6",
        "Agent process exited 6: requests.exceptions.Connection error: read failed",
        ("unknown", "execution_error"),
    ),
    (
        None,
        "Agent process exited 1",
        "Agent process exited 1: connection 'cms-internal' 不存在",
        ("unknown", "execution_error"),
    ),
    (
        1,
        "Agent process exited 5",
        "Agent process exited 5: CmsClientError: CMS request failed: 503 Service Unavailable",
        ("unknown", "execution_error"),
    ),
]


def test_crash_summary_forms_match_bare_forms() -> None:
    """矩阵主体：带摘要的消息与裸退出码行的 (category, detail) 必须一致。"""
    for exit_code, bare, summarized, expected in _CRASH_MATRIX:
        assert classify_failure(exit_code, bare) == expected, bare
        assert classify_failure(exit_code, summarized) == expected, summarized


def test_crash_summary_substrings_cannot_fake_attribution() -> None:
    """假归因专项：摘要子串（timed out / terminated / Connection error）在
    退出码本身无对应语义时，不得触发对应规则——必须落到矩阵同款的
    unknown/execution_error，而不是 timeout/provider_stream。"""
    # 裸形态已是 unknown：exit 7 没有任何既有语义。
    assert classify_failure(None, "Agent process exited 7") == ("unknown", "execution_error")
    # 摘要里塞满会误触发的子串，归因纹丝不动。
    assert classify_failure(None, "Agent process exited 7: retrying after request timed out") == (
        "unknown",
        "execution_error",
    )
    assert classify_failure(None, "Agent process exited 7: worker was terminated unexpectedly") == (
        "unknown",
        "execution_error",
    )
    assert classify_failure(None, "Agent process exited 7: Connection error during shutdown") == (
        "unknown",
        "execution_error",
    )


def test_crash_summary_preserves_exit_code_124_timeout_semantics() -> None:
    """摘要形态下 exit 124 的超时语义来自退出码组本身，且摘要子串不能把
    非 124 退出码伪装成超时；124+不含子串的摘要仍是 timeout。"""
    # 124 归因在两形态下都成立（退出码组 / exit_code 参数）。
    assert classify_failure(1, "Agent process exited 124: whatever the tail said") == (
        "technical",
        "timeout",
    )
    assert classify_failure(124, "Agent process exited 124: whatever the tail said") == (
        "technical",
        "timeout",
    )
    # 非 124 + 摘要无 timeout 证据 → unknown/execution_error（矩阵第 2 组再现）。
    assert classify_failure(None, "Agent process exited 3: ValueError: boom") == (
        "unknown",
        "execution_error",
    )


def test_failure_default_replaces_only_unknown_category_and_preserves_detail():
    assert resolve_failure_fields(
        "failed", 1, "unrecognized content", failure_default="business"
    ) == ("business", "unknown")
    assert resolve_failure_fields(
        "failed", 1, "Agent process exited 3", failure_default="business"
    ) == ("business", "execution_error")
    assert resolve_failure_fields(
        "failed", 1, "unrecognized content", failure_default="unknown"
    ) == ("unknown", "unknown")
    assert resolve_failure_fields(
        "failed", 1, "unrecognized content", failure_default="invalid"
    ) == ("unknown", "unknown")


def test_failure_default_never_overrides_known_rules_or_their_details():
    cases = [
        ("review_rejected: wrong answer", ("business", "review_rejected")),
        ("Output validation failed: bad schema", ("business", "output_invalid")),
        ("HTTPError: 404 Client Error", ("business", "source_missing")),
        ("terminated", ("technical", "provider_stream")),
        ("Missing outputs: report.json", ("technical", "output_missing")),
    ]
    for message, expected in cases:
        assert resolve_failure_fields("failed", 1, message, failure_default="unknown") == expected
        assert resolve_failure_fields("failed", 1, message, failure_default="business") == expected


def test_system_declared_fact_beats_rules_and_failure_default():
    assert resolve_failure_fields(
        "failed",
        1,
        "terminated",
        "business",
        "review_rejected",
        "technical",
    ) == ("business", "review_rejected")
    assert resolve_failure_fields(
        "failed",
        1,
        "unrecognized content",
        "unknown",
        "system_observed_unknown",
        "business",
    ) == ("unknown", "system_observed_unknown")
