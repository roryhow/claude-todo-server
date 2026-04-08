"""Personal TODO MCP Server - task management for Claude Code."""

import sqlite3
import re
from datetime import datetime, date, timedelta
from enum import Enum
from pathlib import Path

from mcp.server.fastmcp import FastMCP

# ── Setup ────────────────────────────────────────────────────────────────────

mcp = FastMCP("todo-server")

DB_PATH = Path.home() / ".claude-todos" / "tasks.db"


# ── Enums ────────────────────────────────────────────────────────────────────

class TaskStatus(str, Enum):
    TODO = "TODO"
    IN_PROGRESS = "IN_PROGRESS"
    BLOCKED = "BLOCKED"
    WAITING = "WAITING"
    IN_REVIEW = "IN_REVIEW"
    DONE = "DONE"


class TaskPriority(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    URGENT = "URGENT"


PRIORITY_ORDER = {
    TaskPriority.URGENT: 0,
    TaskPriority.HIGH: 1,
    TaskPriority.MEDIUM: 2,
    TaskPriority.LOW: 3,
}


class ProjectStatus(str, Enum):
    ACTIVE = "ACTIVE"
    ARCHIVED = "ARCHIVED"


class LinkType(str, Enum):
    GITHUB_PR = "github_pr"
    LINEAR_TICKET = "linear_ticket"
    GOOGLE_DOC = "google_doc"
    OTHER = "other"


# ── Database ─────────────────────────────────────────────────────────────────

def get_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")

    conn.executescript("""
        CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            description TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'ACTIVE',
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'TODO',
            priority TEXT NOT NULL DEFAULT 'MEDIUM',
            project_id INTEGER NOT NULL REFERENCES projects(id) DEFAULT 1,
            due_date TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS task_links (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            url TEXT NOT NULL,
            link_type TEXT NOT NULL DEFAULT 'other',
            title TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS task_dependencies (
            task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            depends_on_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            PRIMARY KEY (task_id, depends_on_id)
        );

        CREATE TABLE IF NOT EXISTS task_tags (
            task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            tag TEXT NOT NULL,
            PRIMARY KEY (task_id, tag)
        );

        CREATE TABLE IF NOT EXISTS task_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
    """)

    # FTS5 for full-text search (with fallback if unavailable)
    try:
        conn.executescript("""
            CREATE VIRTUAL TABLE IF NOT EXISTS tasks_fts USING fts5(
                title, description, content=tasks, content_rowid=id
            );

            CREATE TRIGGER IF NOT EXISTS tasks_ai AFTER INSERT ON tasks BEGIN
                INSERT INTO tasks_fts(rowid, title, description) VALUES (new.id, new.title, new.description);
            END;

            CREATE TRIGGER IF NOT EXISTS tasks_ad AFTER DELETE ON tasks BEGIN
                INSERT INTO tasks_fts(tasks_fts, rowid, title, description) VALUES ('delete', old.id, old.title, old.description);
            END;

            CREATE TRIGGER IF NOT EXISTS tasks_au AFTER UPDATE ON tasks BEGIN
                INSERT INTO tasks_fts(tasks_fts, rowid, title, description) VALUES ('delete', old.id, old.title, old.description);
                INSERT INTO tasks_fts(rowid, title, description) VALUES (new.id, new.title, new.description);
            END;
        """)
    except sqlite3.OperationalError:
        pass  # FTS5 not available; search_tasks will fall back to LIKE

    # Auto-create Inbox project (id=1)
    conn.execute(
        "INSERT OR IGNORE INTO projects (id, name, description) VALUES (1, 'Inbox', 'Default project for quick captures')"
    )
    conn.commit()
    return conn


# ── Helpers ──────────────────────────────────────────────────────────────────

def _enrich_task(conn: sqlite3.Connection, task: dict) -> dict:
    """Add tags, links, dependencies, and recent notes to a task dict."""
    tid = task["id"]

    task["tags"] = [r["tag"] for r in conn.execute(
        "SELECT tag FROM task_tags WHERE task_id = ?", (tid,)
    )]

    task["links"] = [dict(r) for r in conn.execute(
        "SELECT id, url, link_type, title FROM task_links WHERE task_id = ?", (tid,)
    )]

    task["dependencies"] = [dict(r) for r in conn.execute(
        "SELECT d.depends_on_id as id, t.title FROM task_dependencies d JOIN tasks t ON t.id = d.depends_on_id WHERE d.task_id = ?",
        (tid,),
    )]

    task["notes"] = [dict(r) for r in conn.execute(
        "SELECT id, content, created_at FROM task_notes WHERE task_id = ? ORDER BY created_at DESC LIMIT 5",
        (tid,),
    )]

    # Project name
    row = conn.execute("SELECT name FROM projects WHERE id = ?", (task["project_id"],)).fetchone()
    task["project_name"] = row["name"] if row else "Unknown"

    return task


def _format_task(task: dict) -> str:
    """Format a single task as a readable string."""
    status_icons = {
        "TODO": "[ ]", "IN_PROGRESS": "[~]", "BLOCKED": "[!]",
        "WAITING": "[…]", "IN_REVIEW": "[?]", "DONE": "[x]",
    }
    priority_icons = {"URGENT": "🔴", "HIGH": "🟠", "MEDIUM": "🟡", "LOW": "🟢"}

    icon = status_icons.get(task["status"], "[ ]")
    pri = priority_icons.get(task["priority"], "")

    line = f"{icon} #{task['id']} {pri} **{task['title']}**"

    if task.get("project_name") and task["project_name"] != "Inbox":
        line += f" [{task['project_name']}]"
    if task.get("due_date"):
        line += f" (due {task['due_date']})"
    if task.get("tags"):
        line += " " + " ".join(f"`{t}`" for t in task["tags"])
    if task.get("description"):
        line += f"\n  {task['description']}"
    if task.get("links"):
        for link in task["links"]:
            label = link.get("title") or link["link_type"]
            line += f"\n  🔗 [{label}]({link['url']})"
    if task.get("dependencies"):
        deps = ", ".join(f"#{d['id']} {d['title']}" for d in task["dependencies"])
        line += f"\n  ⛓ Depends on: {deps}"
    if task.get("notes"):
        latest = task["notes"][0]
        line += f"\n  💬 {latest['content']} ({latest['created_at']})"

    return line


def _format_task_list(tasks: list[dict], title: str = "") -> str:
    if not tasks:
        return f"**{title}**\nNo tasks found." if title else "No tasks found."
    header = f"**{title}** ({len(tasks)} tasks)\n" if title else ""
    return header + "\n".join(_format_task(t) for t in tasks)


def _detect_link_type(url: str) -> str:
    if re.search(r"github\.com/.+/pull/", url):
        return LinkType.GITHUB_PR.value
    if re.search(r"linear\.app/", url):
        return LinkType.LINEAR_TICKET.value
    if re.search(r"docs\.google\.com/", url):
        return LinkType.GOOGLE_DOC.value
    return LinkType.OTHER.value


def _validate_status(status: str) -> str:
    try:
        return TaskStatus(status.upper()).value
    except ValueError:
        valid = ", ".join(s.value for s in TaskStatus)
        raise ValueError(f"Invalid status '{status}'. Must be one of: {valid}")


def _validate_priority(priority: str) -> str:
    try:
        return TaskPriority(priority.upper()).value
    except ValueError:
        valid = ", ".join(p.value for p in TaskPriority)
        raise ValueError(f"Invalid priority '{priority}'. Must be one of: {valid}")


def _now() -> str:
    return datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S")


def _today() -> str:
    return date.today().isoformat()


def _end_of_week() -> str:
    today = date.today()
    days_until_sunday = 6 - today.weekday()
    return (today + timedelta(days=days_until_sunday)).isoformat()


# ── Project Tools ────────────────────────────────────────────────────────────

@mcp.tool()
def create_project(name: str, description: str = "") -> str:
    """Create a new project to group tasks."""
    conn = get_db()
    try:
        conn.execute(
            "INSERT INTO projects (name, description) VALUES (?, ?)",
            (name, description),
        )
        conn.commit()
        pid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        return f"Created project #{pid}: **{name}**"
    except sqlite3.IntegrityError:
        return f"Error: A project named '{name}' already exists."
    finally:
        conn.close()


@mcp.tool()
def list_projects(include_archived: bool = False) -> str:
    """List all projects with task counts."""
    conn = get_db()
    where = "" if include_archived else "WHERE p.status = 'ACTIVE'"
    rows = conn.execute(f"""
        SELECT p.*, COUNT(t.id) as task_count,
               SUM(CASE WHEN t.status != 'DONE' THEN 1 ELSE 0 END) as open_count
        FROM projects p
        LEFT JOIN tasks t ON t.project_id = p.id
        {where}
        GROUP BY p.id
        ORDER BY p.name
    """).fetchall()
    conn.close()

    if not rows:
        return "No projects found."

    lines = ["**Projects**\n"]
    for r in rows:
        status = f" (ARCHIVED)" if r["status"] == "ARCHIVED" else ""
        lines.append(f"- #{r['id']} **{r['name']}**{status} — {r['open_count'] or 0} open / {r['task_count']} total")
        if r["description"]:
            lines.append(f"  {r['description']}")
    return "\n".join(lines)


@mcp.tool()
def update_project(project_id: int, name: str | None = None, description: str | None = None) -> str:
    """Update a project's name or description."""
    conn = get_db()
    updates, params = [], []
    if name is not None:
        updates.append("name = ?")
        params.append(name)
    if description is not None:
        updates.append("description = ?")
        params.append(description)
    if not updates:
        conn.close()
        return "Nothing to update."

    updates.append("updated_at = ?")
    params.append(_now())
    params.append(project_id)

    conn.execute(f"UPDATE projects SET {', '.join(updates)} WHERE id = ?", params)
    conn.commit()
    conn.close()
    return f"Updated project #{project_id}."


@mcp.tool()
def archive_project(project_id: int) -> str:
    """Archive a project. Its tasks remain but are hidden from default views."""
    if project_id == 1:
        return "Error: Cannot archive the Inbox project."
    conn = get_db()
    conn.execute(
        "UPDATE projects SET status = 'ARCHIVED', updated_at = ? WHERE id = ?",
        (_now(), project_id),
    )
    conn.commit()
    conn.close()
    return f"Archived project #{project_id}."


# ── Task Tools ───────────────────────────────────────────────────────────────

@mcp.tool()
def create_task(
    title: str,
    description: str = "",
    priority: str = "MEDIUM",
    project_id: int = 1,
    due_date: str | None = None,
    tags: str | None = None,
) -> str:
    """Create a new task. Tags should be comma-separated (e.g. 'urgent,follow-up')."""
    priority = _validate_priority(priority)
    conn = get_db()

    # Verify project exists
    proj = conn.execute("SELECT name FROM projects WHERE id = ?", (project_id,)).fetchone()
    if not proj:
        conn.close()
        return f"Error: Project #{project_id} not found."

    conn.execute(
        "INSERT INTO tasks (title, description, priority, project_id, due_date) VALUES (?, ?, ?, ?, ?)",
        (title, description, priority, project_id, due_date),
    )
    tid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

    if tags:
        for tag in (t.strip() for t in tags.split(",") if t.strip()):
            conn.execute("INSERT OR IGNORE INTO task_tags (task_id, tag) VALUES (?, ?)", (tid, tag))

    conn.commit()

    task = dict(conn.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone())
    task = _enrich_task(conn, task)
    conn.close()
    return f"Created task:\n{_format_task(task)}"


@mcp.tool()
def list_tasks(
    status: str | None = None,
    priority: str | None = None,
    project_id: int | None = None,
    project_name: str | None = None,
    tag: str | None = None,
    due_date_before: str | None = None,
    due_date_after: str | None = None,
    include_done: bool = False,
) -> str:
    """List tasks with optional filters. Excludes DONE tasks by default."""
    conn = get_db()
    clauses, params = [], []

    if status:
        clauses.append("t.status = ?")
        params.append(_validate_status(status))
    elif not include_done:
        clauses.append("t.status != 'DONE'")

    if priority:
        clauses.append("t.priority = ?")
        params.append(_validate_priority(priority))

    if project_name:
        proj = conn.execute("SELECT id FROM projects WHERE name = ? COLLATE NOCASE", (project_name,)).fetchone()
        if proj:
            project_id = proj["id"]
        else:
            conn.close()
            return f"Error: No project named '{project_name}' found."

    if project_id is not None:
        clauses.append("t.project_id = ?")
        params.append(project_id)

    if tag:
        clauses.append("t.id IN (SELECT task_id FROM task_tags WHERE tag = ?)")
        params.append(tag)

    if due_date_before:
        clauses.append("t.due_date <= ?")
        params.append(due_date_before)

    if due_date_after:
        clauses.append("t.due_date >= ?")
        params.append(due_date_after)

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    rows = conn.execute(f"""
        SELECT t.* FROM tasks t
        {where}
        ORDER BY
            CASE t.priority WHEN 'URGENT' THEN 0 WHEN 'HIGH' THEN 1 WHEN 'MEDIUM' THEN 2 ELSE 3 END,
            CASE WHEN t.due_date IS NULL THEN 1 ELSE 0 END,
            t.due_date,
            t.created_at
    """, params).fetchall()

    tasks = [_enrich_task(conn, dict(r)) for r in rows]
    conn.close()
    return _format_task_list(tasks, "Tasks")


@mcp.tool()
def update_task(
    task_id: int,
    title: str | None = None,
    description: str | None = None,
    status: str | None = None,
    priority: str | None = None,
    project_id: int | None = None,
    due_date: str | None = None,
) -> str:
    """Update one or more fields on a task. Auto-logs status changes."""
    conn = get_db()

    old = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if not old:
        conn.close()
        return f"Error: Task #{task_id} not found."

    updates, params = [], []

    if title is not None:
        updates.append("title = ?")
        params.append(title)
    if description is not None:
        updates.append("description = ?")
        params.append(description)
    if status is not None:
        status = _validate_status(status)
        updates.append("status = ?")
        params.append(status)
    if priority is not None:
        priority = _validate_priority(priority)
        updates.append("priority = ?")
        params.append(priority)
    if project_id is not None:
        updates.append("project_id = ?")
        params.append(project_id)
    if due_date is not None:
        updates.append("due_date = ?")
        params.append(due_date)

    if not updates:
        conn.close()
        return "Nothing to update."

    updates.append("updated_at = ?")
    params.append(_now())
    params.append(task_id)

    conn.execute(f"UPDATE tasks SET {', '.join(updates)} WHERE id = ?", params)

    # Auto-log status changes
    if status and status != old["status"]:
        conn.execute(
            "INSERT INTO task_notes (task_id, content) VALUES (?, ?)",
            (task_id, f"Status changed from {old['status']} to {status}"),
        )

    conn.commit()

    task = dict(conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone())
    task = _enrich_task(conn, task)
    conn.close()
    return f"Updated task:\n{_format_task(task)}"


@mcp.tool()
def delete_task(task_id: int) -> str:
    """Permanently delete a task and all its links, tags, notes."""
    conn = get_db()
    row = conn.execute("SELECT title FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if not row:
        conn.close()
        return f"Error: Task #{task_id} not found."
    conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    conn.commit()
    conn.close()
    return f"Deleted task #{task_id}: {row['title']}"


# ── Link Tools ───────────────────────────────────────────────────────────────

@mcp.tool()
def link_task(task_id: int, url: str, link_type: str | None = None, title: str = "") -> str:
    """Attach a URL (GitHub PR, Linear ticket, Google Doc, etc.) to a task. Auto-detects link type from URL."""
    if link_type is None:
        link_type = _detect_link_type(url)
    conn = get_db()
    conn.execute(
        "INSERT INTO task_links (task_id, url, link_type, title) VALUES (?, ?, ?, ?)",
        (task_id, url, link_type, title),
    )
    conn.commit()
    lid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.close()
    return f"Linked #{lid} ({link_type}) to task #{task_id}: {url}"


@mcp.tool()
def unlink_task(link_id: int) -> str:
    """Remove a link from a task."""
    conn = get_db()
    conn.execute("DELETE FROM task_links WHERE id = ?", (link_id,))
    conn.commit()
    conn.close()
    return f"Removed link #{link_id}."


# ── Tag Tools ────────────────────────────────────────────────────────────────

@mcp.tool()
def add_tag(task_id: int, tag: str) -> str:
    """Add a tag to a task."""
    conn = get_db()
    conn.execute("INSERT OR IGNORE INTO task_tags (task_id, tag) VALUES (?, ?)", (task_id, tag))
    conn.commit()
    conn.close()
    return f"Added tag `{tag}` to task #{task_id}."


@mcp.tool()
def remove_tag(task_id: int, tag: str) -> str:
    """Remove a tag from a task."""
    conn = get_db()
    conn.execute("DELETE FROM task_tags WHERE task_id = ? AND tag = ?", (task_id, tag))
    conn.commit()
    conn.close()
    return f"Removed tag `{tag}` from task #{task_id}."


# ── Notes / Activity Log ────────────────────────────────────────────────────

@mcp.tool()
def add_note(task_id: int, content: str) -> str:
    """Add a timestamped note to a task's activity log."""
    conn = get_db()
    conn.execute("INSERT INTO task_notes (task_id, content) VALUES (?, ?)", (task_id, content))
    conn.commit()
    conn.close()
    return f"Added note to task #{task_id}."


# ── Agenda & Search ──────────────────────────────────────────────────────────

@mcp.tool()
def get_agenda(scope: str = "today") -> str:
    """Get your task agenda. Scope: 'today' (overdue + due today + in-progress), 'week', or 'all'."""
    conn = get_db()
    today = _today()
    end_of_week = _end_of_week()

    sections = []

    # Overdue
    rows = conn.execute("""
        SELECT * FROM tasks
        WHERE status != 'DONE' AND due_date IS NOT NULL AND due_date < ?
        ORDER BY due_date,
            CASE priority WHEN 'URGENT' THEN 0 WHEN 'HIGH' THEN 1 WHEN 'MEDIUM' THEN 2 ELSE 3 END
    """, (today,)).fetchall()
    overdue = [_enrich_task(conn, dict(r)) for r in rows]
    if overdue:
        sections.append(_format_task_list(overdue, "⚠️ Overdue"))

    # Due today / this week
    if scope == "today":
        rows = conn.execute("""
            SELECT * FROM tasks
            WHERE status != 'DONE' AND due_date = ?
            ORDER BY CASE priority WHEN 'URGENT' THEN 0 WHEN 'HIGH' THEN 1 WHEN 'MEDIUM' THEN 2 ELSE 3 END
        """, (today,)).fetchall()
        due_tasks = [_enrich_task(conn, dict(r)) for r in rows]
        if due_tasks:
            sections.append(_format_task_list(due_tasks, "📅 Due Today"))
    elif scope == "week":
        rows = conn.execute("""
            SELECT * FROM tasks
            WHERE status != 'DONE' AND due_date >= ? AND due_date <= ?
            ORDER BY due_date,
                CASE priority WHEN 'URGENT' THEN 0 WHEN 'HIGH' THEN 1 WHEN 'MEDIUM' THEN 2 ELSE 3 END
        """, (today, end_of_week)).fetchall()
        due_tasks = [_enrich_task(conn, dict(r)) for r in rows]
        if due_tasks:
            sections.append(_format_task_list(due_tasks, "📅 Due This Week"))

    # In progress / blocked / waiting / in review
    active_statuses = ("IN_PROGRESS", "BLOCKED", "WAITING", "IN_REVIEW")
    placeholders = ",".join("?" for _ in active_statuses)
    rows = conn.execute(f"""
        SELECT * FROM tasks
        WHERE status IN ({placeholders})
        ORDER BY CASE priority WHEN 'URGENT' THEN 0 WHEN 'HIGH' THEN 1 WHEN 'MEDIUM' THEN 2 ELSE 3 END,
            CASE WHEN due_date IS NULL THEN 1 ELSE 0 END, due_date
    """, active_statuses).fetchall()
    # Exclude tasks already shown in overdue/due sections
    shown_ids = {t["id"] for section_tasks in [overdue] + ([due_tasks] if 'due_tasks' in dir() else []) for t in section_tasks}
    active = [_enrich_task(conn, dict(r)) for r in rows if r["id"] not in shown_ids]
    if active:
        sections.append(_format_task_list(active, "🔄 In Progress / Active"))

    # For 'all' scope, also show remaining TODO tasks
    if scope == "all":
        rows = conn.execute("""
            SELECT * FROM tasks
            WHERE status = 'TODO'
            ORDER BY CASE priority WHEN 'URGENT' THEN 0 WHEN 'HIGH' THEN 1 WHEN 'MEDIUM' THEN 2 ELSE 3 END,
                CASE WHEN due_date IS NULL THEN 1 ELSE 0 END, due_date
        """).fetchall()
        all_shown = shown_ids | {t["id"] for t in active}
        todo = [_enrich_task(conn, dict(r)) for r in rows if r["id"] not in all_shown]
        if todo:
            sections.append(_format_task_list(todo, "📋 TODO"))

    conn.close()

    if not sections:
        if scope == "today":
            return "🎉 **All clear!** No tasks due today, nothing overdue, nothing in progress."
        elif scope == "week":
            return "🎉 **All clear!** No tasks due this week."
        else:
            return "🎉 **All clear!** No open tasks."

    # Summary line
    total = sum(len(s.split("\n")) - 1 for s in sections)  # rough count
    summary = f"**Agenda ({scope})** — {len(overdue)} overdue"
    if 'due_tasks' in dir():
        summary += f", {len(due_tasks)} due"
    summary += f", {len(active)} active\n"

    return summary + "\n\n".join(sections)


@mcp.tool()
def search_tasks(query: str, include_done: bool = False) -> str:
    """Full-text search across task titles and descriptions."""
    conn = get_db()

    # Try FTS5 first, fall back to LIKE
    try:
        done_filter = "" if include_done else "AND t.status != 'DONE'"
        rows = conn.execute(f"""
            SELECT t.* FROM tasks_fts fts
            JOIN tasks t ON t.id = fts.rowid
            WHERE tasks_fts MATCH ? {done_filter}
            ORDER BY rank
            LIMIT 20
        """, (query,)).fetchall()
    except sqlite3.OperationalError:
        like = f"%{query}%"
        done_filter = "" if include_done else "AND status != 'DONE'"
        rows = conn.execute(f"""
            SELECT * FROM tasks
            WHERE (title LIKE ? OR description LIKE ?) {done_filter}
            LIMIT 20
        """, (like, like)).fetchall()

    tasks = [_enrich_task(conn, dict(r)) for r in rows]
    conn.close()
    return _format_task_list(tasks, f"Search: '{query}'")


# ── Dependency Tools ─────────────────────────────────────────────────────────

@mcp.tool()
def add_dependency(task_id: int, depends_on_id: int) -> str:
    """Mark a task as depending on another task."""
    if task_id == depends_on_id:
        return "Error: A task cannot depend on itself."
    conn = get_db()
    try:
        conn.execute(
            "INSERT INTO task_dependencies (task_id, depends_on_id) VALUES (?, ?)",
            (task_id, depends_on_id),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        return f"Error: Dependency already exists or task not found."
    conn.close()
    return f"Task #{task_id} now depends on #{depends_on_id}."


@mcp.tool()
def remove_dependency(task_id: int, depends_on_id: int) -> str:
    """Remove a dependency between tasks."""
    conn = get_db()
    conn.execute(
        "DELETE FROM task_dependencies WHERE task_id = ? AND depends_on_id = ?",
        (task_id, depends_on_id),
    )
    conn.commit()
    conn.close()
    return f"Removed dependency: #{task_id} no longer depends on #{depends_on_id}."


# ── Entry Point ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    mcp.run(transport="stdio")
