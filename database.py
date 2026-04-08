"""
Database Module for IT Support Chatbot
Handles SQLite operations for support tickets and chat history.
"""

import sqlite3
import os
from datetime import datetime
from typing import List, Dict, Optional


class DatabaseManager:
    def __init__(self, db_path: str = None):
        """
        Resolve DB path in this order:
          1. Explicit argument passed in code
          2. DATABASE_PATH environment variable
          3. /tmp/tickets.db  (safe writable location on Render & most PaaS)
        """
        if db_path:
            resolved = db_path
        else:
            env_path = os.environ.get('DATABASE_PATH', '').strip()
            resolved = env_path if env_path else '/tmp/tickets.db'

        # Make relative paths absolute, anchored to this file's directory
        if not os.path.isabs(resolved):
            script_dir = os.path.dirname(os.path.abspath(__file__))
            resolved = os.path.join(script_dir, resolved)

        self.db_path = resolved

        # Ensure parent directory exists
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)

        self._init_database()

    # ── Internal ──────────────────────────────────────────────────────────────

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")   # safer for concurrent access
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_database(self) -> None:
        conn = self._get_conn()
        c = conn.cursor()

        c.executescript('''
            CREATE TABLE IF NOT EXISTS support_tickets (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_number    TEXT    UNIQUE NOT NULL,
                name             TEXT    NOT NULL,
                email            TEXT    NOT NULL,
                issue_description TEXT   NOT NULL,
                category         TEXT    DEFAULT "General",
                priority         TEXT    DEFAULT "Medium",
                status           TEXT    DEFAULT "Open",
                created_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                resolved_at      TIMESTAMP,
                assigned_to      TEXT,
                resolution_notes TEXT,
                chat_session_id  TEXT
            );

            CREATE TABLE IF NOT EXISTS chat_sessions (
                session_id   TEXT PRIMARY KEY,
                user_name    TEXT,
                user_email   TEXT,
                started_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                ended_at     TIMESTAMP,
                issue_resolved  BOOLEAN DEFAULT 0,
                ticket_created  BOOLEAN DEFAULT 0,
                ticket_id    INTEGER
            );

            CREATE TABLE IF NOT EXISTS chat_history (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id   TEXT    NOT NULL,
                timestamp    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                user_message TEXT    NOT NULL,
                bot_response TEXT    NOT NULL,
                confidence   REAL,
                category     TEXT,
                escalation_triggered BOOLEAN DEFAULT 0
            );

            CREATE INDEX IF NOT EXISTS idx_tickets_status  ON support_tickets(status);
            CREATE INDEX IF NOT EXISTS idx_tickets_email   ON support_tickets(email);
            CREATE INDEX IF NOT EXISTS idx_chat_session    ON chat_history(session_id);
            CREATE INDEX IF NOT EXISTS idx_chat_timestamp  ON chat_history(timestamp);
        ''')

        conn.commit()
        conn.close()
        print(f"✓ Database ready: {self.db_path}")

    # ── Tickets ───────────────────────────────────────────────────────────────

    def create_ticket(self, name, email, issue_description,
                      category="General", priority="Medium",
                      chat_session_id=None) -> Dict:
        conn = self._get_conn()
        c = conn.cursor()
        ticket_number = self._generate_ticket_number(c)
        try:
            c.execute('''
                INSERT INTO support_tickets
                    (ticket_number, name, email, issue_description,
                     category, priority, chat_session_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            ''', (ticket_number, name, email, issue_description,
                  category, priority, chat_session_id))

            ticket_id = c.lastrowid

            if chat_session_id:
                c.execute('''
                    UPDATE chat_sessions
                    SET ticket_created=1, ticket_id=?
                    WHERE session_id=?
                ''', (ticket_id, chat_session_id))

            conn.commit()
            return {
                'success': True,
                'ticket_id': ticket_id,
                'ticket_number': ticket_number,
                'message': f'Ticket {ticket_number} created successfully!'
            }
        except sqlite3.IntegrityError as e:
            return {'success': False, 'error': f'Database error: {e}'}
        finally:
            conn.close()

    def get_ticket(self, ticket_number: str) -> Optional[Dict]:
        conn = self._get_conn()
        c = conn.cursor()
        c.execute('SELECT * FROM support_tickets WHERE ticket_number=?', (ticket_number,))
        row = c.fetchone()
        conn.close()
        return dict(row) if row else None

    def get_tickets_by_email(self, email: str, limit: int = 10) -> List[Dict]:
        conn = self._get_conn()
        c = conn.cursor()
        c.execute('''SELECT * FROM support_tickets
                     WHERE email=? ORDER BY created_at DESC LIMIT ?''', (email, limit))
        rows = c.fetchall()
        conn.close()
        return [dict(r) for r in rows]

    def update_ticket_status(self, ticket_number, status,
                              resolution_notes=None) -> Dict:
        conn = self._get_conn()
        c = conn.cursor()
        fields = ['status=?', 'updated_at=CURRENT_TIMESTAMP']
        params = [status]

        if status.lower() in ('resolved', 'closed'):
            fields.append('resolved_at=CURRENT_TIMESTAMP')
        if resolution_notes:
            fields.append('resolution_notes=?')
            params.append(resolution_notes)

        params.append(ticket_number)
        c.execute(f'UPDATE support_tickets SET {", ".join(fields)} WHERE ticket_number=?',
                  params)
        ok = c.rowcount > 0
        conn.commit()
        conn.close()
        if ok:
            return {'success': True, 'message': f'Ticket {ticket_number} → {status}'}
        return {'success': False, 'error': f'Ticket {ticket_number} not found'}

    def get_all_tickets(self, status=None, limit=50, offset=0) -> List[Dict]:
        conn = self._get_conn()
        c = conn.cursor()
        if status:
            c.execute('''SELECT * FROM support_tickets WHERE status=?
                         ORDER BY created_at DESC LIMIT ? OFFSET ?''',
                      (status, limit, offset))
        else:
            c.execute('''SELECT * FROM support_tickets
                         ORDER BY created_at DESC LIMIT ? OFFSET ?''',
                      (limit, offset))
        rows = c.fetchall()
        conn.close()
        return [dict(r) for r in rows]

    def get_ticket_statistics(self) -> Dict:
        conn = self._get_conn()
        c = conn.cursor()

        c.execute('SELECT COUNT(*) as n FROM support_tickets')
        total = c.fetchone()['n']

        c.execute('SELECT status, COUNT(*) n FROM support_tickets GROUP BY status')
        by_status = {r['status']: r['n'] for r in c.fetchall()}

        c.execute('SELECT priority, COUNT(*) n FROM support_tickets GROUP BY priority')
        by_priority = {r['priority']: r['n'] for r in c.fetchall()}

        c.execute('''SELECT COUNT(*) n FROM support_tickets
                     WHERE DATE(created_at)=DATE("now")''')
        today = c.fetchone()['n']

        c.execute('''SELECT AVG((julianday(resolved_at)-julianday(created_at))*24) h
                     FROM support_tickets WHERE resolved_at IS NOT NULL''')
        avg_h = c.fetchone()['h'] or 0

        conn.close()
        return {
            'total_tickets': total,
            'by_status': by_status,
            'by_priority': by_priority,
            'today_tickets': today,
            'avg_resolution_hours': round(avg_h, 2)
        }

    def search_tickets(self, query: str, limit: int = 20) -> List[Dict]:
        conn = self._get_conn()
        c = conn.cursor()
        p = f'%{query}%'
        c.execute('''SELECT * FROM support_tickets
                     WHERE ticket_number LIKE ? OR name LIKE ? OR email LIKE ?
                        OR issue_description LIKE ? OR category LIKE ?
                     ORDER BY created_at DESC LIMIT ?''',
                  (p, p, p, p, p, limit))
        rows = c.fetchall()
        conn.close()
        return [dict(r) for r in rows]

    # ── Sessions ──────────────────────────────────────────────────────────────

    def start_chat_session(self, session_id, user_name=None,
                            user_email=None) -> bool:
        conn = self._get_conn()
        c = conn.cursor()
        c.execute('''INSERT OR IGNORE INTO chat_sessions
                         (session_id, user_name, user_email)
                     VALUES (?, ?, ?)''',
                  (session_id, user_name, user_email))
        conn.commit()
        conn.close()
        return True

    def end_chat_session(self, session_id, issue_resolved=False) -> bool:
        conn = self._get_conn()
        c = conn.cursor()
        c.execute('''UPDATE chat_sessions
                     SET ended_at=CURRENT_TIMESTAMP, issue_resolved=?
                     WHERE session_id=?''',
                  (int(issue_resolved), session_id))
        ok = c.rowcount > 0
        conn.commit()
        conn.close()
        return ok

    def log_chat_message(self, session_id, user_message, bot_response,
                          confidence=None, category=None,
                          escalation_triggered=False) -> bool:
        conn = self._get_conn()
        c = conn.cursor()
        # Guarantee session row exists
        c.execute('INSERT OR IGNORE INTO chat_sessions (session_id) VALUES (?)',
                  (session_id,))
        c.execute('''INSERT INTO chat_history
                         (session_id, user_message, bot_response,
                          confidence, category, escalation_triggered)
                     VALUES (?, ?, ?, ?, ?, ?)''',
                  (session_id, user_message, bot_response,
                   confidence, category, int(bool(escalation_triggered))))
        conn.commit()
        conn.close()
        return True

    def get_chat_history(self, session_id) -> List[Dict]:
        conn = self._get_conn()
        c = conn.cursor()
        c.execute('''SELECT * FROM chat_history WHERE session_id=?
                     ORDER BY timestamp ASC''', (session_id,))
        rows = c.fetchall()
        conn.close()
        return [dict(r) for r in rows]

    # ── Utility ───────────────────────────────────────────────────────────────

    def _generate_ticket_number(self, cursor) -> str:
        date_str = datetime.now().strftime('%Y%m%d')
        cursor.execute('''SELECT COUNT(*) n FROM support_tickets
                          WHERE DATE(created_at)=DATE("now")''')
        n = cursor.fetchone()['n'] + 1
        return f'IT-{date_str}-{n:04d}'

    def close(self):
        pass  # connections are per-method
