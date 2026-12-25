# Interactive Agent

A self-hosted chat workspace with in-flight steering, editable follow-up queues and a replayable event log. The browser UI is in Chinese. Each input has a unique Run ID, even when several inputs share the same execution process.

[中文说明](../README.md) · [Architecture and HTTP API](architecture.md) · [Pi](pi.md) · [Deployment](../deploy/README.md)

![The chat workspace showing a steering message, two queued tasks and their execution details](workspace.png)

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

Visit [localhost](http://127.0.0.1:8000). The offline demo uses scripted responses, an embedded worker and SQLite. Send a prompt, then use **引导** to steer the active worker or **排队** to queue a separate task. **运行记录** opens the event log.

For provider calls, copy `.env.example` to `.env` and set `DASHSCOPE_API_KEY` and `IA_MODEL`. Keep credentials on the server.

- `IA_MODE=pi` uses Pi RPC. Install Pi with `npm install -g @earendil-works/pi-coding-agent@1.10.0`. The UI maps now to `steer` and next to `follow_up`. Steering takes effect at a Pi processing boundary.
- `IA_MODE=bailian` uses the Claude Agent SDK with a compatible Messages endpoint. Its native priority semantics can differ from Pi.

Use `python -m pip install -r requirements-dev.txt` and `python -m pytest -q` for the test suite. See [security](../SECURITY.md) before deploying. This is a single-user service, with local tools disabled. It stores plain conversation data and does not implement billing or multi-tenant access control.

The original source is licensed under [Apache-2.0](../LICENSE).
