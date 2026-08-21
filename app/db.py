import sqlite3
from pathlib import Path
from typing import Any
from uuid import uuid4


class Database:
    def __init__(self, path: str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=10000")
        return connection

    def initialize(self) -> None:
        with self.connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, workspace_path TEXT NOT NULL,
                    model TEXT NOT NULL, reasoning_effort TEXT NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, role TEXT NOT NULL,
                    content TEXT NOT NULL, created_at TEXT NOT NULL,
                    FOREIGN KEY(conversation_id) REFERENCES conversations(id)
                );
                CREATE INDEX IF NOT EXISTS idx_messages_conversation
                ON messages(conversation_id, created_at);
                CREATE TABLE IF NOT EXISTS workflow_runs (
                    id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL,
                    workflow_id TEXT NOT NULL, workflow_version INTEGER NOT NULL,
                    current_step TEXT NOT NULL, status TEXT NOT NULL,
                    input_json TEXT NOT NULL, state_json TEXT NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    FOREIGN KEY(conversation_id) REFERENCES conversations(id)
                );
                CREATE TABLE IF NOT EXISTS workflow_events (
                    id TEXT PRIMARY KEY, run_id TEXT NOT NULL, step_id TEXT NOT NULL,
                    event_type TEXT NOT NULL, input_json TEXT NOT NULL,
                    output_json TEXT NOT NULL, created_at TEXT NOT NULL,
                    FOREIGN KEY(run_id) REFERENCES workflow_runs(id)
                );
                CREATE TABLE IF NOT EXISTS change_proposals (
                    id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL,
                    workflow_run_id TEXT NOT NULL, path TEXT NOT NULL,
                    reason TEXT NOT NULL, content TEXT NOT NULL, diff TEXT NOT NULL,
                    base_hash TEXT, status TEXT NOT NULL,
                    created_at TEXT NOT NULL, decided_at TEXT,
                    FOREIGN KEY(conversation_id) REFERENCES conversations(id),
                    FOREIGN KEY(workflow_run_id) REFERENCES workflow_runs(id)
                );
                CREATE INDEX IF NOT EXISTS idx_proposals_conversation
                ON change_proposals(conversation_id, created_at);
            """)

    def create_conversation(self, record: dict[str, Any]) -> None:
        with self.connect() as connection:
            connection.execute("""INSERT INTO conversations
                (id,title,workspace_path,model,reasoning_effort,created_at,updated_at)
                VALUES (:id,:title,:workspace_path,:model,:reasoning_effort,:created_at,:updated_at)""", record)

    def list_conversations(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute("SELECT * FROM conversations ORDER BY updated_at DESC").fetchall()
        return [dict(row) for row in rows]

    def get_conversation(self, conversation_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute("SELECT * FROM conversations WHERE id=?", (conversation_id,)).fetchone()
        return dict(row) if row else None

    def update_conversation(self, conversation_id: str, changes: dict[str, Any]) -> bool:
        allowed = {k: v for k, v in changes.items() if k in {"title", "model", "reasoning_effort", "updated_at"} and v is not None}
        if not allowed:
            return True
        sql = ", ".join(f"{key} = ?" for key in allowed)
        with self.connect() as connection:
            cursor = connection.execute(f"UPDATE conversations SET {sql} WHERE id = ?", (*allowed.values(), conversation_id))
        return cursor.rowcount > 0

    def add_message(self, record: dict[str, Any]) -> None:
        with self.connect() as connection:
            connection.execute("INSERT INTO messages VALUES (:id,:conversation_id,:role,:content,:created_at)", record)
            connection.execute("UPDATE conversations SET updated_at=? WHERE id=?", (record["created_at"], record["conversation_id"]))

    def get_messages(self, conversation_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute("SELECT * FROM messages WHERE conversation_id=? ORDER BY created_at", (conversation_id,)).fetchall()
        return [dict(row) for row in rows]

    def get_message(self, message_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()
        return dict(row) if row else None

    def delete_conversation(self, conversation_id: str) -> bool:
        with self.connect() as connection:
            run_ids = [row[0] for row in connection.execute("SELECT id FROM workflow_runs WHERE conversation_id=?", (conversation_id,)).fetchall()]
            for run_id in run_ids:
                connection.execute("DELETE FROM workflow_events WHERE run_id=?", (run_id,))
            connection.execute("DELETE FROM change_proposals WHERE conversation_id=?", (conversation_id,))
            connection.execute("DELETE FROM workflow_runs WHERE conversation_id=?", (conversation_id,))
            connection.execute("DELETE FROM messages WHERE conversation_id=?", (conversation_id,))
            cursor = connection.execute("DELETE FROM conversations WHERE id=?", (conversation_id,))
        return cursor.rowcount > 0

    def has_active_workflow(self, conversation_id: str) -> bool:
        with self.connect() as connection:
            row = connection.execute("SELECT status FROM workflow_runs WHERE conversation_id=? ORDER BY created_at DESC LIMIT 1", (conversation_id,)).fetchone()
        return bool(row and row["status"] in {"running", "waiting_for_approval"})

    def recover_interrupted_workflows(self, recovered_at: str) -> int:
        with self.connect() as connection:
            rows = connection.execute("SELECT id,current_step FROM workflow_runs WHERE status='running'").fetchall()
            for row in rows:
                connection.execute("UPDATE workflow_runs SET current_step='interrupted',status='failed',updated_at=? WHERE id=?", (recovered_at, row["id"]))
                connection.execute("""INSERT INTO workflow_events
                    (id,run_id,step_id,event_type,input_json,output_json,created_at)
                    VALUES (?,?,?,?,?,?,?)""", (str(uuid4()),row["id"],row["current_step"],"interrupted","{}",'{"reason":"server_restarted"}',recovered_at))
        return len(rows)

    def dashboard_stats(self) -> dict[str, Any]:
        with self.connect() as connection:
            conversations = connection.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
            messages = connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            pending = connection.execute("SELECT COUNT(*) FROM change_proposals WHERE status='pending'").fetchone()[0]
            active = connection.execute("SELECT COUNT(*) FROM workflow_runs WHERE status IN ('running','waiting_for_approval')").fetchone()[0]
            rows = connection.execute("""SELECT w.id,w.conversation_id,w.workflow_id,w.workflow_version,w.current_step,w.status,w.created_at,w.updated_at,c.title
                FROM workflow_runs w JOIN conversations c ON c.id=w.conversation_id ORDER BY w.updated_at DESC LIMIT 50""").fetchall()
        return {"conversations":conversations,"messages":messages,"pending_proposals":pending,"active_workflows":active,"recent_workflows":[dict(row) for row in rows]}

    def create_workflow_run(self, record: dict[str, Any]) -> None:
        with self.connect() as connection:
            connection.execute("""INSERT INTO workflow_runs
                (id,conversation_id,workflow_id,workflow_version,current_step,status,input_json,state_json,created_at,updated_at)
                VALUES (:id,:conversation_id,:workflow_id,:workflow_version,:current_step,:status,:input_json,:state_json,:created_at,:updated_at)""", record)

    def update_workflow_run(self, run_id: str, current_step: str, status: str, updated_at: str) -> None:
        with self.connect() as connection:
            connection.execute("UPDATE workflow_runs SET current_step=?,status=?,updated_at=? WHERE id=?", (current_step, status, updated_at, run_id))

    def list_workflow_runs(self, conversation_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute("""SELECT id,conversation_id,workflow_id,workflow_version,current_step,status,created_at,updated_at
                FROM workflow_runs WHERE conversation_id=? ORDER BY created_at DESC""", (conversation_id,)).fetchall()
        return [dict(row) for row in rows]

    def get_workflow_run(self, run_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute("SELECT * FROM workflow_runs WHERE id=?", (run_id,)).fetchone()
        return dict(row) if row else None

    def add_workflow_event(self, record: dict[str, Any]) -> None:
        with self.connect() as connection:
            connection.execute("""INSERT INTO workflow_events
                (id,run_id,step_id,event_type,input_json,output_json,created_at)
                VALUES (:id,:run_id,:step_id,:event_type,:input_json,:output_json,:created_at)""", record)

    def list_workflow_events(self, run_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute("SELECT * FROM workflow_events WHERE run_id=? ORDER BY created_at", (run_id,)).fetchall()
        return [dict(row) for row in rows]

    def create_proposal(self, record: dict[str, Any]) -> None:
        with self.connect() as connection:
            connection.execute("""INSERT INTO change_proposals
                (id,conversation_id,workflow_run_id,path,reason,content,diff,base_hash,status,created_at,decided_at)
                VALUES (:id,:conversation_id,:workflow_run_id,:path,:reason,:content,:diff,:base_hash,:status,:created_at,:decided_at)""", record)

    def get_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute("SELECT * FROM change_proposals WHERE id=?", (proposal_id,)).fetchone()
        return dict(row) if row else None

    def list_proposals(self, conversation_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute("""SELECT id,conversation_id,workflow_run_id,path,reason,diff,status,created_at,decided_at
                FROM change_proposals WHERE conversation_id=? ORDER BY created_at""", (conversation_id,)).fetchall()
        return [dict(row) for row in rows]

    def decide_proposal(self, proposal_id: str, status: str, decided_at: str) -> bool:
        with self.connect() as connection:
            cursor = connection.execute("""UPDATE change_proposals SET status=?,decided_at=?
                WHERE id=? AND status='pending'""", (status, decided_at, proposal_id))
        return cursor.rowcount > 0
