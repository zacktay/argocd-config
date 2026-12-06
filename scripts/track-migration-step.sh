#!/usr/bin/env bash
# Read-only execution tracker and forensic snapshot helper for the Argo CD v3.4.4 migration.
# Never mutates cluster resources and never reads Kubernetes Secret payloads.
set -euo pipefail

readonly DEFAULT_BACKUP_DIR="${HOME}/.local/state/argocd-migration-backup"
readonly HEADER="ts	phase	step	app	action	git_sha	why	evidence	result	rollback_cmd"

usage() {
	cat <<'EOF'
Usage:
  track-migration-step.sh log <logfile> <phase> <step> <app> <action> <git_sha> <why> <evidence> <result> <rollback_cmd>
  track-migration-step.sh snapshot [--pre] [--allow-pod-rollout] [--allow-namespace-rollout] [--baseline-pods <file>] [--baseline-events <file>] <step-id> <app> <namespace> [backup-dir]
  track-migration-step.sh --help

Subcommands:
  log       Append one formula-safe, single-line TSV row with a UTC ISO8601 timestamp.
            Creates parent directories and writes the header row on first use.

  snapshot  Run read-only cluster checks and save a forensic bundle into
            <backup-dir>/steps/<step-id>-<app>/ (default backup-dir: ~/.local/state/argocd-migration-backup).
            Pass --pre before a sync to capture pre-diff.txt, pre-pods.txt, pre-pvcs.txt,
            and pre-events.txt without overwriting them during the post-sync snapshot.
            Pass --allow-pod-rollout on planned Recreate cutovers (Steps 20 and 21) to allow
            Pod UID replacement while still enforcing zero container restarts on the new Pod.
            Pass --allow-namespace-rollout on multi-component controller upgrades (such as
            longhorn-system, where csi-*, engine-image-*, and instance-manager-* Pods do not
            contain the app name) to allow UID replacement across the target namespace while
            enforcing Running/Succeeded status and zero restarts on every Pod in that namespace.
            Pass --baseline-pods <file> (for example steps/20-pihole-2/post-pods.txt) and
            --baseline-events <file> during hold-window checks so post-rollout stability and
            new Warning events are strictly enforced.

Exit codes:
  0  Success (and no baseline anomalies detected during snapshot).
  1  Invalid usage or runtime error.
  2  Snapshot completed and detected one or more baseline anomalies.
EOF
}

clean_cell() {
	local val
	val=$(printf '%s' "$1" | tr '\t\n\r' '   ')
	case "$val" in
		=*|+*|-*|@*|\"*) printf "'%s" "$val" ;;
		*) printf '%s' "$val" ;;
	esac
}

