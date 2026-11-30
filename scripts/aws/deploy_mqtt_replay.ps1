$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$patchPath = Join-Path $env:TEMP 'smiot-mqtt-replay.patch'
$parametersPath = Join-Path $env:TEMP 'smiot-mqtt-replay-ssm.json'
try {
    git -C $root diff --output=$patchPath -- service/mqtt.py service/auth.py
    if ($LASTEXITCODE -ne 0) { throw 'Could not build application patch' }
    $patch64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($patchPath))
    $agent64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes((Join-Path $root 'agent\telemetry_reconcile.py')))
    $commands = @(
        'set -e',
        'backup=/var/backups/smiot-mqtt-replay-$(date -u +%Y%m%dT%H%M%SZ)',
        'install -d -m 700 "$backup"',
        'cp -p /opt/smiot/service/mqtt.py "$backup/mqtt.py"',
        'cp -p /opt/smiot/service/auth.py "$backup/auth.py"',
        'cp -p /etc/mosquitto/conf.d/smiot.conf "$backup/smiot.conf"',
        'trap ''rc=$?; if [ "$rc" -ne 0 ]; then cp -p "$backup/mqtt.py" /opt/smiot/service/mqtt.py; cp -p "$backup/auth.py" /opt/smiot/service/auth.py; cp -p "$backup/smiot.conf" /etc/mosquitto/conf.d/smiot.conf; rm -f /opt/smiot/agent/telemetry_reconcile.py; systemctl restart mosquitto; systemctl restart smiot; fi'' EXIT',
        '/opt/smiot/.venv/bin/python -c ''from pathlib import Path; [p.write_bytes(p.read_bytes().replace(bytes([13,10]), bytes([10]))) for p in (Path("/opt/smiot/service/mqtt.py"), Path("/opt/smiot/service/auth.py"))]''',
        "printf '%s' '$patch64' | base64 -d > /tmp/smiot-mqtt-replay.patch",
        'patch --ignore-whitespace --dry-run -p1 -d /opt/smiot < /tmp/smiot-mqtt-replay.patch',
        'patch --ignore-whitespace -p1 -d /opt/smiot < /tmp/smiot-mqtt-replay.patch',
        "printf '%s' '$agent64' | base64 -d > /opt/smiot/agent/telemetry_reconcile.py",
        'chmod 644 /opt/smiot/agent/telemetry_reconcile.py',
        'grep -q ''^autosave_interval 30$'' /etc/mosquitto/conf.d/smiot.conf || printf ''\nautosave_interval 30\n'' >> /etc/mosquitto/conf.d/smiot.conf',
        'grep -q ''^max_queued_messages 10000$'' /etc/mosquitto/conf.d/smiot.conf || printf ''max_queued_messages 10000\n'' >> /etc/mosquitto/conf.d/smiot.conf',
        '/opt/smiot/.venv/bin/python -m py_compile /opt/smiot/service/mqtt.py /opt/smiot/service/auth.py /opt/smiot/agent/telemetry_reconcile.py',
        'systemctl restart mosquitto',
        'systemctl restart smiot',
        'for i in $(seq 1 30); do if curl -fsS --max-time 2 http://127.0.0.1:8080/healthz >/dev/null; then break; fi; sleep 2; done',
        'curl -fsS --max-time 5 http://127.0.0.1:8080/healthz >/dev/null',
        'systemctl is-active smiot mosquitto',
        'echo "SMIOT_MQTT_REPLAY_DEPLOYED backup=$backup"'
    )
    @{ commands = $commands } | ConvertTo-Json -Compress -Depth 3 | Set-Content -LiteralPath $parametersPath -Encoding utf8
    $commandId = (aws ssm send-command --profile aws-moi --region ap-southeast-2 --instance-ids i-00bf2d3591d3ee0a2 --document-name AWS-RunShellScript --parameters "file://$parametersPath" --comment 'SMIOT MQTT durable replay deployment' --query Command.CommandId --output text).Trim()
    if ($LASTEXITCODE -ne 0 -or -not $commandId) { throw 'SSM command submission failed' }
    aws ssm wait command-executed --profile aws-moi --region ap-southeast-2 --command-id $commandId --instance-id i-00bf2d3591d3ee0a2
    $result = aws ssm get-command-invocation --profile aws-moi --region ap-southeast-2 --command-id $commandId --instance-id i-00bf2d3591d3ee0a2 --query '{Status:Status,Stdout:StandardOutputContent,Stderr:StandardErrorContent}' --output json | ConvertFrom-Json
    $result | ConvertTo-Json -Depth 3
    if ($result.Status -ne 'Success') { throw 'SSM deployment failed; rollback trap was triggered' }
} finally {
    Remove-Item -LiteralPath $patchPath, $parametersPath -ErrorAction SilentlyContinue
}
