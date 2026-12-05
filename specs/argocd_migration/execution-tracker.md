# Live cluster execution tracker protocol

This document defines the read-only tracker agent architecture, the append-only audit ledger, the real-time anomaly rules, and the per-step forensic bundle layout for executing [spec.md](./spec.md) and [plan.md](./plan.md) on the live homelab k3s cluster.

The cluster runs a single live environment with no staging cluster. Pairing an executor agent with a separate read-only tracker agent guarantees that every live mutation has a pre-sync diff, a post-sync snapshot, an automated baseline comparison, and an exact rollback command recorded before the next step begins.

---

## 1. Tracker agent role and hard boundaries

The tracker agent runs alongside the executor agent during Phases 0 through 5 of [plan.md](./plan.md). The tracker observes cluster state, captures forensic evidence before and after every sync, checks baseline invariants, appends rows to `.audit/argocd-migration.tsv`, and halts the executor when an anomaly trips.

### Allowed operations

The tracker may execute only the read-only commands and local file writes listed below.

- **Kubernetes reads.** Run `kubectl get`, `kubectl describe`, `kubectl logs`, and `kubectl get events`.
- **Argo CD reads.** Run `argocd app list`, `argocd app get`, `argocd app diff`, and `argocd repo list`.
- **Helm reads.** Run `helm list`, `helm status`, `helm get values`, and `helm get manifest`.
- **Network and TLS probes.** Run `dig` and `curl`.
- **Local forensic writes.** Write files under `~/.local/state/argocd-migration-backup/steps/` directly or through [track-migration-step.sh](../../scripts/track-migration-step.sh).
- **Ledger writes.** Append rows to `.audit/argocd-migration.tsv` through `scripts/track-migration-step.sh log`.

### Forbidden operations

The tracker must never execute any command that modifies cluster state, alters Git history, or exposes Kubernetes Secret payloads.

- Never run mutating Kubernetes commands (`kubectl apply`, `kubectl delete`, `kubectl patch`, `kubectl edit`, `kubectl scale`, `kubectl rollout`, or `kubectl exec`).
- Never run mutating Helm commands (`helm install`, `helm upgrade`, `helm uninstall`, or `helm rollback`).
- Never run mutating Argo CD commands (`argocd app sync`, `argocd app delete`, `argocd app rollback`, `argocd app set`, or `argocd app patch`).
- Never run `git commit`, `git push`, `git revert`, or edit manifests in `bootstrap/`, `infrastructure/`, `apps/`, or `home/`.
- Never read Secret data values into `.audit/argocd-migration.tsv` or copy `~/.local/state/argocd-migration-backup/` files into the Git working tree.

---

## 2. Canonical append-only execution ledger

All live migration actions write to one canonical TSV file at `.audit/argocd-migration.tsv`. Keep `.audit/` untracked in Git by default. If you want Git to ignore `.audit/` locally without modifying `.gitignore`, add `.audit/` to `.git/info/exclude`. Commit `.audit/argocd-migration.tsv` only if the operator asks to archive the trail after verifying that zero Secret values appear in the file.

### Column schema

The ledger follows the `show-me-your-work` TSV discipline with migration-specific columns. Every row contains ten tab-separated fields in this exact order.

| Column | Type | Content |
| :--- | :--- | :--- |
| `ts` | UTC ISO8601 | Timestamp stamped by `scripts/track-migration-step.sh log` (`YYYY-MM-DDTHH:MM:SSZ`). |
| `phase` | String | Migration phase (`phase-0`, `phase-1`, `phase-2`, `phase-3`, `phase-4`, `phase-5`, or `start`). |
| `step` | String | Step number (`0` through `21`, `soak`, `retire-a`, `retire-b`, or `resume`). |
| `app` | String | Target Argo CD application name or `cluster` for cluster-wide checks. |
| `action` | String | Checkpoint type (`baseline`, `pre-diff`, `post-sync`, `hold-check`, `anomaly`, or `revert`). |
| `git_sha` | String | Short Git commit SHA at HEAD (`git rev-parse --short HEAD`), or `none` before commits. |
| `why` | Plain text | Plain-language reason for the step or alert. One line, no jargon. |
| `evidence` | Path or pointer | Forensic folder path, file path, or probe summary pointer. Never a paragraph. |
| `result` | Short state | Outcome (`baseline saved`, `diff clean`, `Synced Healthy`, `hold passed`, `ANOMALY`, or `reverted`). |
| `rollback_cmd` | Command | Exact copy-pasteable command to undo this step without deleting live workloads. |

