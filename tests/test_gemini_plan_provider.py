"""`gemini-plan:` provider: the user's own Gemini CLI in non-interactive mode.

Never runs the real Gemini CLI or a model. Tests use a small fake CLI (a
Python script behind a shebang on POSIX, behind a `.cmd` shim on Windows).
"""

import asyncio
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from skyfall.config import Config
from skyfall.providers import gemini_plan, get_provider
from skyfall.providers.base import Frame, Message, ProviderError

HELP = "--prompt <text>  the prompt\n--model <name>  the model\n--output-format <fmt>\n--approval-mode <mode>  default, auto_edit, plan\n"

FAKE = r'''
import json, os, sys
args = sys.argv[1:]
if "--help" in args:
    print(json.dumps({"help": """__HELP__"""}))
    sys.exit(0)
if "--version" in args:
    print("0.0.0-fake")
    sys.exit(0)
mode = "__MODE__"
if mode == "fail":
    sys.stderr.write("Please log in: run gemini and choose Login with Google\n")
    sys.exit(1)
if mode == "echo":
    print(json.dumps({"argv": args, "key": os.environ.get("OPENAI_API_KEY")}))
    sys.exit(0)
print("done " + json.dumps("gemini ok"))
print("")
sys.exit(0)
'''

MSGS = [Message("system", "SYSTEM PROMPT"), Message("user", "Task: type hello")]


