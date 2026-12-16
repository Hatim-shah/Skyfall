"""Google plan provider: plans through the user's own Gemini CLI.

`gemini-plan:` runs the Gemini CLI the user already installed and signed in
with (a Google AI Pro / Ultra / free plan, via `gemini` -> Login with Google)
in non-interactive mode. Nobody needs an API key.

What Skyfall does and does not do here:

- It finds `gemini` in the usual install folders, then absolute PATH folders
  (never empty, relative or current-folder entries), or takes an absolute
  `gemini_bin` / SKYFALL_GEMINI_BIN. The file, its folder and a link's target
  must be owned by this user, the system or an administrator and writable by
  nobody else (on Windows, the file's DACL). It never installs or downloads
  it, and the CLI runs with a trimmed environment (no API keys) and the home or
  an empty folder as working folder.
- It never reads, copies or forwards the user's Gemini credentials. The CLI
  signs in by itself and keeps its own state.
- The CLI answers in plain text; Skyfall reads its lines and hands them to the
  same LineParser, safety gate and mode (dry-run, background, drive) as every
  other provider. Flags are taken from what this CLI's own `--help` lists: the
  prompt, the model, plain-text output and, when it exists, plan approval mode
  (which never edits or runs anything). An older CLI without them still runs
  with just the prompt.
- Screen frames are not sent: the CLI takes text, and Skyfall does not write
  screenshots to disk to hand them over. The model still gets the task, the
  accessibility text and everything else in the prompt.

Each `stream()` call is one CLI run: the brain sends a fresh prompt and context
every turn, so no history is kept in the CLI.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path
from typing import Any, AsyncIterator, Sequence

from ..redact import redact_provider_text
from . import agent_cli as _cli
from . import chatgpt as _cli_trust
from .base import Frame, Message, ProviderError, StreamTiming, ToolSpec

INSTALL_HINT = (
    "Skyfall could not find a trusted Gemini CLI. Install it yourself "
    "(`npm install -g @google/gemini-cli`), run `gemini` once and sign in with Google, "
    "or set gemini_bin / SKYFALL_GEMINI_BIN to its absolute path."
)
SIGN_IN_HINT = "Run `gemini` in a terminal and choose Login with Google."
TURN_TIMEOUT_S = 120.0


def find_gemini(config: Any = None, env: dict[str, str] | None = None, home: Path | None = None) -> str | None:
    """Absolute path to the user's Gemini CLI, or None. Looks only; never installs."""
    env = os.environ if env is None else env
    explicit = (getattr(config, "gemini_bin", "") or _cli.env_get(env, "SKYFALL_GEMINI_BIN") or "").strip()
    return _cli.find(
        "gemini",
        explicit=explicit,
        env=env,
        home=home,
        dirs=lambda h, _env: _cli_trust._candidate_dirs(h),
        path_folders=_cli_trust._path_dirs,
        owner=_cli_trust._safe_owner,
        trusted=_cli_trust.trusted_executable,
    )


def child_env(exe: str, env: dict[str, str] | None = None, home: Path | None = None) -> dict[str, str]:
    return _cli.child_env(
        exe,
        env,
        home,
        dirs=lambda h, _env: _cli_trust._candidate_dirs(h),
        owner=_cli_trust._safe_owner,
    )


def build_prompt(messages: Sequence[Message]) -> str:
    """The whole turn as one text prompt: system instructions first, then the
    conversation. The CLI has no separate system channel."""
    system = "\n\n".join(m.content for m in messages if m.role == "system" and m.content)
    convo = [m for m in messages if m.role != "system" and m.content]
    if len(convo) == 1:
        body = convo[0].content
    else:
        body = "\n\n".join(f"[{m.role}]\n{m.content}" for m in convo)
    return f"{system}\n\n{body}".strip() if system else body


def build_argv(exe: str, prompt: str, model: str, help_text: str) -> list[str]:
    """The non-interactive command line, using only flags this CLI's `--help`
    lists. A CLI whose help cannot be read still gets the prompt."""
    flag = "--prompt" if "--prompt" in help_text else "-p"
    argv = [exe, flag, prompt]
    if model and "--model" in help_text:
        argv += ["--model", model]
    if "--output-format" in help_text:
        argv += ["--output-format", "text"]
    if "--approval-mode" in help_text and "plan" in help_text:
        # Plans only: the CLI answers without editing files or running anything.
        argv += ["--approval-mode", "plan"]
    return argv


