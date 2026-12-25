# Security

This release is intended for a single trusted user. All clients sharing the access token can read or modify all chats. Do not expose the default local configuration to the public internet.

- Bind to loopback for local use. Set a unique, high-entropy `IA_ACCESS_TOKEN` for network use, restrict ingress and terminate TLS at a trusted reverse proxy. Forward the original Host header. Never reuse a model API key as the access token.
- Keep `.env`, database backups and cluster credentials private. The browser uses session storage for the workspace token. The provider key is only used by server-side processes.
- Conversations and event payloads are stored in plaintext. Kafka export is opt-in and includes response text. Restrict access to databases, backups and brokers. Use an isolated deployment per trust boundary.
- The optional run inspector exposes workload names, runtime IDs, aggregate Redis counters and Kafka partition bounds to workspace users. Mount only a dedicated Pod inventory directory, read-only. Keep cluster credentials and the Docker socket outside the application.
- Only configure endpoints, CLI binaries and container images you trust. Both online engines send current input and recent history to the selected provider. Local tool execution is disabled by design.
- After a worker outage, verify that the previous process has stopped before resuming a paused queue. Never resubmit a message with an uncertain result without checking its outcome.

## Reporting a vulnerability

Use GitHub private vulnerability reporting if enabled. Otherwise open a minimal issue asking a maintainer for a private contact channel. Do not post exploit details, prompts, tokens, logs with credentials or private data in public issues.
