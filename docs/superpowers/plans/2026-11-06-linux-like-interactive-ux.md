# Linux-like Interactive Serial Console — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `si` feel like a normal Linux shell: live device prompt, correct
width, color output, persistent history, shortcuts, and real Ctrl-C.

**Architecture:** Device shell init is performed by the resident PowerShell
session (opt-out). The Python client renders the prompt, handles history and
shortcuts, and manages interrupts. The server exposes prompt/cwd/resize and an
interrupt control request. The resident session switches from blocking
`ReadLine` to `StreamReader.ReadLineAsync` so it can write `0x03` while a
command is running.

**Tech Stack:** Python 3.8+, Windows PowerShell 5.1, .NET `SerialPort` /
`StreamReader`, GNU readline, Android mksh/Toybox.

## Global Constraints

- Keep the 7 existing stability tests green; no regression in auto-reconnect.
- `-c`, batch, `--json`, and non-TTY output must stay free of ANSI escapes.
- All device changes are disabled by `--no-shell-init` / `shell_init = false`.
- Echo must be restored on every clean shutdown and before reconnect.
- The async resident session must fall back to the current blocking reader if
  the async setup fails.
- Do not implement full-screen/PTY applications (vi/top) in this iteration.

---

### Task 1: Prompt/cwd parsing and metadata

**Files:**
- Modify: `wsl_serial.py` (`WSLSerial._extract_prompt`, `_finish_response`,
  `execute_command`, `execute_batch`, `start_session`, `status_snapshot`)
- Test: `tests/test_interactive_ux.py`

**Interfaces:**
- Produces: `WSLSerial.device_prompt: Optional[str]`,
  `WSLSerial.device_cwd: Optional[str]`,
  `WSLSerial._extract_prompt(raw: str, marker: str) -> (str|None, str|None)`,
  `WSLSerial._finish_response(raw, command, marker) -> str`
- Result dicts gain `'prompt'` and `'cwd'`.

- [ ] Write failing tests for:
  - `console:/proc $` → prompt `console:/proc $`, cwd `/proc`
  - `130|console:/data $` → prompt includes `130|`, cwd `/data`
  - `root@host:/tmp#` → cwd `/tmp`
  - no prompt → previous values retained, no exception
- [ ] Run tests and verify failure.
- [ ] Implement `_extract_prompt` (search after the last marker occurrence),
  `_finish_response`, and result fields.
- [ ] Run tests; verify pass.
- [ ] Commit.

### Task 2: Local interactive UI helpers

**Files:**
- Modify: `wsl_serial.py` (`_load_history`, `_save_history`,
  `_render_prompt`, `_expand_local_command`, `_prepare_interactive_command`,
  `_interactive_server`, `_interactive_local`)
- Test: `tests/test_interactive_ux.py`

**Interfaces:**
- Produces: `WSLSerial.color_enabled: bool`,
  `WSLSerial.prompt_style: str`,
  `WSLSerial._render_prompt(device_prompt: str|None) -> str`,
  `WSLSerial._expand_local_command(line) -> str|None` (None = handled locally),
  `WSLSerial._prepare_interactive_command(line) -> str|None`

- [ ] Tests: alias expansion (`ll /x` → `ls -l /x`, `..` → `cd ..`),
  `ls` color rewrite only for TTY/no-pipe, simple prompt fallback,
  history file round-trip with a temp HOME.
- [ ] Add CLI flags `--simple-prompt`, `--no-color` and config keys
  `prompt_style`, `color`; implement colored prompt with readline
  `\001`/`\002` markers.
- [ ] Replace the interactive loops' Ctrl-C handling: prompt-level Ctrl-C
  clears the line and continues; EOF exits.
- [ ] Read/write history on session start/exit.
- [ ] Run tests; commit.

### Task 3: Device shell init and echo restore

**Files:**
- Modify: `wsl_serial.py` (`RESIDENT_PS`, `start_session`, `stop_session`,
  `__init__`, `main`, `_spawn_server`, `run_server`)
- Test: `tests/test_interactive_ux.py`

**Interfaces:**
- `WSLSerial.shell_init: bool`, `WSLSerial.term_rows: int`,
  `WSLSerial.term_cols: int`
- `_spawn_server(no_shell_init: bool = False)`
- `run_server(no_shell_init: bool = False)`

- [ ] Tests inspect the generated resident script for
  `stty rows`, `stty -echo`, aliases, and that `%INIT%` is `0` when disabled.
- [ ] Implement config `shell_init` + CLI `--no-shell-init`; pass the flag to a
  spawned server.
- [ ] Add the init block after wake (only when `$woke` and `%INIT%`), and
  `stty echo` on QUIT/EOF/`__WSLRESTORE__`.
- [ ] `stop_session()` sends `__WSLRESTORE__` before QUIT.
- [ ] Run stability + new tests; commit.

### Task 4: Terminal size sync

