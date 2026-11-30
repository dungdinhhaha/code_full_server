#!/usr/bin/env bash
# Run after uploading/reviewing the complete source checkout in /opt/smiot.
set -euo pipefail
[[ $(id -u) -eq 0 ]] || { echo 'Run as root'; exit 1; }
APP_ROOT="${SMIOT_APP_ROOT:-/opt/smiot}"
[[ "$APP_ROOT" = /opt/smiot ]] || { echo 'Expected /opt/smiot deployment'; exit 1; }
[[ -f /etc/smiot/app.env && -x "$APP_ROOT/.venv/bin/python" ]] || { echo 'Existing app/env missing'; exit 1; }
[[ -s /etc/smiot/ai.key ]] || { echo 'Existing /etc/smiot/ai.key missing or empty; refusing to replace the working investigation configuration'; exit 1; }
[[ ! -e /run/smiot-deploy.lock ]] || { echo 'Another deployment is in progress'; exit 1; }
[[ ! -e /etc/smiot/maintenance ]] || { echo 'Operator maintenance flag is present'; exit 1; }
umask 027
BACKUP_DIR="/var/backups/smiot/local-migration-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$BACKUP_DIR" /etc/systemd/system/smiot.service.d /var/lib/smiot/supervisor
cp -a /etc/smiot/app.env "$BACKUP_DIR/app.env"
cp -a /etc/smiot/ai.key "$BACKUP_DIR/ai.key"
for unit in smiot-ingestor smiot-supervisor; do
    if [[ -f "/etc/systemd/system/$unit.service" ]]; then
        cp -a "/etc/systemd/system/$unit.service" "$BACKUP_DIR/$unit.service"
    fi
done
systemctl cat smiot.service > "$BACKUP_DIR/smiot.service.effective"
systemctl is-enabled datadog-agent smiot-external-probe.timer > "$BACKUP_DIR/legacy-enabled.txt" 2>/dev/null || true
if [[ -d /etc/systemd/system/smiot.service.d ]]; then
    cp -a /etc/systemd/system/smiot.service.d "$BACKUP_DIR/smiot.service.d"
fi
if [[ -d /etc/systemd/system/wokwi-bridge.service.d ]]; then
    cp -a /etc/systemd/system/wokwi-bridge.service.d "$BACKUP_DIR/wokwi-bridge.service.d"
fi
touch /run/smiot-deploy.lock
finish() {
    status=$?
    if [[ $status -ne 0 ]]; then
        echo "Migration failed. Restoring environment and units from $BACKUP_DIR."
        systemctl stop smiot-supervisor.service smiot-ingestor.service || true
        cp -a "$BACKUP_DIR/app.env" /etc/smiot/app.env
        rm -f /etc/systemd/system/smiot.service.d/local-recovery.conf
        if [[ -d "$BACKUP_DIR/smiot.service.d" ]]; then
            cp -a "$BACKUP_DIR/smiot.service.d/." /etc/systemd/system/smiot.service.d/
        fi
        rm -f /etc/systemd/system/wokwi-bridge.service.d/local-transport.conf
        if [[ -d "$BACKUP_DIR/wokwi-bridge.service.d" ]]; then
            cp -a "$BACKUP_DIR/wokwi-bridge.service.d/." /etc/systemd/system/wokwi-bridge.service.d/
        fi
        for unit in smiot-ingestor smiot-supervisor; do
            if [[ -f "$BACKUP_DIR/$unit.service" ]]; then
                cp -a "$BACKUP_DIR/$unit.service" "/etc/systemd/system/$unit.service"
            else
                systemctl disable "$unit.service" || true
                rm -f "/etc/systemd/system/$unit.service"
            fi
        done
        systemctl daemon-reload
        systemctl start smiot.service || true
    fi
    rm -f /run/smiot-deploy.lock
    exit "$status"
}
trap finish EXIT

# Update only the migration settings. No secret is printed or put in a command argument.
"$APP_ROOT/.venv/bin/python" - <<'PY'
from pathlib import Path
path = Path('/etc/smiot/app.env')
settings = {
 'SMIOT_PROCESS_ROLE': 'app', 'SMIOT_MQTT_INGEST_OWNER': 'worker',
 'SMIOT_LOCAL_AUTO_RECOVERY': 'true',
 'SMIOT_AI_KEY_FILE': '/etc/smiot/ai.key',
 'DATADOG_METRICS_ENABLED': 'false', 'DATADOG_APM_ENABLED': 'false',
 'DATADOG_LLMOBS_ENABLED': 'false', 'DD_TRACE_ENABLED': 'false',
}
rows = []
for line in path.read_text().splitlines():
    name = line.removeprefix('export ').split('=', 1)[0].strip()
    if name not in settings and not name.startswith('DD_'):
        rows.append(line)
rows.extend(f'{key}={value}' for key, value in settings.items())
path.write_text('\n'.join(rows) + '\n')
PY
chown root:smiot /etc/smiot/app.env
chmod 640 /etc/smiot/app.env
install -m 0644 "$APP_ROOT/deploy/local_recovery/smiot-supervisor.service" /etc/systemd/system/
install -m 0644 "$APP_ROOT/deploy/local_recovery/smiot-ingestor.service" /etc/systemd/system/
cat > /etc/systemd/system/smiot.service.d/local-recovery.conf <<'EOF'
[Service]
Environment=SMIOT_PROCESS_ROLE=app
Environment=SMIOT_MQTT_INGEST_OWNER=worker
ExecStart=
ExecStart=/opt/smiot/.venv/bin/python /opt/smiot/main.py
# One recovery owner. Supervisor applies guards and attempt limits.
Restart=no
EOF
if systemctl cat wokwi-bridge.service >/dev/null 2>&1; then
    mkdir -p /etc/systemd/system/wokwi-bridge.service.d
    cat > /etc/systemd/system/wokwi-bridge.service.d/local-transport.conf <<'EOF'
[Service]
ExecStart=
ExecStart=/opt/smiot/.venv/bin/python /opt/smiot/scripts/wokwi_mqtt_bridge.py
EOF
fi

systemctl daemon-reload
# Stop app first: never let old and new canonical consumers race on one client ID.
systemctl stop smiot.service
systemctl enable smiot-ingestor.service smiot-supervisor.service
systemctl restart smiot-ingestor.service
systemctl start smiot.service
systemctl restart smiot-supervisor.service
if systemctl cat wokwi-bridge.service >/dev/null 2>&1; then
    systemctl restart wokwi-bridge.service
fi
# Actual startup and fresh ingestion must succeed before retiring old services.
"$APP_ROOT/.venv/bin/python" "$APP_ROOT/scripts/local_recovery/verify.py" --wait-seconds 150
for legacy in datadog-agent.service smiot-external-probe.timer smiot-external-probe.service; do
    if systemctl cat "$legacy" >/dev/null 2>&1; then
        systemctl disable --now "$legacy"
    fi
done
systemctl is-active --quiet smiot-ingestor.service smiot-supervisor.service smiot.service
test -s /etc/smiot/ai.key
cmp -s /etc/smiot/ai.key "$BACKUP_DIR/ai.key"
echo "Local recovery installed. Backup: $BACKUP_DIR"
echo 'AI diagnosis key preserved. Verify /healthz, login and a NEW MongoDB sample before fault injection.'
