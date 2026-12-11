# Codex Ollama lane

Local help for live Codex chats. The shared runner is the largest installed Ollama model, `llama3.3:70b-32k`.

Bandwidth on this lane is 80/20:

- **80% local.** Repetitive checks and audits. The model writes notes. It does not post, push, delete, pay, or approve.
- **20% Codex.** Owner decisions and anything blocked, held, awaiting Edgar, or awaiting approval. After each local job the lane stays idle long enough that local compute is 80% of the cycle and Codex keeps the runner for the other 20%.

The context dump is rebuilt from today's Codex session files and the open master-task rows. Raw dumps stay in `data/` and are not committed.

```sh
./Codex\ Ollama\ Lane.command
```

Or:

```sh
python3 lane.py serve
python3 lane.py run
```

The page is http://127.0.0.1:18771