**Files:**
- Modify: `wsl_serial.py` (`run_server`, `__WSLSERVER_RESIZE__` handler,
  `WSLSerial.apply_terminal_size`, interactive loops)
- Test: `tests/test_interactive_ux.py`

**Interfaces:**
- Request `{'commands': ['__WSLSERVER_RESIZE__'], 'rows': R, 'cols': C}`.
- Status gains `term_rows`, `term_cols`, `shell_init`, `prompt`, `cwd`.

- [ ] Test resize updates status and sends `stty rows/cols` through a fake PS.
- [ ] Client sends resize at interactive start and when size changes.
- [ ] Local mode applies size before commands when changed.
- [ ] Run tests; commit.

### Task 5: Asynchronous resident session and real Ctrl-C

**Files:**
- Modify: `wsl_serial.py` (`RESIDENT_PS`, `WSLSerial._io_lock`,
  `send_interrupt`, `_session_roundtrip`, `session_ping`, `stop_session`,
  `__WSLSERVER_INTERRUPT__` handler, `_server_request` interruptible path,
  interactive command execution)
- Test: `tests/test_interactive_ux.py`

**Interfaces:**
- `WSLSerial.send_interrupt() -> bool`
- `_server_request(..., interruptible: bool = False)`
- Control request `__WSLSERVER_INTERRUPT__`.

- [ ] Fake PS: a `sleep` command blocks until `__WSLINT__` arrives, then
  returns partial output and a prompt.
- [ ] Test server interrupt request returns immediately and the pending
  command result contains the prompt.
- [ ] Implement async stdin reader (`StreamReader.ReadLineAsync`,
  `__WSLPING__`, `__WSLINT__`, `__WSLRESTORE__`, QUIT, EOF, command) with a
  blocking fallback.
- [ ] Client catches Ctrl-C while awaiting a result, sends the interrupt
  request, prints `⏹ 已中断设备命令`, and resumes reading the same socket.
- [ ] Run tests; commit.

### Task 6: Fake PowerShell and regression coverage

**Files:**
- Modify: `tests/fake_powershell.py`
- Test: `tests/test_stability.py`, `tests/test_interactive_ux.py`

- [ ] Fake records the resident script, implements prompt/cwd, `cd`,
  `__WSLINT__` interrupt during `sleep`, `__WSLRESTORE__`, and resize.
- [ ] Add the new tests from Tasks 1–5.
- [ ] Run `python3 -m unittest discover -s tests -v`; all pass.
- [ ] Commit.

### Task 8: Follow-up — log colors and real-time streaming

**Files:** `wsl_serial.py`, `README.md`, `tests/fake_powershell.py`,
`tests/test_interactive_ux.py`

- `ls`/`ll` color restored (ignore `NO_COLOR`; `--no-color` still wins).
- `logcat` level colors; kernel/dmesg error/warning highlighting.
- Streaming protocol: `__WSLSTREAM__` / `S <b64>` / `E STREAM_END`;
  server `stream=True` request; client `_client_stream` + `_StreamPrinter`.
- Streaming detection: `logcat` (not `-d/-t/-c/-g/-G/-h`), `dmesg -w`,
  `tail -f/-F`, `stream <cmd>`.
- Timed-out commands send Ctrl-C so they cannot leave the device shell stuck.
- Tests: formatter, detection, fake stream round-trip, real `logcat` + Ctrl-C.

### Task 9: Follow-up — redirection completion and saved commands

**Files:** `wsl_serial.py`, `README.md`, `tests/test_interactive_ux.py`

- `_completion_candidates(line, text, fetch)` handles redirection prefixes,
  general path tokens, command names and `save` subcommands.
- `_handle_save_command` implements the numbered command store
  (`save`, `save "..."`, `list`, `run N`, `del N`, `clear`, `-h`).
- Interactive loops support a `forced_command` so `save run N` reuses the
  normal dispatch path (streaming/colors/Ctrl-C).
- Tests: helper units, server-mode save/run, local-mode save/run, real
  redirection completion in a pty.

### Task 7: Real-device acceptance and docs

**Files:**
- Modify: `README.md`
- Verify: live COM25

- [ ] Use a pty harness (`script`/Python `pty`) to verify colored prompt and
  Ctrl-C end to end.
- [ ] Real checks: `ls` colored/columns; `cd /data` prompt; `stty size`;
  `sleep 30` + Ctrl-C returns promptly; disconnect/reconnect re-inits; exit
  restores `echo`.
- [ ] Update README with the new behavior, flags, and `--no-shell-init` risk.
- [ ] Run full tests + `--server-health`; commit.

---

## Self-review

- Spec coverage: all approved sections mapped to Tasks 1–7.
- No placeholders: signatures, request names, commands, and verification
  commands are explicit.
- Type consistency: `prompt`/`cwd` fields, `term_rows`/`term_cols`,
  `__WSLSERVER_INTERRUPT__`, `__WSLSERVER_RESIZE__`, `__WSLINT__`,
  `__WSLRESTORE__` used consistently across tasks.
