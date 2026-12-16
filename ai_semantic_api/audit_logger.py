import json
import logging
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

import pymysql

logger = logging.getLogger(__name__)

# Patterns scrubbed from denial/error strings so secrets never enter audit logs
_SECRET_PATTERNS = [
    re.compile(r"Bearer\s+[A-Za-z0-9\-_\.=]+", re.IGNORECASE),
    re.compile(r"eyJ[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]*"),
    re.compile(r"AIza[0-9A-Za-z\-_]{20,}"),
    re.compile(r"AQ\.[A-Za-z0-9\-_]{20,}"),
    re.compile(r"sk-[A-Za-z0-9\-_]{16,}"),
    re.compile(r"(?i)(password|passwd|pwd|secret|api_key|token)\s*[:=]\s*[^\s,;\"']+"),
]

ALLOWED_ROLES = {"admin", "analyst", "viewer", "manager", "none"}
ALLOWED_DEPARTMENTS = {"Sales", "HR", "Finance"}


def sanitize_audit_text(text: str | None, max_length: int = 500) -> str | None:
    """Scrub tokens, API keys, passwords, and excessively long details from audit fields."""
    if text is None:
        return None
    cleaned = str(text)
    for pattern in _SECRET_PATTERNS:
        if pattern.pattern.startswith("(?i)"):
            cleaned = pattern.sub(r"\1=[REDACTED]", cleaned)
        else:
            cleaned = pattern.sub("[REDACTED]", cleaned)
    cleaned = cleaned.strip()
    if len(cleaned) > max_length:
        cleaned = cleaned[: max_length - 3] + "..."
    return cleaned