def probe_help(exe: str, env: dict[str, str] | None = None, timeout: float = 15.0) -> str:
    """What `gemini --help` lists. Empty when it cannot be read (the CLI then
    runs with its first-release flags only)."""
    try:
        r = subprocess.run(
            [exe, "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            env=env if env is not None else child_env(exe),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return f"{r.stdout or ''}\n{r.stderr or ''}"


def _stderr_tail(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return " | ".join(lines[-3:])[-400:]


class GeminiPlanProvider:
    """Plans with the user's Google plan through their own Gemini CLI."""

    supports_images = False
    supports_audio_in = False
    coordinate_space = "norm1000"  # the Gemini models the CLI runs point on a 0-1000 grid

    def __init__(
        self,
        model: str = "",
        *,
        gemini_bin: str | None = None,
        workdir: str | None = None,
        help_text: str | None = None,
        turn_timeout_s: float = TURN_TIMEOUT_S,
    ):
        self.model = "" if model in ("", "default") else model
        self.name = f"gemini-plan:{self.model or 'default'}"
        self.gemini_bin = gemini_bin
        self.workdir = workdir
        self._help = help_text
        self.turn_timeout_s = turn_timeout_s
        self.timing = StreamTiming()

    def _exe(self) -> str:
        if not self.gemini_bin:
            raise ProviderError(INSTALL_HINT)
        return self.gemini_bin

    def _flags(self, exe: str, prompt: str) -> list[str]:
        if self._help is None:
            self._help = probe_help(exe, env=child_env(exe))
        return build_argv(exe, prompt, self.model, self._help)

    async def warm(self) -> None:
        """Probe `gemini --help` now (no prompt, nothing sent), so the first
        request does not wait for it. A failure changes nothing: the first
        request reports it as before."""
        exe = self._exe()
        if self._help is None:
            self._help = await asyncio.to_thread(probe_help, exe, child_env(exe))

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        self.timing = StreamTiming()
        exe = self._exe()
        prompt = build_prompt(messages)
        if not prompt:
            raise ProviderError("nothing to ask the Gemini CLI")
        workdir = self.workdir or str(Path.home())
        if self.workdir:
            Path(workdir).mkdir(mode=0o700, parents=True, exist_ok=True)
        argv = await asyncio.to_thread(self._flags, exe, prompt)
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=workdir,
                env=child_env(exe),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=32 * 1024 * 1024,
            )
        except OSError as exc:
            raise ProviderError(f"could not start the Gemini CLI ({exc.strerror or exc})") from exc
        assert proc.stdout and proc.stderr
        self.timing.mark_headers()
        err_task = asyncio.create_task(proc.stderr.read())
        yielded = False
        try:
            async with asyncio.timeout(self.turn_timeout_s):
                while line := await proc.stdout.readline():
                    text = line.decode("utf-8", "replace")
                    if text.strip():
                        self.timing.mark_token()
                        yielded = True
                        yield text if text.endswith("\n") else text + "\n"
                await proc.wait()
                stderr = (await err_task).decode("utf-8", "replace")
        except TimeoutError as exc:
            raise ProviderError(f"the Gemini CLI took longer than {self.turn_timeout_s:.0f} s") from exc
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except OSError:
                    pass
            self.timing.mark_done()
            if not err_task.done():
                err_task.cancel()
        if proc.returncode != 0 and not yielded:
            detail = redact_provider_text(_stderr_tail(stderr))
            hint = SIGN_IN_HINT if any(w in stderr.lower() for w in ("login", "sign in", "auth")) else ""
            raise ProviderError(
                f"the Gemini CLI exited with code {proc.returncode}"
                + (f": {detail}" if detail else "")
                + (f". {hint}" if hint else "")
            )


def create(model: str, config: Any) -> GeminiPlanProvider:
    data_dir = Path(getattr(config, "data_dir", "") or Path.home() / ".skyfall").expanduser()
    return GeminiPlanProvider(
        model,
        gemini_bin=find_gemini(config),
        workdir=str(data_dir / "gemini-plan-workdir"),
    )