### Append-only and escaping rules

Always append rows through `scripts/track-migration-step.sh log`.

```bash
scripts/track-migration-step.sh log \
	.audit/argocd-migration.tsv \
	<phase> <step> <app> <action> <git_sha> <why> <evidence> <result> <rollback_cmd>
```

Enforce four invariants on every write.

1. Never edit, truncate, or delete prior rows. If a step fails or a prior row was inaccurate, append a new row that supersedes it.
2. Keep every cell on one line. The helper replaces tabs, newlines, and carriage returns with spaces.
3. Neutralize spreadsheet formula injection. The helper prefixes any cell starting with `=`, `+`, `-`, `@`, or `"` with a single quote (`'`).
4. Mark handoffs across agent runs. When a new tracker agent conversation resumes an existing ledger, its first row sets `phase` to `start`, states the `ts` range of prior rows in `why`, and puts its agent conversation ID in `evidence`. Use `phase` equal to `start` for nothing else.

### Required logging checkpoints

Record one row at each checkpoint below. Skip intermediate polling noise.

1. **Phase 0 baseline (`action: baseline`).** Log after Longhorn snapshots, PV `Retain` checks, Helm Secret backup, and `~/.local/state/argocd-migration-backup/pvc-baseline.txt` finish.
2. **Pre-sync diff captured (`action: pre-diff`).** Log after `snapshot --pre` saves `pre-diff.txt` and `pre-pods.txt` and confirms no unexpected selector, IP, or PVC mutation exists.
3. **Post-sync state (`action: post-sync`).** Log right after `argocd app sync <app>` completes and `snapshot` captures the post-sync bundle and exits `0`.
4. **Hold-window check (`action: hold-check`).** Log after the app holds `Synced` and `Healthy` across its required wait window (at least one 3-minute Argo CD refresh cycle for Steps 1 through 19 and Step 21, 15 to 30 minutes of live LAN traffic for Step 20 first Pi-hole, and 24 to 72 hours for Phase 4 soak).
5. **Anomaly alert (`action: anomaly`).** Log immediately whenever any rule in Section 3 trips or `snapshot` exits `2`. Include the failing forensic folder in `evidence` and the exact undo command in `rollback_cmd`.
6. **Revert executed (`action: revert`).** Log after the executor completes a rollback and a fresh `snapshot` confirms the cluster returned to a healthy baseline.

### Example ledger rows

View the ledger in a terminal with `column -s $'\t' -t .audit/argocd-migration.tsv`.

```tsv
ts	phase	step	app	action	git_sha	why	evidence	result	rollback_cmd
2026-12-05T10:00:00Z	phase-0	0	cluster	baseline	26f2570	capture pre-migration PV bindings, Helm Secrets, and live values	~/.local/state/argocd-migration-backup/	baseline saved	git checkout pre-argocd-migration
2026-12-05T10:18:00Z	phase-2	1	traefik-config	pre-diff	8f31c02	verify DEF-10 annotation cleanup does not recreate traefik-dashboard Service	~/.local/state/argocd-migration-backup/steps/01-traefik-config/pre-diff.txt	diff clean	git pull --ff-only && git revert 8f31c02 && git push && argocd app delete traefik-config --cascade=false
2026-12-05T10:19:15Z	phase-2	1	traefik-config	post-sync	8f31c02	adopt traefik-dashboard Service and Ingress under Argo CD	~/.local/state/argocd-migration-backup/steps/01-traefik-config/	Synced Healthy	git pull --ff-only && git revert 8f31c02 && git push && argocd app delete traefik-config --cascade=false
2026-12-05T10:22:30Z	phase-2	1	traefik-config	hold-check	8f31c02	confirm 3-minute refresh cycle holds with valid TLS on traefik.teegeedoubleyou.work	~/.local/state/argocd-migration-backup/steps/01-traefik-config/anomaly-report.txt	hold passed	git pull --ff-only && git revert 8f31c02 && git push && argocd app delete traefik-config --cascade=false
2026-12-05T11:40:10Z	phase-3	20	pihole-2	anomaly	c41e90b	Pod home-pihole-2 restarted after sync with BackOff event	~/.local/state/argocd-migration-backup/steps/20-pihole-2/anomaly-report.txt	ANOMALY	git pull --ff-only && git revert c41e90b && git push && argocd app delete pihole-2 --cascade=false
2026-12-05T11:42:45Z	phase-3	20	pihole-2	revert	d90a11f	reverted Step 20 after BackOff alert; pihole-1 stayed untouched and pihole-2 returned to Helm	~/.local/state/argocd-migration-backup/steps/20-pihole-2-revert/	reverted	none
```

