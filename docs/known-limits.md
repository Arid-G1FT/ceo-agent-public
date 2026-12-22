# Cloud control-plane limits

- Persistent storage needs isolated deployment-specific migration and recovery evidence. The public edition does not include live backups.
- Browser authorization is scoped to the configured HTTPS origin, one-time invitation, and explicit owner verification. A fresh service start invalidates ephemeral sessions.
- Host operations require the matching Scope and fencing. Unknown and pending states are not successes.
- Push-provider acknowledgement, actual handset delivery and owner read receipt are separate outcomes.
- Token accounting cannot replace provider cash invoices. Unknown cash remains unknown.
- L1 transport, synthetic native-contract tests and full L2 acceptance are distinct. Validate the intended runtime independently.

See [dashboard](dashboard.md), [public release](public-release.md) and [host matrix](v2-capability-matrix.md).
