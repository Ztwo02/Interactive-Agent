# Security

## Private projects

The project profile (`IA_PLATFORM=1`) is designed for a controlled pilot. Start with test data and a dedicated database. A shared database admin, model host or compromised application process remains inside the trust boundary. Do not assume tenant isolation across unrelated organizations.

- Use a dedicated HTTPS origin in shared environments, restrict ingress to the trusted proxy and preserve the original host. Initialize the first administrator via the [deployment job](deploy/platform/README.md). Local interactive setup trusts the first user with access to the loopback port. Browser sessions use HttpOnly cookies and CSRF checks. Disable lost accounts promptly and rotate credentials.
- Use scoped database accounts, protected storage, network policy and verified TLS. SQL records, input files, model traces and backups may contain sensitive text. Treat even metadata-only Kafka events and operational audit records as private. Never publish live snapshots or test profiles.
- Restrict egress at the network boundary. In project mode Pi sends prompts and authorized excerpts to the configured private endpoint. Verify that downstream services operate privately too. Public repository fetching requires an isolated fetch service. Verify offline imports and treat documents, tool output and model responses as untrusted.
- Keep platform and target clusters separate. Supply short-lived read credentials to the declared readers only. Never mount write credentials into the model, API or Worker. Start with the executor disabled. Enable a dedicated executor only for approved test workloads, with scoped RBAC, admission policies and a separate review of the permitted operations. See [change controls](docs/changes.md).
- Review unknown delivery and execution outcomes before resuming. A stopped chat cannot undo a change already accepted by Kubernetes. Restore snapshots into a frozen, isolated environment and [reconcile before release](docs/recovery.md).

## Single-user edition

The default profile is for a single user. Anyone who can reach the local port from this computer can read or modify all chats and start model calls. Use a trusted machine.

- Keep the published port bound to `127.0.0.1`. The native server checks both the connection peer and the requested host. The local Compose API also accepts the Docker bridge gateway for its loopback-only port mapping. Keep `IA_DOCKER_LOOPBACK` disabled outside that local bridge deployment. Do not expose the local configuration through a network tunnel or a public load balancer.
- For remote use, restrict access to the backend, require TLS and authenticate users at a trusted reverse proxy. Set a unique high-entropy `IA_ACCESS_TOKEN` on the API and the proxy. After authentication, the proxy must overwrite the upstream `Authorization` header with `Bearer <token>` for all API requests including the event stream, and preserve the original Host. Direct API clients can supply that header themselves. When a token is set, even local requests require it. The browser has no token input or credential store.
- Keep `.env`, database backups and cluster credentials private. Provider keys belong only in server-side processes.
- Conversations and event payloads are stored in plaintext. Kafka export is opt-in and includes response text. Restrict access to databases, backups and brokers. Use an isolated deployment per trust boundary.
- The optional run inspector exposes workload names, runtime IDs, aggregate Redis counters and Kafka partition bounds to workspace users. Mount only a dedicated Pod inventory directory, read-only. Keep cluster credentials and the Docker socket outside the application.
- Only configure endpoints, CLI binaries and container images you trust. Pi sends current input and recent history to the selected provider. Local tool execution is disabled by design.
- After a worker outage, verify that the previous process has stopped before resuming a paused queue. Never resubmit a message with an uncertain result without checking its outcome.

## Reporting a vulnerability

Use GitHub private vulnerability reporting if enabled. Otherwise open a minimal issue asking a maintainer for a private contact channel. Do not post exploit details, prompts, tokens, logs with credentials or private data in public issues.