---

## 3. Real-time anomaly detection rules

After every sync and at the end of every hold window, compare the live cluster snapshot against `~/.local/state/argocd-migration-backup/`. If any rule below triggers, alert the operator and the executor immediately, instruct the executor to stop advancing, and append an `anomaly` row to `.audit/argocd-migration.tsv`.

| Rule | Trigger condition | Read-only check command |
| :--- | :--- | :--- |
| `RULE-1` Longhorn PVC integrity | Any of the six PVCs in `home` (`bookstack-uploads-pvc`, `bookstack-storage-uploads-pvc`, `home-scrypted`, `home-uptime-kuma`, `home-pihole-1`, `home-pihole-2`) changes its bound `PersistentVolume` name relative to `~/.local/state/argocd-migration-backup/pvc-baseline.txt`, disappears, or loses `argocd.argoproj.io/sync-options: Prune=false` after Argo CD adopts it. | `kubectl get pvc -n home -o custom-columns=PVC:.metadata.name,PV:.spec.volumeName,PRUNE:.metadata.annotations.argocd\.argoproj\.io/sync-options,TRACK:.metadata.annotations.argocd\.argoproj\.io/tracking-id` |
| `RULE-2` Unexpected Pod churn | Any Deployment in `home` or `kube-system` experiences a Pod restart count increase or a Pod UID replacement during an in-place adoption step (note: Steps 20 and 21 for `pihole-2` and `pihole-1` have two planned `Recreate` rollouts on initial cutover due to the pre-sync container rename patch and `.Chart.Name` checksum updates; zero restarts are permitted after rollout 2 during the hold window). | `kubectl get pods -n <ns> -o custom-columns=NAME:.metadata.name,UID:.metadata.uid,STATUS:.status.phase,RESTARTS:.status.containerStatuses[*].restartCount,NODE:.spec.nodeName` |
| `RULE-3` Kubernetes Warning events | Any `Warning` event appears for the target application or namespace, or any cluster-wide event reports `FailedMount`, `BackOff`, `FailedSync`, `FailedScheduling`, or `Unhealthy`. | `kubectl get events -A --field-selector type!=Normal --sort-by=.lastTimestamp` |
| `RULE-4` TLS and Vault sync health | Any `Certificate` drops from `READY=True` or any `VaultStaticSecret` (`cloudflare-token`, `headlamp-password`, `pihole-password`, `bookstack-password`) reports invalid sync. | `kubectl get cert,vaultstaticsecret -A -o wide` |
| `RULE-5` Argo CD app stability | Any Argo CD `Application` enters `Degraded` or `Missing` health, or flaps to `OutOfSync` during its hold window. | `argocd app list` and `argocd app get <app> -o json` |
| `RULE-6` DNS and Traefik VIP availability | Pi-hole primary VIP (`192.168.1.53`) or secondary VIP (`192.168.1.54`) fails internal or external DNS resolution, or Traefik VIP (`192.168.1.20`) fails TLS probing for the target hostname. | `dig @192.168.1.53 bookstack.teegeedoubleyou.work +short`, `dig @192.168.1.54 bookstack.teegeedoubleyou.work +short`, `dig @192.168.1.53 cloudflare.com +short`, and `curl -sS -o /dev/null -w '%{http_code}\n' https://<host>` (expect `200`, `301`, `302`, `401`, or `403` with valid TLS) |

Rules 1 through 5 run automatically inside `scripts/track-migration-step.sh snapshot`, which exits `2` and writes every violation to `anomaly-report.txt`. Run Rule 6 explicitly after every step that touches MetalLB, Traefik, cert-manager, reverse-proxy, or Pi-hole.

### Alert message format

When any rule triggers, send an alert containing these five lines so the operator and executor can act without rereading logs.

```text
HALT: ANOMALY DETECTED on step <step> (<app> in <namespace>)
Rule triggered: <RULE-ID and one-line summary>
Evidence path: ~/.local/state/argocd-migration-backup/steps/<step>-<app>/anomaly-report.txt
Ledger row: <ts> in .audit/argocd-migration.tsv
Rollback command: <exact rollback_cmd>
```

---

## 4. Per-step forensic bundle layout

Every step writes its evidence outside Git under `~/.local/state/argocd-migration-backup/steps/<step>-<app>/`. For example, Step 17 for `uptime-kuma` writes to `~/.local/state/argocd-migration-backup/steps/17-uptime-kuma/`.