def make_cli(folder: Path, mode: str = "lines") -> str:
    """A fake `gemini` that reports its arguments or prints command lines."""
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "fake_gemini.py"
    script.write_text(FAKE.replace("__HELP__", HELP).replace("__MODE__", mode), encoding="utf-8")
    if sys.platform == "win32":
        shim = folder / "gemini.cmd"
        shim.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        return str(shim)
    exe = folder / "gemini"
    exe.write_text(f"#!{sys.executable}\n" + script.read_text(encoding="utf-8"), encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return str(exe)


def collect(provider, messages=MSGS, images=()):
    async def go():
        return "".join([c async for c in provider.stream(messages, images=images)])

    return asyncio.run(go())


def test_build_prompt_puts_the_system_prompt_first():
    prompt = gemini_plan.build_prompt([Message("system", "RULES"), *MSGS[1:]])
    assert prompt.startswith("RULES\n\n")
    assert "Task: type hello" in prompt
    both = gemini_plan.build_prompt([*MSGS[:1], Message("user", "one"), Message("assistant", "two")])
    assert "[user]\none" in both and "[assistant]\ntwo" in both


def test_build_argv_uses_only_flags_the_cli_lists():
    args = gemini_plan.build_argv("gemini", "PROMPT", "gemini-3-pro", HELP)
    assert args == [
        "gemini",
        "--prompt",
        "PROMPT",
        "--model",
        "gemini-3-pro",
        "--output-format",
        "text",
        "--approval-mode",
        "plan",
    ]
    # An older CLI whose help lists none of them still gets the prompt.
    assert gemini_plan.build_argv("gemini", "PROMPT", "m", "") == ["gemini", "-p", "PROMPT"]
    # No plan approval mode in this CLI: none is invented.
    older = "--prompt <text>\n--model <name>\n"
    assert gemini_plan.build_argv("gemini", "P", "m", older) == ["gemini", "--prompt", "P", "--model", "m"]


def test_a_missing_cli_raises_the_install_hint():
    p = gemini_plan.GeminiPlanProvider("", gemini_bin=None)
    with pytest.raises(ProviderError, match="gemini"):
        collect(p)


def test_stream_reads_the_cli_lines_and_trims_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-for-gemini-0000")
    cli = make_cli(tmp_path / "bin", "lines")
    p = gemini_plan.GeminiPlanProvider("gemini-3-pro", gemini_bin=cli, workdir=str(tmp_path / "work"))
    out = collect(p)
    assert out.splitlines() == ['done "gemini ok"']
    # The prompt goes through the CLI's own flags (echo mode shows the argv).
    echo = gemini_plan.GeminiPlanProvider("", gemini_bin=make_cli(tmp_path / "echo", "echo"), help_text=HELP)
    import json

    seen = json.loads(collect(echo).strip().splitlines()[0])
    assert "--prompt" in seen["argv"] and "SYSTEM PROMPT" in seen["argv"][seen["argv"].index("--prompt") + 1]
    assert seen["key"] is None  # no API key reaches the CLI


def test_frames_are_not_sent_and_say_so(tmp_path):
    p = gemini_plan.GeminiPlanProvider("", gemini_bin=make_cli(tmp_path / "bin", "lines"), help_text=HELP)
    assert p.supports_images is False
    out = collect(p, images=[Frame(b"\xff\xd8jpeg", 64, 40, 0.0)])
    assert out.strip() == 'done "gemini ok"'


def test_an_unauthenticated_cli_points_to_sign_in(tmp_path):
    p = gemini_plan.GeminiPlanProvider("", gemini_bin=make_cli(tmp_path / "bin", "fail"), help_text=HELP)
    with pytest.raises(ProviderError, match="Login with Google"):
        collect(p)


def test_find_gemini_finds_a_trusted_cli_only(tmp_path, monkeypatch):
    if sys.platform == "win32":
        private = Path(os.environ["LOCALAPPDATA"]) / f"skyfall-gemini-test-{os.getpid()}"
        private.mkdir(parents=True, exist_ok=True)
        try:
            cli = make_cli(private)
            assert gemini_plan.find_gemini(None, env={"PATH": str(private)}, home=tmp_path / "nobody") == cli
            assert gemini_plan.find_gemini(SimpleNamespace(gemini_bin=cli), env={}, home=tmp_path) == cli
            assert gemini_plan.find_gemini(SimpleNamespace(gemini_bin="gemini"), env={}, home=tmp_path) is None
            # pytest's tmp_path lives in %TEMP%, which Users may write: refused.
            assert gemini_plan.find_gemini(None, env={"PATH": str(tmp_path)}, home=tmp_path / "x") is None
        finally:
            for f in private.glob("*"):
                f.unlink(missing_ok=True)
            private.rmdir()
        return
    home = tmp_path / "home"
    in_home = make_cli(home / ".local/bin")
    monkeypatch.setattr(gemini_plan._cli_trust, "_candidate_dirs", lambda h: [str(h / ".local/bin")])
    assert gemini_plan.find_gemini(None, env={"PATH": "/usr/bin:/bin"}, home=home) == in_home
    assert gemini_plan.find_gemini(None, env={"PATH": "/usr/bin:/bin"}, home=tmp_path / "nobody") is None
    assert gemini_plan.find_gemini(SimpleNamespace(gemini_bin=in_home), env={}, home=home) == in_home
    assert gemini_plan.find_gemini(SimpleNamespace(gemini_bin="gemini"), env={}, home=home) is None


def test_get_provider_returns_the_gemini_plan_provider(tmp_path):
    cfg = Config(provider="gemini-plan:", gemini_bin=make_cli(tmp_path / "bin"))
    p = get_provider("gemini-plan:", cfg)
    assert isinstance(p, gemini_plan.GeminiPlanProvider)
    assert p.name == "gemini-plan:default"
    named = get_provider("gemini-cli:gemini-3-pro", cfg)
    assert named.name == "gemini-plan:gemini-3-pro"


def test_gemini_plan_needs_no_api_key_and_no_model(tmp_path):
    from skyfall.cli import _key_vendor

    assert _key_vendor("gemini-plan:") is None and _key_vendor("gemini-cli:gemini-3-pro") is None
    p = get_provider("gemini-plan:", Config(gemini_bin=str(tmp_path / "missing")))
    assert p.name == "gemini-plan:default" and p.supports_images is False
    with pytest.raises(ProviderError, match="npm install -g @google/gemini-cli"):
        collect(p)


def test_doctor_reports_the_gemini_cli_without_tokens(tmp_path):
    from skyfall.cli import gemini_plan_check

    cli = make_cli(tmp_path / "bin")
    line, fix = gemini_plan_check(Config(provider="fake:demo"), find=lambda cfg: None)
    assert "Gemini CLI not found" in line and fix is None
    line, fix = gemini_plan_check(Config(provider="gemini-plan:"), find=lambda cfg: None)
    assert "Gemini CLI not found" in line and "npm install -g @google/gemini-cli" in fix
    line, fix = gemini_plan_check(Config(provider="gemini-plan:"), find=lambda cfg: cli)
    assert cli in line and "selected" in line and "Login with Google" in fix
    line, fix = gemini_plan_check(Config(provider="fake:demo"), find=lambda cfg: cli)
    assert cli in line and fix is None
