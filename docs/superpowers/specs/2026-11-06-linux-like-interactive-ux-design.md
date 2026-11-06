# Linux-like Interactive Serial Console — Design

**Date:** 2026-11-06
**Status:** approved
**Target:** WSL Serial Debug Tool interactive mode (`si` / `wsl-serial -i`)

## Goal

Make the interactive console behave like a normal Linux terminal: a live device
prompt, correct terminal width, color output, persistent history, bash-like Tab
completion, local shortcuts, and Ctrl-C that cancels input or interrupts the
running device command instead of exiting the tool.

## Verified device facts (COM25, Android 9 / Toybox 0.8.4)

- Device shell: `/system/bin/sh` (mksh), prompt `console:/proc $`; a non-zero
  exit status prefixes the prompt (e.g. `130|console:/proc $`).
- `stty size` initially `0 0`; `stty rows R cols C` changes `ls` layout.
- `stty -echo` sent as its own command removes all command echo and the
  `<`/backspace redraw artifacts long commands produce.
- ANSI color passes through unchanged; `ls --color=always` works.
- Shell aliases (`ll`, `la`, `ls`) work and persist for the shell lifetime.
- A PowerShell resident session using `StreamReader.ReadLineAsync()` can poll
  stdin while a device command is running; writing `0x03` produced a real
  SIGINT (`130|console:/proc $` returned immediately from `sleep 30`).

## Chosen approach

**A. Device shell initialization + local UI layer + asynchronous interrupt.**

- Device-side initialization is applied once per session and is opt-out.
- Prompt/cwd/color/history/shortcuts live in the local client.
- Ctrl-C at the prompt only cancels the line; during a command it sends a real
  SIGINT through the resident session.

Rejected alternatives:

- **B. Local-only filtering** — cannot reliably remove long-command echo
  artifacts or fix `ls` width; more code for a worse result.
- **C. Full PTY / terminal emulation** — out of scope; device has no pty and
  vi/top support was not requested.

## Design

### 1. Device shell init (opt-out)

On a successful resident-session start, if a shell prompt was detected and
`shell_init` is enabled, the resident PowerShell sends (and discards):

1. `stty echo` — recover from a previous abnormal exit
2. `stty rows <rows> cols <cols>` — from the client's terminal size
3. `export TERM=xterm-256color`
4. `alias ll='ls -l'; alias la='ls -a'; alias l='ls -CF'`
5. `stty -echo` — last, so user commands are not echoed

On `QUIT`, stdin EOF, or a `__WSLRESTORE__` control line, the session sends
`stty echo` before closing. If the device is in U-Boot (`E NOWAKE`), init is
skipped. Failures are logged and non-fatal.

Terminal size is stored in the server (`term_rows`, `term_cols`) and applied by
the resident script; the client sends `__WSLSERVER_RESIZE__` when its size
changes or on interactive start.

Config: `shell_init = true` (default). CLI: `--no-shell-init` (passed to a
newly spawned server; an already-running server requires a restart).

### 2. Prompt and cwd

- Parse the last prompt after the command marker from the raw response.
- Support `console:/proc $`, `130|console:/path $`, `root@host:/path#`, and
  bare `#`/`$`.
- Store `device_prompt` and `device_cwd`; return `prompt` + `cwd` in every
  command result and in the server status snapshot.
- Interactive prompt mirrors the device prompt with ANSI colors:
  exit-status prefix yellow, path bold blue, `$` green, `#` red. Use
  `\001`/`\002` around ANSI so readline counts the prompt width correctly.
- `--simple-prompt` restores `serial> `; non-TTY output always uses the simple
  prompt.

### 3. Display

- With echo off, responses contain output, marker, and prompt only.
- Keep ANSI escapes; strip marker/prompt lines and trailing blank lines.
- Interactive `ls` is rewritten to `ls --color=always` only when stdout is a
  TTY, colors are enabled, and the command has no pipe/redirection. This keeps
  `-c`, batch, and JSON output free of escape codes.
- Android `logcat` lines get level colors (V/D/I/W/E/F); kernel/`dmesg` lines
  get a dim timestamp and red/yellow error/warning highlighting. This applies
  to interactive output and real-time streams only.