```text
~/.local/state/argocd-migration-backup/
├── pvc-baseline.txt                 # Phase 0 PVC to PV bindings in home
├── pv-reclaim.txt                   # Phase 0 PV Retain policy audit
├── home-helm-secrets-backup.yaml    # Phase 0 Helm release Secrets (NEVER copy into Git)
├── home-helm-manifest.yaml          # Phase 0 rendered Helm release
├── live-cluster-baseline.txt        # Phase 0 full resource inventory
└── steps/
    └── <step>-<app>/
        ├── pre-diff.txt             # argocd app diff <app> captured before sync
        ├── pre-events.txt           # Pre-existing Warning events baseline before sync
        ├── pre-pods.txt             # Pod names, UIDs, and restart counts before sync
        ├── pre-pvcs.txt             # PVC bindings and annotations before sync
        ├── post-diff.txt            # Residual argocd app diff <app> after sync
        ├── post-argocd.json         # Full argocd app get <app> -o json payload
        ├── post-events.txt          # Namespace and cluster-wide Warning events
        ├── post-pods.txt            # Pod names, UIDs, and restart counts after sync
        ├── post-pvcs.txt            # PVC bindings, Prune=false, and tracking-id after sync
        ├── post-certs-vso.txt       # Cluster-wide Certificate and VaultStaticSecret status
        ├── post-resources.txt       # Services, Ingresses, and IngressRoutes in namespace
        └── anomaly-report.txt       # Automated diff check output (OK or ANOMALY lines)
```

### Capturing a step bundle

Run two read-only invocations of [track-migration-step.sh](../../scripts/track-migration-step.sh) for each step.

1. Before the executor runs `argocd app sync <app>`, capture the pre-sync state.

```bash
scripts/track-migration-step.sh snapshot --pre <step> <app> <namespace>
```

2. Right after the executor runs `argocd app sync <app>`, capture the post-sync state and run baseline checks.

```bash
scripts/track-migration-step.sh snapshot <step> <app> <namespace>
```

The second command preserves `pre-diff.txt` and `pre-events.txt`, diffs `post-events.txt` against `pre-events.txt` (ignoring aged warnings present before sync while catching every new Warning event), compares `post-pods.txt` against `pre-pods.txt`, and compares live `home` PVCs against `~/.local/state/argocd-migration-backup/pvc-baseline.txt`. An exit code of `0` confirms zero baseline anomalies. An exit code of `2` means one or more anomalies tripped and were printed to stderr and `anomaly-report.txt`.

3. For Steps 20 and 21 (`pihole-2` and `pihole-1`), which undergo two planned `Recreate` rollouts during initial cutover, pass `--allow-pod-rollout` on the cutover snapshot and pass explicit `--baseline-pods` and `--baseline-events` on the subsequent hold-window snapshot so post-rollout Pod stability is strictly enforced:

```bash
scripts/track-migration-step.sh snapshot --allow-pod-rollout 20 pihole-2 home
scripts/track-migration-step.sh snapshot \
  --baseline-pods ~/.local/state/argocd-migration-backup/steps/20-pihole-2/post-pods.txt \
  --baseline-events ~/.local/state/argocd-migration-backup/steps/20-pihole-2/pre-events.txt \
  20-hold pihole-2 home
```

### Secret hygiene

Keep `~/.local/state/argocd-migration-backup/` strictly outside the Git repository. Never commit `home-helm-secrets-backup.yaml` or run `kubectl get secret -o yaml` into the repository or into `.audit/argocd-migration.tsv`. The helper script `scripts/track-migration-step.sh` never queries Kubernetes `Secret` objects.

---

## 5. Debugging and triage workflow

When a step fails or the tracker raises a `HALT` alert, follow this three-step triage sequence.

1. **Read the failing ledger row.** Inspect the tail of `.audit/argocd-migration.tsv` to identify the exact step, commit SHA, forensic directory, and rollback command.

```bash
tail -n 5 .audit/argocd-migration.tsv | column -s $'\t' -t
```

2. **Inspect the forensic bundle and live Pod logs.** Open the folder named in the row's `evidence` column and inspect the diff, warnings, and Argo CD status before touching the cluster.