validate_path_token() {
	local label="$1"
	local value="$2"
	if [ -z "$value" ]; then
		printf 'error: %s must not be empty\n' "$label" >&2
		exit 1
	fi
	case "$value" in
		*/*|*..*|*$'\n'*|*$'\r'*|*$'\t'*)
			printf 'error: %s contains unsafe path characters: %s\n' "$label" "$value" >&2
			exit 1
			;;
	esac
}

append_atomic() {
	local logfile="$1"
	local line="$2"
	if [ "$(perl -e 'print "ok"' 2>/dev/null </dev/null)" = "ok" ]; then
		printf '%s' "$line" |
			perl -e 'binmode STDIN; binmode STDOUT; local $/; $_ = <STDIN>;
				my $n = syswrite(STDOUT, $_) // die "track-migration-step.sh: $!\n";
				$n == length or die "track-migration-step.sh: short write ($n of ", length, " bytes)\n"' \
				>> "$logfile"
	else
		printf '%s' "$line" >> "$logfile"
	fi
}

cmd_log() {
	if [ "$#" -ne 10 ]; then
		printf 'error: log requires 10 arguments\n' >&2
		usage >&2
		exit 1
	fi

	local logfile="$1"
	shift

	local logdir
	logdir="$(dirname "$logfile")"
	if [ -n "$logdir" ] && [ "$logdir" != "." ] && [ ! -d "$logdir" ]; then
		mkdir -p "$logdir"
	fi

	if [ ! -s "$logfile" ]; then
		append_atomic "$logfile" "${HEADER}"$'\n'
	fi

	local ts
	ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

	local row
	printf -v row '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
		"$ts" \
		"$(clean_cell "$1")" \
		"$(clean_cell "$2")" \
		"$(clean_cell "$3")" \
		"$(clean_cell "$4")" \
		"$(clean_cell "$5")" \
		"$(clean_cell "$6")" \
		"$(clean_cell "$7")" \
		"$(clean_cell "$8")" \
		"$(clean_cell "$9")"

	append_atomic "$logfile" "$row"
}

capture_pods_table() {
	local ns="$1"
	local outfile="$2"
	if ! command -v kubectl >/dev/null 2>&1; then
		printf 'ERROR: kubectl not found in PATH\n' > "$outfile"
		return 1
	fi
	kubectl get pods -n "$ns" \
		-o 'custom-columns=NAME:.metadata.name,UID:.metadata.uid,STATUS:.status.phase,RESTARTS:.status.containerStatuses[*].restartCount,NODE:.spec.nodeName' \
		> "$outfile" 2>&1 || true
}

capture_pvcs_table() {
	local ns="$1"
	local outfile="$2"
	if ! command -v kubectl >/dev/null 2>&1; then
		printf 'ERROR: kubectl not found in PATH\n' > "$outfile"
		return 1
	fi
	kubectl get pvc -n "$ns" \
		-o 'custom-columns=PVC:.metadata.name,STATUS:.status.phase,PV:.spec.volumeName,SIZE:.spec.resources.requests.storage,PRUNE_OPT:.metadata.annotations.argocd\.argoproj\.io/sync-options,TRACKING_ID:.metadata.annotations.argocd\.argoproj\.io/tracking-id' \
		> "$outfile" 2>&1 || true
}

capture_argocd_diff() {
	local app="$1"
	local outfile="$2"
	if ! command -v argocd >/dev/null 2>&1; then
		printf 'ERROR: argocd CLI not found in PATH\n' > "$outfile"
		return 0
	fi
	local rc=0
	argocd app diff "$app" > "$outfile" 2>&1 || rc=$?
	if [ "$rc" -eq 0 ] && [ ! -s "$outfile" ]; then
		printf '# No diff reported by argocd app diff %s\n' "$app" > "$outfile"
	elif [ "$rc" -gt 1 ]; then
		printf '\n# argocd app diff exited with status %s\n' "$rc" >> "$outfile"
	fi
}

sum_restarts() {
	local raw="$1"
	if [ -z "$raw" ] || [ "$raw" = "<none>" ]; then
		printf '0'
		return 0
	fi
	awk -v s="$raw" 'BEGIN {
		n = split(s, parts, ",")
		total = 0
		for (i = 1; i <= n; i++) {
			if (parts[i] ~ /^[0-9]+$/) total += parts[i]
		}
		print total
	}'
}

check_pvc_baseline() {
	local baseline_file="$1"
	local live_pvc_file="$2"
	local anomalies_file="$3"

	if [ -f "$baseline_file" ]; then
		# Parse baseline rows: PVC PV SIZE (matches Phase 0 pvc-baseline.txt)
		local base_pvc base_pv base_size
		while read -r base_pvc base_pv base_size _rest; do
			if [ -z "$base_pvc" ] || [ "$base_pvc" = "PVC" ]; then
				continue
			fi
			local live_line
			live_line="$(awk -v name="$base_pvc" 'NR > 1 && $1 == name { print; exit }' "$live_pvc_file" 2>/dev/null || true)"
			if [ -z "$live_line" ]; then
				printf 'ANOMALY [PVC]: baseline PVC %s (PV %s) is missing in live cluster\n' "$base_pvc" "$base_pv" >> "$anomalies_file"
				continue
			fi
			local live_pv
			live_pv="$(printf '%s\n' "$live_line" | awk '{ print $3 }')"
			if [ "$live_pv" != "$base_pv" ]; then
				printf 'ANOMALY [PVC]: PVC %s changed bound PV from %s to %s\n' "$base_pvc" "$base_pv" "$live_pv" >> "$anomalies_file"
			fi
		done < "$baseline_file"
	fi

	# Verify every Argo CD adopted PVC in home retains Prune=false
	if [ ! -f "$live_pvc_file" ]; then
		return 0
	fi
	local pvc status pv size prune_opt tracking_id
	while read -r pvc status pv size prune_opt tracking_id _rest; do
		if [ -z "$pvc" ] || [ "$pvc" = "PVC" ] || [ "$pvc" = "No" ] || [ "$pvc" = "ERROR:" ]; then
			continue
		fi
		if [ -n "$tracking_id" ] && [ "$tracking_id" != "<none>" ]; then
			case "$prune_opt" in
				*Prune=false*) ;;
				*)
					printf 'ANOMALY [PVC]: adopted PVC %s is missing argocd.argoproj.io/sync-options Prune=false (found: %s)\n' "$pvc" "${prune_opt:-<none>}" >> "$anomalies_file"
					;;
			esac
		fi
	done < "$live_pvc_file"
}

check_pod_baseline() {
	local baseline_file="$1"
	local live_pods_file="$2"
	local anomalies_file="$3"

	if [ ! -f "$baseline_file" ]; then
		return 0
	fi

	local base_name base_uid base_status base_restarts base_node
	while read -r base_name base_uid base_status base_restarts base_node _rest; do
		if [ -z "$base_name" ] || [ "$base_name" = "NAME" ] || [ "$base_name" = "No" ] || [ "$base_name" = "ERROR:" ]; then
			continue
		fi
		local live_line
		live_line="$(awk -v name="$base_name" 'NR > 1 && $1 == name { print; exit }' "$live_pods_file" 2>/dev/null || true)"
		if [ -z "$live_line" ]; then
			printf 'ANOMALY [POD]: baseline Pod %s (UID %s) is missing or replaced\n' "$base_name" "$base_uid" >> "$anomalies_file"
			continue
		fi
		local live_uid live_restarts
		live_uid="$(printf '%s\n' "$live_line" | awk '{ print $2 }')"
		live_restarts="$(printf '%s\n' "$live_line" | awk '{ print $4 }')"
		if [ "$live_uid" != "$base_uid" ]; then
			printf 'ANOMALY [POD]: Pod %s changed UID from %s to %s\n' "$base_name" "$base_uid" "$live_uid" >> "$anomalies_file"
		fi
		local base_sum live_sum
		base_sum="$(sum_restarts "$base_restarts")"
		live_sum="$(sum_restarts "$live_restarts")"
		if [ "$live_sum" -gt "$base_sum" ]; then
			printf 'ANOMALY [POD]: Pod %s restart count increased from %s to %s\n' "$base_name" "$base_sum" "$live_sum" >> "$anomalies_file"
		fi
	done < "$baseline_file"
}

capture_events_table() {
	local ns="$1"
	local out_file="$2"
	if command -v kubectl >/dev/null 2>&1; then
		{
			printf '=== Warning events in namespace %s ===\n' "$ns"
			kubectl get events -n "$ns" --field-selector type!=Normal --sort-by=.lastTimestamp 2>&1 || true
			printf '\n=== Cluster-wide warning events ===\n'
			kubectl get events -A --field-selector type!=Normal --sort-by=.lastTimestamp 2>&1 || true
		} > "$out_file"
	else
		printf 'ERROR: kubectl not found in PATH\n' > "$out_file"
	fi
}

check_pod_rollout_health() {
	local pre_pods_file="$1"
	local live_pods_file="$2"
	local app="$3"
	local anomalies_file="$4"
	local allow_namespace_rollout="${5:-false}"
	if [ ! -f "$live_pods_file" ]; then
		return 0
	fi

	# 1. For every pre-existing Pod NOT belonging to the rolled-out app, enforce strict UID + restart delta.
	# Skipped when --allow-namespace-rollout is set (e.g., longhorn-system).
	if [ "$allow_namespace_rollout" != "true" ] && [ -f "$pre_pods_file" ]; then
		local base_name base_uid base_status base_restarts base_node _rest
		while read -r base_name base_uid base_status base_restarts base_node _rest; do
			if [ -z "$base_name" ] || [ "$base_name" = "NAME" ] || [ "$base_name" = "No" ] || [ "$base_name" = "ERROR:" ]; then
				continue
			fi
			case "$base_name" in
				*"$app"*) continue ;;
			esac
			local live_line
			live_line="$(awk -v name="$base_name" 'NR > 1 && $1 == name { print; exit }' "$live_pods_file" 2>/dev/null || true)"
			if [ -z "$live_line" ]; then
				printf 'ANOMALY [POD]: untouched sibling Pod %s (UID %s) is missing or replaced during %s rollout\n' "$base_name" "$base_uid" "$app" >> "$anomalies_file"
				continue
			fi
			local live_uid live_restarts base_sum live_sum
			live_uid="$(printf '%s\n' "$live_line" | awk '{ print $2 }')"
			live_restarts="$(printf '%s\n' "$live_line" | awk '{ print $4 }')"
			if [ "$live_uid" != "$base_uid" ]; then
				printf 'ANOMALY [POD]: untouched sibling Pod %s changed UID from %s to %s during %s rollout\n' "$base_name" "$base_uid" "$live_uid" "$app" >> "$anomalies_file"
			fi
			base_sum="$(sum_restarts "$base_restarts")"
			live_sum="$(sum_restarts "$live_restarts")"
			if [ "$live_sum" -gt "$base_sum" ]; then
				printf 'ANOMALY [POD]: untouched sibling Pod %s restart count increased from %s to %s during %s rollout\n' "$base_name" "$base_sum" "$live_sum" "$app" >> "$anomalies_file"
			fi
		done < "$pre_pods_file"
	fi

	# 2. For the rolled-out Pod(s) (matching app, or every Pod in the namespace under --allow-namespace-rollout),
	# require Running/Succeeded and zero restarts.
	local pod_name pod_uid pod_status pod_restarts _rest2
	local checked_pods=0
	while read -r pod_name pod_uid pod_status pod_restarts _rest2; do
		if [ -z "$pod_name" ] || [ "$pod_name" = "NAME" ] || [ "$pod_name" = "No" ] || [ "$pod_name" = "ERROR:" ]; then
			continue
		fi
		local should_check="false"
		if [ "$allow_namespace_rollout" = "true" ]; then
			should_check="true"
		else
			case "$pod_name" in
				*"$app"*) should_check="true" ;;
			esac
		fi
		if [ "$should_check" = "true" ]; then
			checked_pods=$((checked_pods + 1))
			if [ "$pod_status" != "Running" ] && [ "$pod_status" != "Succeeded" ]; then
				printf 'ANOMALY [POD]: rolled-out Pod %s has status %s after rollout\n' "$pod_name" "$pod_status" >> "$anomalies_file"
			fi
			local new_sum
			new_sum="$(sum_restarts "$pod_restarts")"
			if [ "$new_sum" -gt 0 ]; then
				printf 'ANOMALY [POD]: rolled-out Pod %s has %s container restarts after rollout\n' "$pod_name" "$new_sum" >> "$anomalies_file"
			fi
		fi
	done < "$live_pods_file"

	if [ "$allow_namespace_rollout" = "true" ] && [ "$checked_pods" -eq 0 ]; then
		printf 'ANOMALY [POD]: zero Pods observed in target namespace during %s namespace rollout\n' "$app" >> "$anomalies_file"
	fi
}

check_events() {
	local events_file="$1"
	local app="$2"
	local anomalies_file="$3"
	local pre_events_file="${4:-}"
	if [ ! -f "$events_file" ]; then
		return 0
	fi
	awk -v app="$app" -v pre_file="$pre_events_file" '
		function norm_key(sec, line,    n, parts, i, out) {
			n = split(line, parts, /[[:space:]]+/)
			out = sec "|"
			if (sec == "ns") {
				# Skip column 1 (LAST SEEN) which ages over time
				for (i = 2; i <= n; i++) out = out parts[i] " "
			} else {
				# Keep NAMESPACE (col 1), skip LAST SEEN (col 2)
				out = out parts[1] " "
				for (i = 3; i <= n; i++) out = out parts[i] " "
			}
			return out
		}
		BEGIN {
			if (pre_file != "") {
				psec = ""
				while ((getline pline < pre_file) > 0) {
					if (pline ~ /^=== Warning events in namespace /) { psec = "ns"; continue }
					if (pline ~ /^=== Cluster-wide warning events/) { psec = "cluster"; continue }
					if (pline ~ /^LAST SEEN[[:space:]]/ || pline ~ /^NAMESPACE[[:space:]]/ || pline ~ /^No resources found/ || pline ~ /^$/ || pline ~ /^ERROR:/) { continue }
					if (psec != "") pre_seen[norm_key(psec, pline)] = 1
				}
				close(pre_file)
			}
		}
		/^=== Warning events in namespace / { section = "ns"; next }
		/^=== Cluster-wide warning events/ { section = "cluster"; next }
		/^LAST SEEN[[:space:]]/ || /^NAMESPACE[[:space:]]/ || /^No resources found/ || /^$/ || /^ERROR:/ { next }
		section == "ns" {
			k = norm_key("ns", $0)
			if (k in pre_seen) next
			if ($0 ~ /[[:space:]]Warning[[:space:]]/ || $0 ~ /(FailedMount|BackOff|FailedSync|FailedScheduling|Unhealthy)/) {
				if (!seen[$0]++) {
					printf "ANOMALY [EVENT]: %s\n", $0
				}
			}
		}
		section == "cluster" {
			k = norm_key("cluster", $0)
			if (k in pre_seen) next
			if (($0 ~ /(FailedMount|BackOff|FailedSync|FailedScheduling|Unhealthy)/) || (app != "" && index($0, app) > 0 && $0 ~ /[[:space:]]Warning[[:space:]]/)) {
				if (!seen[$0]++) {
					printf "ANOMALY [EVENT]: %s\n", $0
				}
			}
		}
	' "$events_file" >> "$anomalies_file" || true
}

check_certs_and_vso() {
	local certs_vso_file="$1"
	local anomalies_file="$2"
	if [ ! -f "$certs_vso_file" ]; then
		return 0
	fi

	awk '
		/^=== Certificates/ { section = "cert"; next }
		/^=== VaultStaticSecrets/ { section = "vso"; next }
		/^NAMESPACE[[:space:]]/ || /^NAME[[:space:]]/ || /^No resources found/ || /^$/ || /^ERROR:/ { next }
		section == "cert" {
			# -A output: NAMESPACE NAME READY SECRET ISSUER STATUS AGE
			if (NF >= 3 && $3 != "True") {
				printf "ANOMALY [CERT]: Certificate %s/%s READY=%s\n", $1, $2, $3
			}
		}
		section == "vso" {
			# -A -o wide output (VSO v1.4.0): NAMESPACE NAME SYNCED HEALTHY READY AGE
			# Check HEALTHY ($4) and READY ($5); SYNCED ($3) can retain a stale pre-recovery False timestamp.
			if (NF >= 5) {
				if ($4 != "True" || $5 != "True") {
					printf "ANOMALY [VSO]: VaultStaticSecret %s/%s HEALTHY=%s READY=%s\n", $1, $2, $4, $5
				}
			} else if ($0 ~ /(False|Error|Invalid|Failed)/) {
				printf "ANOMALY [VSO]: %s\n", $0
			}
		}
	' "$certs_vso_file" >> "$anomalies_file" || true
}

check_argocd_status() {
	local argocd_json="$1"
	local app="$2"
	local anomalies_file="$3"
	if [ ! -s "$argocd_json" ]; then
		return 0
	fi
	if command -v python3 >/dev/null 2>&1; then
		python3 - "$argocd_json" "$app" >> "$anomalies_file" <<'PY'
import json
import sys

path, app = sys.argv[1], sys.argv[2]
try:
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
except Exception:
    sys.exit(0)

status = data.get("status", {})
sync_status = status.get("sync", {}).get("status", "")
health_status = status.get("health", {}).get("status", "")

if health_status in ("Degraded", "Missing"):
    print(f"ANOMALY [ARGOCD]: Application {app} health is {health_status}")
if sync_status == "OutOfSync":
    print(f"ANOMALY [ARGOCD]: Application {app} sync status is OutOfSync")
PY
	fi
}

cmd_snapshot() {
	local mode="post"
	local allow_pod_rollout="false"
	local allow_namespace_rollout="false"
	local explicit_baseline_pods=""
	local explicit_baseline_events=""

	while [ "$#" -gt 0 ]; do
		case "$1" in
			--pre)
				mode="pre"
				shift
				;;
			--allow-pod-rollout)
				allow_pod_rollout="true"
				shift
				;;
			--allow-namespace-rollout)
				allow_namespace_rollout="true"
				shift
				;;
			--baseline-pods)
				if [ "$#" -lt 2 ]; then
					printf 'error: --baseline-pods requires a file path\n' >&2
					exit 1
				fi
				explicit_baseline_pods="$2"
				shift 2
				;;
			--baseline-events)
				if [ "$#" -lt 2 ]; then
					printf 'error: --baseline-events requires a file path\n' >&2
					exit 1
				fi
				explicit_baseline_events="$2"
				shift 2
				;;
			--*)
				printf 'error: unknown snapshot flag: %s\n' "$1" >&2
				usage >&2
				exit 1
				;;
			*)
				break
				;;
		esac
	done

	if [ "$#" -lt 3 ] || [ "$#" -gt 4 ]; then
		printf 'error: snapshot requires 3 or 4 positional arguments\n' >&2
		usage >&2
		exit 1
	fi

	local step_id="$1"
	local app="$2"
	local ns="$3"
	local backup_dir="${4:-$DEFAULT_BACKUP_DIR}"

	validate_path_token "step-id" "$step_id"
	validate_path_token "app" "$app"
	validate_path_token "namespace" "$ns"

	local step_dir="${backup_dir}/steps/${step_id}-${app}"
	mkdir -p "$step_dir"

	if [ "$mode" = "pre" ]; then
		capture_argocd_diff "$app" "${step_dir}/pre-diff.txt"
		capture_pods_table "$ns" "${step_dir}/pre-pods.txt"
		capture_pvcs_table "$ns" "${step_dir}/pre-pvcs.txt"
		capture_events_table "$ns" "${step_dir}/pre-events.txt"
		printf 'Pre-sync snapshot saved to %s\n' "$step_dir"
		return 0
	fi

	# Preserve an earlier pre-diff.txt if --pre already ran for this step.
	if [ ! -f "${step_dir}/pre-diff.txt" ]; then
		capture_argocd_diff "$app" "${step_dir}/pre-diff.txt"
	else
		capture_argocd_diff "$app" "${step_dir}/post-diff.txt"
	fi

	if command -v argocd >/dev/null 2>&1; then
		argocd app get "$app" -o json > "${step_dir}/post-argocd.json" 2>&1 || true
	else
		printf '{"error":"argocd CLI not found in PATH"}\n' > "${step_dir}/post-argocd.json"
	fi

	if command -v kubectl >/dev/null 2>&1; then
		capture_events_table "$ns" "${step_dir}/post-events.txt"
		capture_pods_table "$ns" "${step_dir}/post-pods.txt"
		capture_pvcs_table "$ns" "${step_dir}/post-pvcs.txt"

		local home_pvcs_file="${step_dir}/post-pvcs.txt"
		if [ "$ns" != "home" ] && [ -f "${backup_dir}/pvc-baseline.txt" ]; then
			home_pvcs_file="${step_dir}/post-pvcs-home.txt"
			capture_pvcs_table "home" "$home_pvcs_file"
		fi

		{
			printf '=== Certificates (all namespaces) ===\n'
			kubectl get cert -A -o wide 2>&1 || true
			printf '\n=== VaultStaticSecrets (all namespaces) ===\n'
			kubectl get vaultstaticsecret -A -o wide 2>&1 || true
		} > "${step_dir}/post-certs-vso.txt"

		{
			printf '=== Services and Ingresses in namespace %s ===\n' "$ns"
			kubectl get svc,ing -n "$ns" -o wide 2>&1 || true
			printf '\n=== IngressRoutes in namespace %s ===\n' "$ns"
			kubectl get ingressroute -n "$ns" -o wide 2>&1 || true
		} > "${step_dir}/post-resources.txt"
	else
		printf 'ERROR: kubectl not found in PATH\n' > "${step_dir}/post-events.txt"
		printf 'ERROR: kubectl not found in PATH\n' > "${step_dir}/post-pods.txt"
		printf 'ERROR: kubectl not found in PATH\n' > "${step_dir}/post-pvcs.txt"
		printf 'ERROR: kubectl not found in PATH\n' > "${step_dir}/post-certs-vso.txt"
		printf 'ERROR: kubectl not found in PATH\n' > "${step_dir}/post-resources.txt"
		home_pvcs_file="${step_dir}/post-pvcs.txt"
	fi

	local anomalies_file="${step_dir}/anomaly-report.txt"
	: > "$anomalies_file"

	check_pvc_baseline "${backup_dir}/pvc-baseline.txt" "$home_pvcs_file" "$anomalies_file"

	if [ "$allow_namespace_rollout" = "true" ]; then
		check_pod_rollout_health "${step_dir}/pre-pods.txt" "${step_dir}/post-pods.txt" "$app" "$anomalies_file" "true"
	elif [ "$allow_pod_rollout" = "true" ]; then
		check_pod_rollout_health "${step_dir}/pre-pods.txt" "${step_dir}/post-pods.txt" "$app" "$anomalies_file" "false"
	elif [ -n "$explicit_baseline_pods" ]; then
		if [ ! -f "$explicit_baseline_pods" ]; then
			printf 'ANOMALY [POD]: explicit --baseline-pods file not found: %s\n' "$explicit_baseline_pods" >> "$anomalies_file"
		else
			check_pod_baseline "$explicit_baseline_pods" "${step_dir}/post-pods.txt" "$anomalies_file"
		fi
	elif [ -f "${step_dir}/pre-pods.txt" ]; then
		check_pod_baseline "${step_dir}/pre-pods.txt" "${step_dir}/post-pods.txt" "$anomalies_file"
	elif [ -f "${backup_dir}/pods-baseline-${ns}.txt" ]; then
		check_pod_baseline "${backup_dir}/pods-baseline-${ns}.txt" "${step_dir}/post-pods.txt" "$anomalies_file"
	fi

	local baseline_events="${explicit_baseline_events:-}"
	if [ -z "$baseline_events" ] && [ -f "${step_dir}/pre-events.txt" ]; then
		baseline_events="${step_dir}/pre-events.txt"
	fi
	check_events "${step_dir}/post-events.txt" "$app" "$anomalies_file" "$baseline_events"
	check_certs_and_vso "${step_dir}/post-certs-vso.txt" "$anomalies_file"
	check_argocd_status "${step_dir}/post-argocd.json" "$app" "$anomalies_file"

	if [ -s "$anomalies_file" ]; then
		printf 'Snapshot saved to %s (ANOMALIES DETECTED)\n' "$step_dir" >&2
		cat "$anomalies_file" >&2
		return 2
	fi

	printf 'OK: no baseline anomalies detected for step %s (%s in %s)\n' "$step_id" "$app" "$ns" > "$anomalies_file"
	printf 'Snapshot saved to %s (clean)\n' "$step_dir"
	return 0
}

main() {
	if [ "$#" -lt 1 ]; then
		usage >&2
		exit 1
	fi

	case "$1" in
		-h|--help|help)
			usage
			exit 0
			;;
		log)
			shift
			cmd_log "$@"
			;;
		snapshot)
			shift
			cmd_snapshot "$@"
			;;
		*)
			printf 'error: unknown subcommand: %s\n' "$1" >&2
			usage >&2
			exit 1
			;;
	esac
}

main "$@"
