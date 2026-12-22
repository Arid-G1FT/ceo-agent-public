# Local Codex account checks

The Windows workbench uses a private stdio app-server started from the pinned `codex.exe`. The app-server runs with the Kernel's independent Codex profile and an empty working directory. Native threads retain their tool, filesystem, model, network, and ephemeral restrictions. Selecting this connection source should be visible to the operator before connecting.

## Connection and account status

`Desktop.account_status()` reports these results for the **independent profile**.

| Result | Interpretation |
| --- | --- |
| `CACHED_CHATGPT` | The installed CLI recognizes a cached ChatGPT login. |
| `NOT_SIGNED_IN` | The installed CLI explicitly reported no login. The operator can use the existing official browser sign-in. |
| `OTHER_AUTH` | The independent profile uses a different authentication method. Stop and display the status. |
| `UNAVAILABLE` | The status process failed, timed out, or returned an unrecognized response. Stop and display the connection problem. |

The workbench exposes `native.account` with `source: INDEPENDENT_PROFILE`, `host_reuse: HOST_LOGIN_UNSUPPORTED`, the last cache `status` (`UNCHECKED` before selection), and an optional fixed `failure` code. The connect response exposes the same fields under `account`. These fields describe authentication and channel state. Project authority continues to come from its own receipts.

The controller binds the private channel using `account/read` with `refreshToken: false`. The Kernel derives an in-memory comparison value from the reported user ID and, when supplied, the workspace ID. It uses the reported email for older replies that omit the user ID. A reply missing both user identifiers cannot bind. The value and account metadata stay out of logs, workbench responses, prompts, project receipts, and the database. Auth change notifications, a mismatched account or reported workspace, and a structured upstream authorization rejection stop the channel. The documented `workspaceRoutingReady` notification signals initial routing for the same authenticated owner. Reconnects within the same controller must match its prior binding. A new Kernel process requires a fresh connection. [Account response schema](https://github.com/openai/codex/blob/rust-v0.179.0-alpha.5/codex-rs/app-server-protocol/src/protocol/v2/account.rs), [app-server routing contract](https://github.com/openai/codex/blob/rust-v0.179.0-alpha.5/codex-rs/app-server/README.md).

The cache and channel checks establish local account state. A successful real turn establishes access to the selected model for that request. The local diagnostic distinguishes unavailable status and connection failures from a definite signed-out state. A terminal upstream `unauthorized` or HTTP 401 maps to `AUTH_REJECTED`, while a structured upstream connection or 5xx failure maps to `UPSTREAM_UNAVAILABLE`. Each outcome preserves the existing usage receipt and reservation handling. Raw CLI diagnostics and upstream error text stay private.

The first seat freezes the verified account and workspace pairing. Routing may finish before that point for the same user. Each native turn checks the account before booking its allowance, then checks channel validity with the same lock used for invalidation immediately before writing `turn/start`. An invalidated channel that never began writing emits `NOT_STARTED`, releases that exact reservation and records the cancellation. If any write began and its outcome is unknown, the reservation remains pending. The workbench publishes fixed problem codes under `native.turn_failure` and `board.execution.failure`.

## Desktop login reuse

On the tested `0.179.0-alpha.5.1` binary, the workbench reports `HOST_LOGIN_UNSUPPORTED` for isolated reuse of the desktop's already signed-in account. The operator can use the independent profile or connect it via the existing official sign-in. This source is deliberate and should never change in response to a failed probe.

- `CODEX_HOME` holds configuration and sessions as well as authentication. `CODEX_SQLITE_HOME` moves only SQLite-backed state. In published Codex source, the operating-system credential store also scopes its cache to the canonical `CODEX_HOME`. [Environment variables](https://learn.chatgpt.com/docs/config-file/environment-variables), [authentication](https://learn.chatgpt.com/docs/auth), [credential storage implementation](https://github.com/openai/codex/blob/main/codex-rs/login/src/auth/storage.rs).
- The installed CLI accepts `--ignore-user-config` for `exec`, where it skips `config.toml`. It rejects the flag in `app-server` and `login status`. With an empty synthetic working directory, app-server still tried to parse its home configuration despite CLI MCP, hook, and approval overrides. An `exec` migration would also replace the existing per-thread app-server controls and turn receipts. [Codex CLI reference](https://learn.chatgpt.com/docs/developer-commands?surface=cli).
- `app-server proxy` connects to the existing server control socket. The protocol includes stored thread and history operations. The token-based external login mode expects the integrating application to supply credentials. Neither gives the Kernel a documented auth-only desktop channel with independent worker state. [Codex app-server protocol](https://learn.chatgpt.com/docs/app-server).

The capability probe used a fresh synthetic profile and no model calls or sign-in. Before enabling reuse on a later version, establish an official auth-only broker or a documented isolation contract and verify that a fresh worker channel cannot load personal configuration, hooks, MCP, plugins, projects, or history. Verify model and permission readback, account continuity and error states on that channel, and real turn audit evidence. Keep the independent-profile path available for operators who select it.
