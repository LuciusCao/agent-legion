"""Capacity-checked resume statements, kept separate for file-budget isolation."""

_CLAIM_SQL = (
    "update studio_chat_sessions set status='starting', error_detail='',"
    " startup_attempt_id=%s, closed_at=null, updated_at=current_timestamp"
    " where id=%s and status in ({statuses})"
    " and deleted_at is null and archived_at is null"
    " and (select count(*) from studio_chat_sessions"
    " where status in ('starting', 'idle', 'running', 'awaiting_permission'))"
    " < %s returning id"
)
_CLAIM_FROM_CLOSED_ERROR = _CLAIM_SQL.format(statuses="'closed', 'error'")
# #1238: idle→starting is capacity net-zero and excludes the claimed row;
# error rows were already uncounted. Closed/error manual resume retains the
# original count. Both variants keep status, visibility and attempt in one CAS.
_CLAIM_FROM_IDLE_ERROR = (
    "update studio_chat_sessions set status='starting', error_detail='',"
    " startup_attempt_id=%s, closed_at=null, updated_at=current_timestamp"
    " where id=%s and status in ('idle', 'error')"
    " and deleted_at is null and archived_at is null"
    " and (select count(*) from studio_chat_sessions"
    " where status in ('starting', 'idle', 'running', 'awaiting_permission')"
    " and id <> %s)"
    " < %s returning id"
)
