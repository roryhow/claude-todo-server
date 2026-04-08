# claude-todo-server

A personal task management MCP server for Claude Code. Stores tasks in a local SQLite database with support for projects, tags, links, dependencies, notes, and full-text search.

## Features

- **Projects** - group tasks into projects (default "Inbox" project created automatically)
- **Tasks** - create, update, delete, search tasks with status, priority, due dates
- **Tags** - flexible tagging system
- **Links** - attach URLs (GitHub PRs, Linear tickets, Google Docs) with auto-detection
- **Dependencies** - mark tasks as depending on other tasks
- **Notes** - timestamped activity log per task
- **Agenda** - daily/weekly/all agenda views with overdue tracking
- **Full-text search** - FTS5-powered search across titles and descriptions

## Setup

### Prerequisites

- Python 3.11+
- [uv](https://docs.astral.sh/uv/) (Python package manager)
- [Claude Code](https://docs.anthropic.com/en/docs/claude-code)

### Install

1. Clone this repo to `~/.claude-todos`:

```bash
git clone https://github.com/roryhow/claude-todo-server.git ~/.claude-todos
```

2. Register the MCP server with Claude Code:

```bash
claude mcp add --scope user todo-server -- uv run --directory ~/.claude-todos python server.py
```

3. (Optional) Allow all todo-server tools without per-call prompts - add this to your `~/.claude/settings.json` under `permissions.allow`:

```json
"mcp__todo-server__*"
```

That's it. The SQLite database (`tasks.db`) is created automatically on first use.

### Verify

Run Claude Code and try:

```
/todos
```

Or ask Claude to list your tasks. If the server is connected, you'll see the todo-server tools available.

## How it works

The server runs via stdio transport - Claude Code launches it on demand using `uv run`. No background process, no port binding. The database lives at `~/.claude-todos/tasks.db`.

### Task statuses

`TODO` | `IN_PROGRESS` | `BLOCKED` | `WAITING` | `IN_REVIEW` | `DONE`

### Task priorities

`LOW` | `MEDIUM` | `HIGH` | `URGENT`

### Available tools

| Tool | Description |
|------|-------------|
| `create_task` | Create a task with title, description, priority, project, due date, tags |
| `list_tasks` | List/filter tasks by status, priority, project, tag, due date |
| `update_task` | Update task fields (auto-logs status changes) |
| `delete_task` | Permanently delete a task |
| `search_tasks` | Full-text search across titles and descriptions |
| `get_agenda` | Daily/weekly/all agenda with overdue tracking |
| `create_project` | Create a project to group tasks |
| `list_projects` | List projects with task counts |
| `update_project` | Update project name/description |
| `archive_project` | Archive a project |
| `link_task` | Attach a URL to a task (auto-detects type) |
| `unlink_task` | Remove a link |
| `add_tag` / `remove_tag` | Manage task tags |
| `add_note` | Add a timestamped note to a task |
| `add_dependency` / `remove_dependency` | Manage task dependencies |
