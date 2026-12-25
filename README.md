# Ornith-Agent

Run Ornith 1.5 9B locally on Windows with Ollama, Codex CLI, Claude Code, and Hermes Desktop. This repository contains setup scripts and client profiles. The model and clients come from their respective publishers.

## Start on Windows

Use Windows PowerShell 5.1 and a running [Ollama](https://ollama.com/download/windows) server at `127.0.0.1:11434`. Install the clients you intend to use and make their commands available on PATH. The reference machine used Ollama 0.40.26, Codex CLI 0.180.0 and Claude Code 2.1.217.

From the repository directory, download the [9B model](https://ollama.com/library/ornith-1.5) once and run setup.

```powershell
ollama pull ornith-1.5:9b
.\Ornith.ps1 Check
.\Ornith.ps1 Setup
```

Check reports availability, verifies existing aliases and displays the active context when a model is loaded. Setup creates missing aliases using the same downloaded weights and seeds missing Codex files under `%LOCALAPPDATA%\Ornith\Codex`. Existing files are preserved. If an alias conflicts, setup stops before creating either model. Run setup once at a time.

From your project folder, use the full path to either launcher. The current directory stays your working directory.

```powershell
& "C:\path\to\Ornith-Agent\ornith-codex.cmd"
& "C:\path\to\Ornith-Agent\ornith-claude.cmd"
```

Codex uses a dedicated home, a short model catalog and a workspace-write sandbox. Apps, plugins, hooks and memories are disabled in the supplied profile. Claude Code uses bare mode, a separate config directory and six tools. Start a fresh session with a short prompt. Use `ollama ps` to verify the active model and context.

### Hermes Desktop

For a fresh [Hermes Desktop](https://hermesagent.com/) installation, close Hermes and run `.\Ornith.ps1 ConfigureHermes` from the repository after setup. This creates `%LOCALAPPDATA%\hermes\config.yaml` only if absent. For an existing installation, review [the template](profiles/config.yaml) and merge the model settings manually. Start Hermes Agent and check the selected model in a new chat. The bundled CLI also supports `hermes chat -q "Reply with OK"`.

## Profiles and limits

| Client | Alias | Context |
|---|---|---:|
| Codex and Claude Code | `ornith-local:9b` | 16,384 |
| Hermes Desktop | `ornith-hermes:9b` | 65,536 |

Both use eight CPU threads, a batch size of 256, automatic GPU placement, temperature 0.6, top-k 20, top-p 0.95, min-p 0 and repeat penalty 1.0. The tested Hermes build requires at least 64,000 tokens. Run one client at a time to reduce model reloads. Setup leaves the shared Ollama server settings alone.

The 16K profile is a compromise for 6 GB GPUs. Ollama recommends [64K or more for Codex](https://docs.ollama.com/integrations/codex). Long sessions can stall or lose instructions. Codex has also denied file reads on Windows. Hermes gateway replies were verified through the CLI. Desktop chat remains open for verification.

See the [master roadmap](docs/ROADMAP.md), [hardware measurements](BENCHMARKS.md), [open issues](https://github.com/vixttha/Ornith-Agent/issues) and [contribution guide](CONTRIBUTING.md).

## License

Ornith-Agent is source-available under the [PolyForm Strict License 1.0.0](LICENSE) (`PolyForm-Strict-1.0.0`).
