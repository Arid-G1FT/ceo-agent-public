# AGENTS.md — CEO Agent contribution guidance

## Workspace boundaries
- Work only in the current checkout and explicitly authorized task workspaces. Never read or modify unrelated account configuration, credentials, private conversations or external project directories.
- Write shared artifacts with a single responsible writer; keep changes narrowly scoped.

## Testing and evidence
- Prefer an executable regression before the repair. Do not delete assertions or loosen expected results to obtain a pass.
- If a test cannot run, record the actual reason. Never report skipped or unexecuted checks as passed.
- Explain automated results as automated checks, not independent human acceptance. Use synthetic fixtures in public tests; protect any real evidence outside the repository.

## Safety
- Bind the default local service to loopback only. Do not authorize payments, external communications, production deployment, credential changes or destructive changes on behalf of users without their applicable authorization.
- Do not print OAuth tokens, API keys, cookies or private data. Keep live-provider experiments off by default, with explicit scope, request limits and budget controls.
- Reserve budget before actual model calls and reconcile actual usage afterwards. Use offline fixtures whenever suitable.

## Handoff
- Document current work, verified checks, unresolved issues, relevant revision, and next verification command. Keep private execution records and machine-specific paths out of public commits.
