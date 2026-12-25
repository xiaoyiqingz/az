# az

## Setup

Install project dependencies:

```bash
uv sync
```

Install project-local Codex skills:

```bash
uvx library-skills --all
```

This command installs library-provided skills into the project's `.agents/` directory.

## Run

Start the CLI app with:

```bash
uv run main.py
# or bind a specific project directory to this session
uv run main.py --project-path /path/to/project
# or resume an existing session and restore its bound project directory
uv run main.py --resume <session_id>
```

Start the local Web UI:

```bash
uv run main.py web
# then open http://127.0.0.1:8000

# bind newly created Web sessions to a specific project directory
uv run main.py web --project-path /path/to/project --port 8080
```

The Web UI uses the same-origin SSE endpoint at
`POST /api/v1/sessions/{session_id}/messages`. The browser sends only a
session ID and prompt; history and the bound project directory remain on the
server.

Current runtime layout:

```text
main.py                 # CLI startup entry
core/                   # runtime orchestration
config/                 # settings loading
ui/cli/                 # terminal input/output
ui/web/                 # web UI placeholder
interfaces/http/        # HTTP interface placeholder
infra/                  # observability and infrastructure
scripts/run_tests.py    # test runner helper
```

Session data is stored under:

```text
${AZ_HOME:-~/.az}/sessions/<session_id>/
```

By default `AZ_HOME` resolves to `~/.az`. Select a different home with
`--az-home` or the process environment variable `AZ_HOME` before
startup; it cannot be configured from the `.env` that lives inside the home.

The application loads its runtime environment from `$AZ_HOME/.env`. When
`SKILLS_DIR` and `MCP_CONFIG_PATH` are omitted, it uses
`$AZ_HOME/skills` and `$AZ_HOME/mcp.json` respectively. Use
`--az-home` or the process environment variable `AZ_HOME` to select a
different home before startup. Values in `$AZ_HOME/.env` take precedence over
variables already exported in the shell.

On CLI startup, if `$AZ_HOME/.env` is missing or incomplete, a setup wizard
asks for the missing values in order (model provider, base URL, model name,
API key, `OBS_BACKEND`, planning mode) and writes them back to `.env`, keeping
existing lines, comments and file permissions. Run
`uv run main.py --setup` to review every value again. `AZ_MODEL_PROVIDER`
selects the chat model: `deepseek`, `qwen`, `mimo` or `ollama`. Web mode
assumes the configuration is already complete.

Inside the CLI, `/model` opens a menu showing each model's status, and
`/model <name>` switches directly. A model that is already configured takes
effect immediately; otherwise only its missing settings are asked for first.
The conversation history is kept, and the choice is saved as
`AZ_MODEL_PROVIDER` for the next startup.

Use `/voice` to enter voice mode and `/text` to return to text mode. In voice
mode, press Enter to start recording and Enter again to stop, or Escape to cancel;
the start waits for one second without repeated Enter events to accommodate a
long press on terminals that do not report key release events.
Recordings stop automatically after 120 seconds. Slash commands remain available
at the prompt.
DeepSeek transcribes the recording, the existing Agent handles the resulting
text, and DeepSeek reads the final answer aloud. Audio stays in memory rather
than being saved to files; recognized text follows the normal session history.
Press Escape or Ctrl-C to cancel speech synthesis or playback.
This requires `DEEPSEEK_API_KEY`, working microphone and speaker devices, and
PortAudio (for example, `brew install portaudio` on macOS). Speech API calls
are billed separately and are not included in the CLI's Agent usage estimate.

The CLI displays the session's cumulative input tokens, output tokens and
estimated cost after each completed turn. Use `/usage` to show them again.
The totals and per-turn records are saved in `sessions/<session_id>/usage.json`
and restored with the session. Cached input tokens are recorded separately;
input totals include them. Cost is in USD, and requests without a matching price
are reported as unknown. Existing history predating the usage file, interrupted
or failed turns, and Web turns are not included in the CLI totals. Provider
usage may itself be incomplete; estimates are not a billing statement.

Telemetry is disabled unless `OBS_BACKEND` is explicitly set to `logfire` or
`langfuse`. The Langfuse backend additionally requires `LANGFUSE_PUBLIC_KEY`
and `LANGFUSE_SECRET_KEY`.

The bound project directory is stored in the current session metadata. If `--project-path` is omitted, the CLI defaults to the current working directory. When resuming with `--resume`, the stored project directory is restored and takes precedence over any new `--project-path` value.

## MCP config

The app loads MCP servers from `AZ_HOME/mcp.json` by default.
You can override the location in `.env`:

```bash
MCP_CONFIG_PATH=/absolute/path/to/mcp.json
```

Example `mcp.json`:

```json
{
  "mcpServers": {
    "mysql": {
      "command": "${MYSQL_MCP_COMMAND}",
      "args": [],
      "env": {
        "MYSQL_HOST": "${MYSQL_HOST}",
        "MYSQL_PORT": "${MYSQL_PORT}",
        "MYSQL_USER": "${MYSQL_USER}",
        "MYSQL_PASS": "${MYSQL_PASS}",
        "MYSQL_DB": "${MYSQL_DB}",
        "ALLOW_INSERT_OPERATION": "${ALLOW_INSERT_OPERATION:-false}",
        "ALLOW_UPDATE_OPERATION": "${ALLOW_UPDATE_OPERATION:-false}",
        "ALLOW_DELETE_OPERATION": "${ALLOW_DELETE_OPERATION:-false}"
      }
    }
  }
}
```

## Skills config

The app uses the third-party `pydantic-ai-skills` package to load agent skills from a standard directory layout:

```bash
SKILLS_DIR=/custom/path/to/skills
```

Each skill should be stored as:

```text
$AZ_HOME/skills/
  <skill_name>/
    SKILL.md
    REFERENCE.md        # optional
    resources/          # optional
    scripts/            # optional
```

At runtime the skills toolset exposes:

- `list_skills`
- `load_skill`
- `read_skill_resource`
- `run_skill_script`

The project wires this through `pydantic-ai-skills` `SkillsToolset`. The directory comes from `SKILLS_DIR`; when omitted, it defaults to `$AZ_HOME/skills`.

## Build executable

Install development dependencies with `uv sync --group dev`, then use the Makefile:

```bash
make run             # uv run main.py --az-home .az
make build-onedir    # dist/onedir/az/
make build-onefile   # dist/onefile/az
```

The executable reads `.env`, optional `mcp.json`, optional `skills/`, and
session data from AZ Home at runtime. Do not package those user-owned files
into the build output.

Frozen builds disable Logfire's generic Pydantic plugin before importing
Pydantic AI, because that plugin requires Python source unavailable inside a
PyInstaller archive. AZ's explicit Pydantic AI tracing remains enabled.
The frozen entry point also adds PyInstaller's bundle directory to the metadata
search path for Pydantic AI's runtime package-version lookup.
For local macOS testing, leave `CODESIGN_IDENTITY` unset and let PyInstaller
use its default ad-hoc signing. For distribution, provide one real `Developer
ID Application` identity so all embedded binaries share the same Team ID, for
example:

```bash
make build-onedir CODESIGN_IDENTITY="Developer ID Application: Your Name"
```
## Web 服务后台管理

在项目目录使用以下脚本后台启动、停止或重启 Web 服务；服务输出不会保留日志：

```bash
./az-web.sh start
./az-web.sh status
./az-web.sh restart
./az-web.sh stop
```