- `NO_COLOR` is intentionally ignored (agent/CI shells often export it); use
  `--no-color` or `color = never`.
- No pager in this iteration.

### 4. Interactive input

- History: `~/.wsl-serial/history`, loaded on start, saved on exit,
  `set_history_length(2000)`.
- Tab: `tab: complete` + `show-all-if-ambiguous on`; keep device path
  completion.
- Ctrl-L: readline `clear-screen`.
- Ctrl-C at prompt: clear the line and stay.
- Ctrl-D / `quit` / `exit`: exit.
- Real-time commands (`logcat` unless dump/clear/size, `dmesg -w`,
  `tail -f/-F`, or explicit `stream <cmd>`) use a streaming protocol:
  the resident session emits `S <b64>` chunks, the server forwards them over
  JSON lines, and the client prints them immediately. Ctrl-C writes `0x03`
  and ends the stream. A timed-out normal command is interrupted instead of
  being left running on the device.
- Ctrl-C during a command:
  - client catches `KeyboardInterrupt` while waiting for the response and sends
    `__WSLSERVER_INTERRUPT__`;
  - server writes `__WSLINT__` to the resident session stdin without taking the
    command lock;
  - resident PS writes `0x03` to the serial port while its read loop is active;
  - client keeps waiting on the original socket and prints
    `⏹ 已中断设备命令`.

### 5. Local shortcuts

`ll`, `la`, `l`, `..`, `...`, `clear`, `history`, `history -c`, plus the
existing `status`/`reconnect`. Aliases expand locally; `clear`/`history` are
local actions. `cd` is not intercepted.

### 6. Protocol

- Results gain `prompt`/`cwd` (backwards compatible).
- New control requests: `__WSLSERVER_INTERRUPT__`, `__WSLSERVER_RESIZE__`.
- Resident PS stdin becomes asynchronous (`StreamReader.ReadLineAsync`);
  control lines: `__WSLPING__`, `__WSLINT__`, `__WSLRESTORE__`, `QUIT`, command.
- Fallback: if the asynchronous reader cannot be created, use the existing
  blocking `ReadLine`; Ctrl-C degrades to prompt cancellation.

### 7. Errors and risks

- If both server and resident PS are killed, device echo may remain off. The
  next session's first init command restores it; documented.
- Aliases/TERM persist for the device shell lifetime; `--no-shell-init`
  disables all device changes.
- Async resident change is the highest-risk item: fake-PS tests first, then a
  real `sleep 30` + Ctrl-C check, and the stability suite must stay green.

## Testing

- Unit: prompt parsing (all formats), ANSI prompt rendering, shortcut
  expansion, `ls` color rewrite rules, `--no-shell-init` script generation.
- Integration (fake PowerShell): init script contents, prompt metadata,
  resize request, interrupt during a hanging command, echo restore tokens,
  history file, existing 7 stability tests.
- Real COM25: colored multi-column `ls`; `cd /data` prompt; `stty size`;
  `sleep 30` + Ctrl-C; disconnect/reconnect re-init; exit restores `echo`.

## Delivery

- Phase 1: init/echo/size, prompt/cwd, color/cleaning, history/Tab/Ctrl-L,
  shortcuts, prompt-level Ctrl-C.
- Phase 2: real interrupt during command, resize sync.


## Follow-up (2026-11-06): redirection completion and saved commands

- Tab completion recognizes redirection targets (`>`, `>>`, `2>`, `<`) and
  path-like tokens anywhere in the line, including `>/dev/` without a space.
  Candidates come from the device (`ls -1dp <prefix>*`) and are cached per
  input line.
- Multiple candidates are printed by the client in pages of 20 with a
  `more ...` hint; pressing Tab again shows the next page, and typing narrows
  the range. A single candidate is inserted directly. Readline's own ambiguous
  listing/bell is disabled so the menu is deterministic.
- A local numbered command store is added at
  `~/.wsl-serial/saved_commands.json`:
  - `save "command"` / `save` (last executed) / `save ""`
  - `save list`, `save run N`, `save del N`, `save clear`, `save -h`
  - `save run N` re-enters the normal interactive dispatch, so streaming,
    colors, shortcuts and Ctrl-C all apply.
  - Tab completes `save` subcommands and saved numbers.
