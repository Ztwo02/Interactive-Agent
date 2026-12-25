<img src="../frontend/mark.svg" width="62" alt="">

# Interactive Agent

A self-hosted AI chat workspace with a Chinese interface. Ask a question, refine the result across turns, and find past conversations by title. Each response links to its worker, usage and event log.

[中文说明](../README.md) · [Architecture and HTTP API](architecture.md) · [Pi](pi.md) · [Run inspector](inspector.md) · [Deployment](../deploy/README.md)

![Interactive Agent chat workspace](workspace.png)

## Local setup

Use Python 3.12+ on Linux or macOS.

```sh
git clone https://github.com/Ztwo02/Interactive-Agent.git
cd Interactive-Agent
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Visit [localhost](http://127.0.0.1:8000). The offline demo uses scripted responses, an embedded worker and SQLite. Choose an example to fill the composer, edit it, then send. Use **运行记录 → 查看运行数据** to inspect the worker, SQL rows and optional Redis and Kafka data for that conversation. **返回对话** takes you back to your draft.

While the model is responding, the **···** menu offers two ways to add context and an option to queue another task. Enter queues a new task during a run. Ctrl or Command + Enter sends a `now` instruction to the active worker.

For provider calls, copy `.env.example` to `.env` and set `DASHSCOPE_API_KEY` and `IA_MODEL`. Keep credentials on the server.

- `IA_MODE=pi` uses Pi RPC. Install Pi with `npm install -g @earendil-works/pi-coding-agent@1.10.0`. The UI maps now to `steer` and next to `follow_up`. Steering takes effect at a Pi processing boundary.
- `IA_MODE=bailian` uses the Claude Agent SDK with a compatible Messages endpoint. Its native priority semantics can differ from Pi.

Use `python -m pip install -r requirements-dev.txt` and `python -m pytest -q` for the test suite. See [security](../SECURITY.md) before deploying. This is a single-user service, with local tools disabled. It stores plain conversation data and does not implement billing or multi-tenant access control.

The original source is licensed under [Apache-2.0](../LICENSE).
