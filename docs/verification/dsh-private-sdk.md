# DSH private SDK seat, personal Alpha

The shipped desktop host (0.2.2-rc.5) reports SDK runtime 0.0.1. A native
seat is a *separate process and private stdio*; a model, HTTP caller, and sibling
seat do not receive the management pipe. Each seat needs an empty home, empty
working directory and independent native event store; do not share a daily
Home. Credentials stay with the official configured provider. Runtime mode,
the actual request header, tool activity, configured/observed provider, original
prompt id, turn start/end and usage are different observations. A prompt ID,
working-directory lookup, no-op answer, process exit or display label is not
write authority. Missing/conflicting receipts must not trigger retries.

The disposable empty-tools probe uses the pinned installed Electron executable
and ASAR and a reviewed temporary overlay. Inputs contain no project files; its
one fixed prompt spends a real native request only if explicitly run. Only the
metadata receipt is returned. Historic Codex receipts, grants and authentication
are not converted. There is no public endpoint to register an execution driver.
The independent probe is not a project, claim, submission, review or release.

**Trust boundary:** process-private stdin/stdout and a pinned no-tools runtime
isolate model-proposed actions in a trusted single-user OS. They are not a
sandbox for hostile local programs with the user's full privileges. DSH needs
network access to the selected model API; deny model-controlled network/file/
shell tools, not the authorized provider RPC itself. Do not attest stronger
isolation, a remote account identity or a zero external cash bill from SDK events.

Offline tests use a synthetic child process and never make provider calls:
`python -m pytest tests/addendum/test_dsh_sdk_pipe.py`. Re-run the exact
launcher on real Windows before treating any change as a checked host adapter.

### Isolated operator composition (not an HTTP or model tool)
For each real role (lead, manager, worker, reviewer) the trusted operator service
creates fresh separate workspace, SDK home and event-store directories, and a pinned
overlay file made with `dsh_sdk_profile.closed_profile`. It passes the existing
official credential resolver's path and key-variable **name**, never a key. Set
the selected model and reasoning effort exactly from the approved host configuration.
Use the executable/archive hashes verified against the installed release.

```python
from services.control_plane.dsh_sdk_pipe import WindowsMinimalProbe
from services.control_plane.dsh_private_runtime import open_project_runtime
from services.control_plane.dsh_native_team import bind_unenrolled

# settings is installed-service-only, never from MCP, HTTP or a model.
# One dict per seat, in the approved role order:
# install=WindowsMinimalProbe(exe, exe_sha, asar_sha, overlay, overlay_sha, home),
# directory=work, store=events, env=approved_OS_only_environment,
# credential_home=official_credential_home, selected_model=config_entry,
# key_env=key_name_only, effort=config_effort, sdk_output_tokens=approved_output_limit.
runtime = open_project_runtime(project_id, settings)
try:
    seat_roles = dict(zip(runtime.sessions, role_names, strict=True))
    team = bind_unenrolled(db, pid=project_id, build=build, instance=instance,
        bank=runtime.bank, ordered_sessions=runtime.sessions, role_by_seat=seat_roles,
        brief_template=service_bound_brief)
    # Install 'team' in this private Kernel workbench only. Wait for genuine
    # combined owner intent, probe funding and later signed Kernel order dispatch.
finally:
    runtime.close()
```

Instantiation starts SDK processes, not a paid model turn. A locally proposed
UUID and an initialize receipt are not identity or model conformance. Before any
formal order, the separate owner+funding components must book the fixed zero-tool
probe for each immutable proposed seat; verification consumes the observed native
turn and exact per-step usage, never a model's bare "ready" assertion. An unknown,
disconnected or failed probe cannot be retried with the same authorization. Once
confirmed, routing, scope, roles, cost account, leases, independent acceptance and
checkout remain Kernel responsibilities. Both funding and the owner-workbench
component must be present for a complete run. This transport alone is not a
production release, an unrestricted filesystem interface, or a provider invoice.