@dataclass
class AuditEvent:
    """Structured security and query audit event."""

    role: str
    event_type: str
    authorization_status: str
    execution_status: str
    endpoint: str
    execution_duration: float = 0.0
    user_id: str | None = None
    department: str | None = None
    requested_metrics: list[str] = field(default_factory=list)
    requested_dimensions: list[str] = field(default_factory=list)
    denial_reason: str | None = None
    masking_applied: str | None = None
    response_masking_status: str = "unmasked"
    denied_columns: list[str] = field(default_factory=list)
    event_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
    )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class AuditLogger:
    """Append-only MySQL-backed audit logger for the AI Semantic Layer.

    Intentionally provides only INSERT and SELECT operations so audit records
    cannot be modified or deleted through application code.
    """

    CREATE_TABLE_SQL = """
    CREATE TABLE IF NOT EXISTS audit_logs (
        event_id CHAR(36) PRIMARY KEY,
        timestamp DATETIME(6) NOT NULL,
        user_id VARCHAR(128) NULL,
        role VARCHAR(64) NOT NULL,
        department VARCHAR(64) NULL,
        event_type VARCHAR(64) NOT NULL,
        requested_metrics JSON NULL,
        requested_dimensions JSON NULL,
        authorization_status VARCHAR(32) NOT NULL,
        execution_status VARCHAR(32) NOT NULL,
        denial_reason VARCHAR(512) NULL,
        masking_applied VARCHAR(256) NULL,
        response_masking_status VARCHAR(32) NOT NULL DEFAULT 'unmasked',
        denied_columns JSON NULL,
        execution_duration DOUBLE NOT NULL,
        endpoint VARCHAR(128) NOT NULL,
        INDEX idx_audit_timestamp (timestamp),
        INDEX idx_audit_role (role),
        INDEX idx_audit_event_type (event_type),
        INDEX idx_audit_auth_status (authorization_status)
    );
    """

    INSERT_SQL = """
    INSERT INTO audit_logs (
        event_id,
        timestamp,
        user_id,
        role,
        department,
        event_type,
        requested_metrics,
        requested_dimensions,
        authorization_status,
        execution_status,
        denial_reason,
        masking_applied,
        response_masking_status,
        denied_columns,
        execution_duration,
        endpoint
    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 3306,
        dbname: str = "Mall_Database",
        user: str = "root",
        password: str = "",
        connect_timeout: int = 5,
    ):
        self.host = host
        self.port = port
        self.dbname = dbname
        self.user = user
        self.password = password
        self.connect_timeout = connect_timeout
        self._schema_initialized = False

    def _connect(self):
        return pymysql.connect(
            host=self.host,
            port=self.port,
            user=self.user,
            password=self.password,
            database=self.dbname,
            connect_timeout=self.connect_timeout,
            autocommit=True,
            cursorclass=pymysql.cursors.DictCursor,
        )

    def ensure_schema(self) -> None:
        """Create or safely migrate the dedicated audit_logs table."""
        if self._schema_initialized:
            return
        conn = self._connect()
        try:
            with conn.cursor() as cursor:
                cursor.execute(self.CREATE_TABLE_SQL)
                cursor.execute("SHOW COLUMNS FROM audit_logs;")
                existing_cols = {row["Field"] for row in cursor.fetchall()}
                if "masking_applied" not in existing_cols:
                    cursor.execute("ALTER TABLE audit_logs ADD COLUMN masking_applied VARCHAR(256) NULL AFTER denial_reason;")
                if "response_masking_status" not in existing_cols:
                    cursor.execute("ALTER TABLE audit_logs ADD COLUMN response_masking_status VARCHAR(32) NOT NULL DEFAULT 'unmasked' AFTER masking_applied;")
                if "denied_columns" not in existing_cols:
                    cursor.execute("ALTER TABLE audit_logs ADD COLUMN denied_columns JSON NULL AFTER response_masking_status;")
            self._schema_initialized = True
        finally:
            conn.close()

    def log_event(self, event: AuditEvent) -> bool:
        """Persist an audit event safely without disrupting normal query execution."""
        try:
            self.ensure_schema()
            sanitized_reason = sanitize_audit_text(event.denial_reason)
            metrics_json = json.dumps([str(m) for m in (event.requested_metrics or [])])
            dims_json = json.dumps([str(d) for d in (event.requested_dimensions or [])])
            denied_json = json.dumps([str(c) for c in (event.denied_columns or [])])
            safe_user_id = sanitize_audit_text(event.user_id, max_length=128) if event.user_id else None
            safe_role = (event.role or "none")[:64]
            safe_dept = event.department[:64] if event.department else None
            safe_masking = sanitize_audit_text(event.masking_applied, max_length=256) if event.masking_applied else None
            safe_mask_status = (event.response_masking_status or "unmasked")[:32]

            conn = self._connect()
            try:
                with conn.cursor() as cursor:
                    cursor.execute(
                        self.INSERT_SQL,
                        (
                            event.event_id,
                            event.timestamp,
                            safe_user_id,
                            safe_role,
                            safe_dept,
                            event.event_type[:64],
                            metrics_json,
                            dims_json,
                            event.authorization_status[:32],
                            event.execution_status[:32],
                            sanitized_reason,
                            safe_masking,
                            safe_mask_status,
                            denied_json,
                            round(float(event.execution_duration), 6),
                            event.endpoint[:128],
                        ),
                    )
            finally:
                conn.close()
            return True
        except Exception as exc:
            # Never expose DB credentials or disrupt user queries if audit storage is unavailable
            logger.warning("Audit log persistence skipped (%s).", type(exc).__name__)
            return False

    def query_logs(
        self,
        filter_role: str | None = None,
        filter_department: str | None = None,
        event_type: str | None = None,
        authorization_status: str | None = None,
        execution_status: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        only_denied_or_failed: bool = False,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Read audit events using parameterized filters (admin-verified upstream)."""
        self.ensure_schema()
        clauses: list[str] = []
        params: list[Any] = []

        if filter_role:
            clauses.append("role = %s")
            params.append(filter_role.strip())
        if filter_department:
            clauses.append("department = %s")
            params.append(filter_department.strip())
        if event_type:
            clauses.append("event_type = %s")
            params.append(event_type.strip())
        if authorization_status:
            clauses.append("authorization_status = %s")
            params.append(authorization_status.strip())
        if execution_status:
            clauses.append("execution_status = %s")
            params.append(execution_status.strip())
        if start_date:
            clauses.append("timestamp >= %s")
            params.append(f"{start_date.strip()} 00:00:00" if len(start_date.strip()) == 10 else start_date.strip())
        if end_date:
            clauses.append("timestamp <= %s")
            params.append(f"{end_date.strip()} 23:59:59.999999" if len(end_date.strip()) == 10 else end_date.strip())
        if only_denied_or_failed:
            clauses.append("(authorization_status = %s OR execution_status = %s)")
            params.extend(["denied", "failure"])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        safe_limit = max(1, min(int(limit), 500))
        sql = f"""
            SELECT
                event_id,
                timestamp,
                user_id,
                role,
                department,
                event_type,
                requested_metrics,
                requested_dimensions,
                authorization_status,
                execution_status,
                denial_reason,
                masking_applied,
                response_masking_status,
                denied_columns,
                execution_duration,
                endpoint
            FROM audit_logs
            {where_sql}
            ORDER BY timestamp DESC
            LIMIT %s;
        """
        params.append(safe_limit)

        conn = self._connect()
        try:
            with conn.cursor() as cursor:
                cursor.execute(sql, tuple(params))
                rows = cursor.fetchall()
        finally:
            conn.close()

        formatted: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            ts = item.get("timestamp")
            if isinstance(ts, datetime):
                item["timestamp"] = ts.isoformat()
            for json_col in ("requested_metrics", "requested_dimensions", "denied_columns"):
                val = item.get(json_col)
                if isinstance(val, str):
                    try:
                        item[json_col] = json.loads(val)
                    except Exception:
                        item[json_col] = []
                elif val is None:
                    item[json_col] = []
            formatted.append(item)
        return formatted