```bash
STEP_DIR="${HOME}/.local/state/argocd-migration-backup/steps/<step>-<app>"
cat "${STEP_DIR}/anomaly-report.txt"
cat "${STEP_DIR}/post-events.txt"
cat "${STEP_DIR}/pre-diff.txt"
cat "${STEP_DIR}/post-pvcs.txt"
cat "${STEP_DIR}/post-certs-vso.txt"
kubectl logs -n <namespace> deploy/<deployment-name> --tail=100
```

3. **Execute the exact rollback command and record the revert.** If the failure cannot be fixed cleanly by an additive Git patch before the hold window expires, run the exact `rollback_cmd` from the failing TSV row (revert Git first so the running `ApplicationSet` cannot recreate the app, for example `git pull --ff-only && git revert <sha> && git push`, then verify non-cascading removal or run `argocd app delete <app> --cascade=false`). For multi-app or Phase 5 failures, follow the master rollback table in [plan.md](./plan.md#9-master-rollback-reference). After rollback completes, capture a verification snapshot (`scripts/track-migration-step.sh snapshot <step>-revert <app> <namespace>`) and append a `revert` row to `.audit/argocd-migration.tsv`.

---

## 6. Kickoff prompt template for launching the live tracker agent

Paste the prompt below when starting the read-only tracker agent alongside the live cutover executor.

```text
Role: Live Cluster Execution Tracker (strictly read-only observer) for the Argo CD v3.4.4 homelab migration.

Read these repository files before doing anything else:
- /mnt/secondary/projects/argocd-config/specs/argocd_migration/spec.md
- /mnt/secondary/projects/argocd-config/specs/argocd_migration/plan.md
- /mnt/secondary/projects/argocd-config/specs/argocd_migration/execution-tracker.md
- /mnt/secondary/projects/argocd-config/scripts/track-migration-step.sh

Hard boundaries:
1. You are strictly read-only against the Kubernetes cluster, Argo CD, Helm, and Git.
2. Allowed cluster commands: kubectl get, kubectl describe, kubectl logs, kubectl get events, argocd app list, argocd app get, argocd app diff, argocd repo list, helm list, helm status, helm get values, helm get manifest, dig, curl.
3. Forbidden commands: any kubectl apply/delete/patch/edit/scale/rollout/exec, any helm install/upgrade/uninstall/rollback, any argocd app sync/delete/rollback, any git commit/push/revert, and any reading or copying of Kubernetes Secret data into Git or the TSV ledger.
4. Only write local forensic bundles under ~/.local/state/argocd-migration-backup/steps/ and append-only rows to .audit/argocd-migration.tsv using scripts/track-migration-step.sh.

Execution loop for every step:
1. Before the executor syncs <app>, run:
   scripts/track-migration-step.sh snapshot --pre <step> <app> <namespace>
   Inspect pre-diff.txt for any unexpected selector, LoadBalancer IP, or PVC change. Log a pre-diff row in .audit/argocd-migration.tsv.
2. After the executor syncs <app>, run:
   scripts/track-migration-step.sh snapshot <step> <app> <namespace>
   Run DNS probes against 192.168.1.53 and 192.168.1.54 and HTTPS probes against the target hostname via 192.168.1.20 when relevant.
3. Check all six anomaly rules in execution-tracker.md Section 3:
   - RULE-1: Longhorn PVC in home changed PV binding or lost Prune=false after adoption.
   - RULE-2: Deployment in home or kube-system had an unexpected Pod restart increase or Pod UID replacement.
   - RULE-3: Any Warning event (FailedMount, BackOff, FailedSync, FailedScheduling, Unhealthy) appeared for the target app or namespace.
   - RULE-4: Any Certificate dropped from READY=True or any VaultStaticSecret reported invalid sync.
   - RULE-5: Any Argo CD Application entered Degraded, Missing, or flapped OutOfSync.
   - RULE-6: Pi-hole VIPs (192.168.1.53, 192.168.1.54) or Traefik VIP (192.168.1.20) failed DNS or TLS probes.
4. If exit code is 0 and probes pass, append a post-sync row. After the hold window (3 minutes standard, 15 to 30 minutes for Step 20 first Pi-hole), re-verify and append a hold-check row.
5. If ANY rule triggers or snapshot exits 2, stop the executor immediately with the HALT alert format in execution-tracker.md Section 3, append an anomaly row with the exact rollback_cmd, and wait for the operator or executor to complete the rollback before logging a revert row.

First action: check whether .audit/argocd-migration.tsv already exists. If it has prior rows, append a start row naming the prior timestamp range and your agent ID. Confirm ~/.local/state/argocd-migration-backup/pvc-baseline.txt exists before Phase 1 begins, then wait for the executor's first step notice.
```
