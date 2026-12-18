# Deploy drafts

**Drafts only.** Nothing here is installed anywhere, and nothing is live. Deploying is a separate, manual step: the nginx configuration is tested on the server against a scratch copy (field-kit's `nginx-scratch-test.sh`; a local `nginx -t` never counts), the deploy follows the portfolio site's cutover, and shared configuration is agreed then.

| File | What it is |
|---|---|
| `field-durable-approval-gate.socket` | systemd creates `app.sock` (owner the service, group `www-data`, mode 0660) and passes it in |
| `field-durable-approval-gate.service.in` | the coordinator: `Type=notify`, watchdog, `Delegate=yes` for per-worker cgroup leaves, `KillMode=control-group`, the ADR 005 hardening, `ReadWritePaths` including `/run/field-health` (N-02) |
| `field-durable-approval-gate-tick.service` | the oneshot that sends one tick to `ctl.sock` (D8), under the same hardening |
| `field-durable-approval-gate-tick.timer.in` | its schedule |
| `tmpfiles.d/field-durable-approval-gate.conf` | runtime, health and state directories, with the runtime directory's group set to `www-data` for nginx |
| `sysusers.d/field-durable-approval-gate.conf` | the service's own user and group, and its `field-health` membership |
| `nginx/durable-approval-gate.conf` | project 7's locations inside the field host's server block |

`@NAME@` placeholders are values still to be measured (ADR 0014), filled in at deployment from measurements: memory, tasks, descriptors, OOM preference, watchdog and tick interval. Until then they are **to be measured**.

Checks that need the real host are listed in ADR 0019 and wait for the deployment preflight: `systemd-analyze verify` on the pinned systemd, the socket's group and mode after an nginx reload (N-02), and the effective cgroup and OOM settings.
