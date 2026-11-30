# SMIOT local recovery on one EC2

## Processes

`smiot.service` serves NiceGUI/API. `smiot-ingestor.service` owns the durable MQTT session, canonical telemetry/ACK writes, simulated source publisher, detector heartbeat and telemetry watchdog. The web process uses a separate MQTT client for current display/command state and does not duplicate canonical writes when `SMIOT_MQTT_INGEST_OWNER=worker`.

`smiot-supervisor.service` remains alive if the app exits. It checks every 15 seconds, requires two consecutive failures, creates an incident and calls the existing guarded W3 recovery only when app unit is inactive/failed, MongoDB and MQTT are reachable, no maintenance/deploy flag exists and the global cooldown permits. One attempt is recorded per incident before execution. The guard additionally controls crash limits, available RAM, disk/inodes, dependencies, audit snapshots and maintenance. A running but unhealthy app is reported for investigation rather than killed.

The supervisor journals events to `/var/lib/smiot/supervisor/outbox` atomically before MongoDB writes. After MongoDB returns, events replay in order using idempotent event IDs. `operational_incidents`, `action_ledger`, `local_monitor_events` and `supervisor_state` hold the resulting records.

## Detection and verification

| Case | Local source | Automatic action / closure |
|---|---|---|
| W1 safety trip | Existing PLC MQTT event and local metric | Existing simulated PLC safety/ACK handler. No inferred physical recovery. |
| W2 flatline | Independent telemetry watchdog and local gauge | Existing controlled profile recovery/verifier; requires new changing samples and matching CLEAR ACK. |
| W3 app down | Independent systemd + HTTP probe | Existing guarded app start; HTTP, dependencies and genuinely newer MongoDB sample required. |
| W4 false offline | Independent telemetry watchdog | Existing status reconciliation; no server restart. |
| W5 dependencies | Independent MongoDB ping and MQTT TCP | Opens incident; no unguarded database restart. TCP alone proves reachability, not message delivery. |
| W6 detector | Worker evaluation heartbeat gauge | Existing detector verification closes on actual evaluation. A heartbeat counter alone cannot close a case. |
| W7 soil | Existing evaluation on persisted readings + local gauge | Existing W7 diagnosis/virtual valve/profile guard. Approved physical irrigation is outside this simulator. |
| W8 VPD/EC | Existing stage-context review gauge | Advisory/HOLD and evidence; no inferred environmental actuation. |
| W9 no ACK | Existing timeout counter and persisted ACK handler | Matching command/farm ACK and device readback own verification. No blind resend. |
| W10 provider | Existing failure event counter | Existing HOLD/fallback; no assumption a timed-out provider has recovered. |

The supervisor fills missing device detections from recent local signals but never marks a device incident recovered merely because a counter disappeared or gauge became zero. Specialized verifiers remain authoritative. This migration does not claim ten new autonomous repair procedures.

## Install on the existing host

Upload the full integrated source including the backend MQTT ownership changes. Run `sudo bash /opt/smiot/deploy/local_recovery/install.sh`. This preserves the old environment and effective unit in `/var/backups/smiot/local-migration-*`, keeps secrets out of output, installs both units, assigns canonical ingestion to the worker, removes the old tracing launcher and disables known legacy remote monitoring services. The script refuses overlapping maintenance/deploy operations. It does not delete external cloud resources or historical incident records.

Inspect `systemctl status smiot smiot-ingestor smiot-supervisor` and `journalctl -u smiot-supervisor -u smiot-ingestor --since '5 minutes ago'`. Check `/healthz` and login; query the newest `telemetry.timestamp` and `supervisor_state` to prove the worker is current. Only then perform a controlled app failure with a maintenance plan and read the exact incident's timeline.

To stop intentional app maintenance triggering recovery, create `/etc/smiot/maintenance` before stopping the app and remove it after the app is healthy. This flag does not fabricate a recovered record. Root-only state and deployment files are not exposed through a public API.

All components share one machine. They survive app process failure, not EC2 host loss. Disk events allow DB-outage audit recovery but do not replace a backup. MQTT delivery still requires a connected producer, QoS/session/broker persistence and available disk. Missing source samples are recorded as missing, never invented.
