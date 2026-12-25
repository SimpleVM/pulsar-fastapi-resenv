#!/usr/bin/env bash
# Read-only probe of a SimpleVM Pulsar cluster's Slurm setup.
#
# Run on the cluster's master node, ideally while at least one Galaxy job is
# running, then paste the output file back:
#
#   bash slurm-probe.sh            # writes ~/slurm-probe-<host>-<date>.txt
#
# Nothing here changes the cluster: it only reads Slurm's configuration and
# state, the cgroup config and the (secret-free) byoc-connection.yml.
# byoc-secrets.yml is deliberately NOT read.

set -u
# The same settings and formats the app uses (app/slurm/commands.py, app/slurm/parse.py),
# so this output can be dropped into tests/fixtures/slurm/ as-is.
export SLURM_TIME_FORMAT=standard LC_ALL=C
OUT="${HOME}/slurm-probe-$(hostname -s)-$(date +%Y%m%d-%H%M).txt"
PULSAR_SERVER_DIR="${PULSAR_SERVER_DIR:-/opt/pulsar}"

section() { printf '\n===== %s =====\n' "$1"; }
run() { printf '$ %s\n' "$*"; timeout 30 "$@" 2>&1; printf '[exit %s]\n' "$?"; }

{
section "host + time"
run hostname -f
run date -Is
run id

section "slurm version"
run sinfo --version

section "capabilities (scontrol show config, selected keys) -> fixtures config.txt"
timeout 30 scontrol show config 2>&1 | grep -E '^(Configuration data|SLURM_VERSION|SlurmctldHost|ClusterName|SelectType|SelectTypeParameters|AccountingStorageType|AccountingStorageEnforce|JobAcctGatherType|JobAcctGatherFrequency|JobCompType|TaskPlugin|ProctrackType|MinJobAge|SlurmdTimeout|GresTypes|SuspendProgram|SuspendTime|ResumeProgram|PrivateData|DefMemPer|MaxMemPer)\b'

section "cgroup.conf"
cat /etc/slurm/cgroup.conf 2>/dev/null || cat /etc/slurm-llnl/cgroup.conf 2>/dev/null || echo "no cgroup.conf found"

section "partitions"
run sinfo -s

section "nodes (one line per node) -> fixtures nodes.txt"
run scontrol show node --oneliner

section "jobs, all states still known to slurmctld -> fixtures jobs.txt (Galaxy jobs should be named pulsar_<id>)"
run squeue -h -t all -o '%i|%T|%M|%C|%m|%N|%r|%u|%j'

section "accounting, last 24 h -> fixtures sacct.txt (fails if accounting is off)"
run sacct -a -X -n -P -S now-24hours -o JobID,State,ExitCode,End,User,JobName

section "who runs Pulsar and the resenv app"
ps -eo user,args | grep -E '[p]ulsar|[a]pp\.main|[u]vicorn' | cut -c1-160
run getent passwd pulsar-resenv

section "byoc-connection.yml (no secrets in this file)"
cat "${PULSAR_SERVER_DIR}/byoc-connection.yml" 2>&1

section "shared directory usage"
SHARED="$(grep -E '^shared_directory:' "${PULSAR_SERVER_DIR}/byoc-connection.yml" 2>/dev/null | awk '{print $2}' | tr -d "\"'")"
[ -n "${SHARED}" ] && run df -h "${SHARED}" || echo "shared_directory not set"

section "state dir for the app's job history"
run ls -ld /var/lib/pulsar-resenv
} > "$OUT" 2>&1

echo "Wrote $OUT"
echo "Optional, if you can: check what the web app's user can see:"
echo "  sudo -u pulsar-resenv squeue --states=all -h -o '%i %j %u' | head"
