# 0019 · Deploy drafts and worker containment

Status: accepted for the build, as drafts. Deploying is a separate, manual step. Consistent with the architecture's section 2, D1, D8 and D9, and platform ADRs 005, 007 and 008.

## Decisions

- **Socket activation.** A systemd socket unit creates `app.sock` with owner `field-durable-approval-gate`, group `www-data` and mode 0660, and the service takes it over (`--socket-activation`). Trusted provisioning (`tmpfiles.d`, re-run by `ExecStartPre=+` after systemd recreates the runtime directory) sets that directory's group to `www-data`, so nginx can reach the socket without the service ever joining `www-data`. The socket unit runs the same `tmpfiles` step before it creates the socket, so the directory is right even on the first start before a reboot. This matches field-kit's deploy templates.
- **Worker containment under `Delegate=yes`** ("Beyond the ADRs" item 1).
  - The coordinator moves itself into a `coordinator` leaf, enables the `memory` and `pids` controllers, and places each worker in its own `w-<instance>` leaf with `memory.max` and `pids.max` before the worker receives its start line.
  - Each worker's `oom_score_adj` is raised above the coordinator's, so an OOM kill prefers a worker. The leaf is removed after the reap.
  - Without a delegated subtree (development, CI), or where the `memory` or `pids` controller isn't delegated, or if setting up the leaves fails, containment reports itself unavailable and the service runs on. `/healthz` reports `containment: unavailable` without failing, and names no host path. It isn't a signalling path, so D5 is unaffected. This is a preference, not a guarantee of which process the kernel kills.
- **The tick** is a oneshot that writes one message to `ctl.sock` (D8), under the same hardening, with only `ctl.sock`'s directory writable. The timer and the coordinator share one interval (`@TICK_INTERVAL_SECONDS@`, the coordinator's `--tick-interval`), and `/healthz` goes stale after two intervals without a tick.
- **nginx locations** go inside field-kit's field host server block, with no listener, no `default_server` and no shared `http`-level directive (ADR 007).
  - The seed sits outside `auth_request`.
  - The API and event stream go through `auth_request`, and nginx clears the authority's headers from client requests.
  - `X-Forwarded-For` carries nginx's `$remote_addr`.
  - The event stream is unbuffered.
  - Any other path under the API prefix gets a JSON 404 from nginx itself and wakes nothing.
  - Static files are served as they are: the console uses hash routes, so a missing file is a real 404 (the proof screen relies on that), never the console's HTML.
  - field-kit's server template carries its own copy of these locations. At deployment exactly one copy is used, and the two must agree; the preflight checks that.
- **Values still to be measured stay placeholders** (`@NAME@`) until there are measurements (ADR 0014): memory, tasks, descriptors, the OOM preference, the watchdog interval and the tick interval.

## Checks that wait for the real host (the deployment preflight)

- `nginx -t` against a scratch copy of the server's whole config tree (field-kit `nginx-scratch-test.sh`). A local check never counts.
- `systemd-analyze verify` on the pinned systemd. It's a Linux-only test here, skipped on other systems.
- After an nginx reload: the group and mode of `app.sock` and of `/run/field-health/nginx.sock`.
- The effective cgroup leaves, limits and OOM scores. The service can `connect()` to `/run/field-health/nginx.sock` under `ProtectSystem=strict`, with no `EROFS`.
