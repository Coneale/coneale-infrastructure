#!/usr/bin/env bash
# Install only the reviewed, structured CLI executor on the existing Beeper VM.
# Invoked solely by the Telegram-approved Oracle maintenance executor.
set -Eeuo pipefail
umask 077

stage=$(realpath -- "${1:?Supply the reviewed release source directory}")
[[ $# == 3 && "${2:-}" == "--approved-task-id" ]] || { echo 'Invalid approved installer invocation.' >&2; exit 1; }
task_id=$3
[[ "$task_id" =~ ^task_[a-f0-9]{24}$ ]] || { echo 'Invalid approved task identifier.' >&2; exit 1; }
release=$(cat "$stage/RELEASE")
[[ "$release" =~ ^[0-9a-f]{40}$ && "$release" == "${CONEALE_APPROVED_RELEASE:-}" ]] || { echo 'Reviewed release mismatch.' >&2; exit 1; }
[[ "$task_id" == "${CONEALE_APPROVED_TASK_ID:-}" ]] || { echo 'Approved task mismatch.' >&2; exit 1; }
[[ "${CONEALE_APPROVED_ARCHIVE_SHA256:-}" =~ ^[0-9a-f]{64}$ ]] || { echo 'Approved source integrity metadata is unavailable.' >&2; exit 1; }

source_file="$stage/integrations/beeper/cli_executor.py"
[[ -f "$source_file" && ! -L "$source_file" ]] || { echo 'Reviewed Beeper executor source is missing or unsafe.' >&2; exit 1; }
source_sha=$(sha256sum -- "$source_file" | cut -d' ' -f1)
[[ "$source_sha" =~ ^[0-9a-f]{64}$ ]] || { echo 'Could not hash the reviewed Beeper executor.' >&2; exit 1; }

python3 - "$task_id" "$release" <<'PY'
import json, pathlib, sqlite3, sys
task_id, release = sys.argv[1:]
env = pathlib.Path('/etc/personal-ai/api.env').read_text().splitlines()
values = [line.partition('=')[2].strip().strip('"\'') for line in env if line.startswith('PAI_DB_PATH=')]
if len(values) != 1 or not values[0].startswith('/'):
    raise SystemExit('Could not identify the production control-plane database')
db = sqlite3.connect('file:' + values[0] + '?mode=ro', uri=True, timeout=5)
db.row_factory = sqlite3.Row
row = db.execute('SELECT target_node,operation,payload_json,required_scope,client_id,status,approved,requires_approval,claimed_at FROM tasks WHERE task_id=?', (task_id,)).fetchone()
expected = {'action': 'deploy_beeper_cli_executor', 'release': release}
if (not row or row['target_node'] != 'oracle' or row['operation'] != 'owner_maintenance'
    or json.loads(row['payload_json']) != expected or row['required_scope'] != 'deploy:execute'
    or row['status'] != 'running' or row['approved'] != 1 or row['requires_approval'] != 1
    or not row['claimed_at'] or row['client_id'].startswith('owner-approval-bridge-')):
    raise SystemExit('Exact Telegram-approved Beeper executor deployment is not current')
PY

[[ "$(cat "$stage/SOURCE_ARCHIVE_SHA256")" == "$CONEALE_APPROVED_ARCHIVE_SHA256" ]] || { echo 'Reviewed source archive manifest mismatch.' >&2; exit 1; }
archive=${CONEALE_APPROVED_ARCHIVE_PATH:-}
if [[ "$archive" == "$stage/release.tar" && ! -e "$archive" ]]; then archive="$stage/../release.tar"; fi
[[ -f "$archive" && ! -L "$archive" && $(stat -c '%u:%a' -- "$archive") == 0:600 ]] || { echo 'Reviewed source archive is unavailable or unsafe.' >&2; exit 1; }
[[ "$(sha256sum -- "$archive" | cut -d' ' -f1)" == "$CONEALE_APPROVED_ARCHIVE_SHA256" ]] || { echo 'Reviewed source archive checksum mismatch.' >&2; exit 1; }

key=/home/opc/.ssh/id_ed25519_beeper_admin
known_hosts=/home/opc/.ssh/known_hosts
[[ -r "$key" && ! -L "$key" && $(stat -c '%u:%a' "$key") == 1000:600 ]] || { echo 'Dedicated Beeper management identity is unavailable or unsafe.' >&2; exit 1; }
[[ -r "$known_hosts" && ! -L "$known_hosts" && $(stat -c '%u:%a' "$known_hosts") == 1000:600 ]] || { echo 'Beeper host-key database is unavailable or unsafe.' >&2; exit 1; }
fingerprint=$(ssh-keygen -lf "$key" 2>/dev/null | awk 'NR==1 {print $2}')
[[ "$fingerprint" == SHA256:8AFqnqPdY7GU1Px4lTUV9SLRcpLmfFJu0a7L3aOBVag ]] || { echo 'Dedicated Beeper management identity fingerprint mismatch.' >&2; exit 1; }
ssh_base=(ssh -T -i "$key" -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=8 -o ConnectionAttempts=1 -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$known_hosts" -o LogLevel=ERROR)
if ! "${ssh_base[@]}" ubuntu@10.0.1.152 true >/dev/null 2>&1; then
  echo 'CONEALE_BEEPER_EXECUTOR_FAILURE phase=private_ssh status=1 rollback=not_needed' >&2
  exit 1
fi

remote_program=$(cat <<'PY'
import hashlib, json, os, pathlib, pwd, shutil, subprocess, sys, tempfile, time
task_id, expected_sha = sys.argv[1:]
if len(task_id) != 29 or not task_id.startswith('task_') or any(c not in '0123456789abcdef' for c in task_id[5:]):
    raise SystemExit(2)
if len(expected_sha) != 64 or any(c not in '0123456789abcdef' for c in expected_sha):
    raise SystemExit(2)
target = pathlib.Path('/usr/local/libexec/coneale-beeper-cli-executor')
backup_root = pathlib.Path('/var/backups/coneale-beeper-cli-executor')
backup_root.mkdir(mode=0o700, parents=True, exist_ok=True)
os.chown(backup_root, 0, 0); os.chmod(backup_root, 0o700)
candidate_tmp = None
install_tmp = None
backup = None
had_original = target.exists() or target.is_symlink()
installed = False
phase = 'receive'
rollback = 'not_needed'
try:
    source = sys.stdin.buffer.read(512 * 1024 + 1)
    if not source or len(source) > 512 * 1024 or hashlib.sha256(source).hexdigest() != expected_sha:
        raise RuntimeError('source_integrity')
    compile(source, str(target), 'exec')
    fd, candidate_tmp = tempfile.mkstemp(prefix='coneale-beeper-candidate-', dir='/tmp')
    os.fchmod(fd, 0o644)
    with os.fdopen(fd, 'wb') as stream: stream.write(source)
    phase = 'preinstall_probe'
    request = json.dumps({'tool':'get_accounts','arguments':{}}, separators=(',',':')).encode() + b'\n'
    probe = subprocess.run(['sudo','-n','-H','-u','ubuntu','/usr/bin/python3',candidate_tmp], input=request,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=105, check=False)
    try: response = json.loads(probe.stdout)
    except Exception: response = None
    if probe.returncode != 0 or not isinstance(response,dict) or response.get('ok') is not True:
        raise RuntimeError('preinstall_probe')
    result = response.get('result')
    if not isinstance(result,dict) or result.get('tool') != 'get_accounts' or not isinstance(result.get('result'),(dict,list)):
        raise RuntimeError('preinstall_probe_shape')
    phase = 'backup'
    stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
    backup = backup_root / (stamp + '-' + task_id)
    if had_original:
        if target.is_symlink() or not target.is_file(): raise RuntimeError('unsafe_existing_executor')
        shutil.copyfile(target, backup)
        os.chown(backup, 0, 0); os.chmod(backup, 0o600)
    phase = 'install'
    fd, install_tmp = tempfile.mkstemp(prefix='.coneale-beeper-executor-', dir=str(target.parent))
    os.fchmod(fd, 0o755); os.fchown(fd, 0, 0)
    with os.fdopen(fd, 'wb') as stream: stream.write(source); stream.flush(); os.fsync(stream.fileno())
    os.replace(install_tmp, target); install_tmp = None
    dirfd = os.open(target.parent, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
    try: os.fsync(dirfd)
    finally: os.close(dirfd)
    installed = True
    phase = 'postinstall_probe'
    probe = subprocess.run(['sudo','-n','-H','-u','ubuntu','/usr/bin/python3',str(target)], input=request,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=105, check=False)
    try: response = json.loads(probe.stdout)
    except Exception: response = None
    result = response.get('result') if isinstance(response,dict) else None
    if probe.returncode != 0 or not isinstance(response,dict) or response.get('ok') is not True or not isinstance(result,dict) or result.get('tool') != 'get_accounts' or not isinstance(result.get('result'),(dict,list)):
        raise RuntimeError('postinstall_probe')
    if hashlib.sha256(target.read_bytes()).hexdigest() != expected_sha:
        raise RuntimeError('installed_checksum')
    os.unlink(candidate_tmp); candidate_tmp = None
    print(json.dumps({'verified':True,'sha256':expected_sha,'probe':'get_accounts'},separators=(',',':')))
except Exception as exc:
    phase = phase if isinstance(exc,RuntimeError) else 'remote_install'
    try:
        if install_tmp and os.path.exists(install_tmp): os.unlink(install_tmp)
        if not installed:
            rollback = 'not_needed'
        elif had_original and backup and backup.is_file():
            restore = target.parent / ('.coneale-beeper-restore-' + task_id)
            shutil.copyfile(backup, restore); os.chown(restore,0,0); os.chmod(restore,0o755); os.replace(restore,target)
            restored = hashlib.sha256(target.read_bytes()).hexdigest() == hashlib.sha256(backup.read_bytes()).hexdigest()
            if restored:
                rollback_probe = subprocess.run(['sudo','-n','-H','-u','ubuntu','/usr/bin/python3',str(target)], input=request,
                                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=105, check=False)
                try: rollback_value = json.loads(rollback_probe.stdout)
                except Exception: rollback_value = None
                rollback_result = rollback_value.get('result') if isinstance(rollback_value,dict) else None
                rollback = 'verified' if (rollback_probe.returncode == 0 and isinstance(rollback_value,dict)
                    and rollback_value.get('ok') is True and isinstance(rollback_result,dict)
                    and rollback_result.get('tool') == 'get_accounts'
                    and isinstance(rollback_result.get('result'),(dict,list))) else 'failed'
            else: rollback = 'failed'
        elif not had_original:
            target.unlink(missing_ok=True); rollback = 'verified'
        else: rollback = 'failed'
    except Exception: rollback = 'failed'
    print('CONEALE_BEEPER_EXECUTOR_FAILURE phase=' + str(phase) + ' status=1 rollback=' + rollback, file=sys.stderr)
    raise SystemExit(1)
finally:
    if candidate_tmp and os.path.exists(candidate_tmp): os.unlink(candidate_tmp)
PY
)
remote_program_b64=$(printf '%s' "$remote_program" | base64 -w0)
remote_command="sudo -n /usr/bin/python3 -c 'exec(__import__(\"base64\").b64decode(\"$remote_program_b64\"))' '$task_id' '$source_sha'"
set +e
remote_output=$("${ssh_base[@]}" ubuntu@10.0.1.152 "$remote_command" < "$source_file" 2>&1)
remote_status=$?
set -e
if (( remote_status != 0 )); then
  failure_line=$(printf '%s\n' "$remote_output" | sed -n '/^CONEALE_BEEPER_EXECUTOR_FAILURE /p' | tail -1)
  if [[ "$failure_line" =~ ^CONEALE_BEEPER_EXECUTOR_FAILURE\ phase=([a-z_]+)\ status=([0-9]+)\ rollback=(verified|failed|not_needed)$ ]]; then
    printf 'CONEALE_BEEPER_EXECUTOR_FAILURE phase=%s status=%s rollback=%s\n' "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}" "${BASH_REMATCH[3]}" >&2
  else
    echo 'CONEALE_BEEPER_EXECUTOR_FAILURE phase=remote_transport status=1 rollback=not_needed' >&2
  fi
  exit 1
fi

python3 - "$remote_output" "$release" "$source_sha" <<'PY'
import json,re,sys
try: value=json.loads(sys.argv[1])
except Exception: raise SystemExit('Remote Beeper executor returned invalid verification data')
if value != {'verified':True,'sha256':sys.argv[3],'probe':'get_accounts'}:
    raise SystemExit('Remote Beeper executor verification did not match the approved source')
print('CONEALE_BEEPER_EXECUTOR_DEPLOYED ' + json.dumps({'verified':True,'release':sys.argv[2],'sha256':sys.argv[3],'probe':'get_accounts'},separators=(',',':')))
PY
