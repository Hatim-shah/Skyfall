<p align="center">
  <img src="clients/linux/packaging/skyfall.svg" width="160" height="160" alt="Skyfall blue cloud and cursor">
</p>
<h1 align="center">Skyfall</h1>

Skyfall lets you control your computer by voice or text. On macOS, hold **Control + Space** and say “next tab” or “scroll down”. Skyfall handles simple commands locally and uses your chosen model for tasks that need screen context.

## Windows preview

Launch **Skyfall** from Start. Type **open Chrome** and press Enter, or press **Ctrl + Space** to dictate. Local app launches work without a key.

**Use a subscription instead of an API key.** Open Settings (the gear):

- **Connect ChatGPT** signs in with the Codex CLI you already have (`codex login`: ChatGPT Plus, Pro or Business). Set Planner model to `chatgpt:` and leave the key empty. Plans with the full screen context.
- **Connect Gemini** opens the Gemini CLI sign-in (`gemini`: Google AI Pro, Ultra or free). Set Planner model to `gemini-plan:` and leave the key empty. Text only: screenshots are not sent.

Skyfall runs that CLI locked down, on a trimmed environment without your API keys, and never reads its credentials. `skyfall doctor` shows each CLI's path and sign-in state. [Windows setup and controls](clients/windows/README.md)

## macOS quick start

You’ll need an Apple silicon Mac running macOS 14 or later, the Xcode Command Line Tools (`xcode-select --install`), and Python 3.11+ or [uv](https://docs.astral.sh/uv/). Windows and Linux clients are in preview.

From the project folder, run

```bash
make app
open app/build/Skyfall.app
```

Choose **Demo** during setup to try a scripted dry run without an API key or network connection. To try it from the terminal, run `make demo`. For setup problems, run `make doctor`.

## Using Skyfall on macOS

- **Dry-run** previews actions without clicking or typing.
- **Guide** points out what to do while you perform the steps.
- **Background** is the app default. Skyfall acts in an app while your pointer stays free.
- **Drive** controls your mouse and keyboard after you enable it in Settings.

**Press Esc twice within one second to stop Skyfall.** The CLI defaults to a dry run unless you enable live actions with `--live`.

## Privacy

Cloud models can receive screenshots, app text, and spoken requests. Private mode limits screen capture to one app. Review [what each provider receives](GUIDE.md#what-leaves-your-computer) before connecting a model.

### Voice that stays on your Mac

[Set up a local Whisper server](GUIDE.md#voice-that-stays-on-your-mac), then enable **Settings → Voice → Voice stays on this Mac**. Your audio stays local. The transcript still goes to your chosen model.

## Documentation

- [User guide](GUIDE.md) · [Model setup](GUIDE.md#use-any-model) · [Command line](GUIDE.md#command-line) · [MCP](GUIDE.md#use-it-from-other-agents-mcp)
- [Troubleshooting](GUIDE.md#faq) · [Safety](GUIDE.md#safety) · [Security reports](SECURITY.md)
- [Contributing](CONTRIBUTING.md) · [Benchmarks](BENCHMARKS.md)

## License

MIT. See [LICENSE](LICENSE).

The optional pointer lane talks to [Dexter-1 0.8B](https://huggingface.co/SteelmanLabs/Dexter-1-0.8B) by Steelman Labs, whose model and [server code](https://github.com/Steelman-Labs/dexter) are licensed under Apache 2.0. Neither is bundled; you run the server yourself.
