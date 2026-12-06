# Argo CD stack package upgrade implementation plan

This plan executes [spec.md](./spec.md) on the single live 3-node k3s HA cluster (`v1.35.4+k3s1`, Argo CD `v3.4.4`). Companion documents govern testing and live tracking:

- [test-plan.md](./test-plan.md): offline manifest checks, 7-hop Longhorn pre-render, live SSA dry-runs, and post-step functional probes.
- [findings-log.md](./findings-log.md): pre-implementation review findings and live deviation log.

> [!IMPORTANT]
> **Mandatory Argo CD and k3s HA SME pre-deployment gate.**
> Do not execute Phase 0 cluster mutations or push version bumps to `main` until an Argo CD and k3s HA reviewer audits and approves [spec.md](./spec.md), this plan, [test-plan.md](./test-plan.md), and [findings-log.md](./findings-log.md).

## 1. Execution rules and sync control

All 21 `ApplicationSet`-managed applications plus `root-app` (22 total) currently reconcile from `main`. After commit `7c7a224`, all four `ApplicationSet`s run with `automated` sync, `selfHeal: true`, and `CreateNamespace=true` (`prune: true` on configs, apps, and `headlamp`; `prune: false` on the other 5 controllers).

1. **One package per commit on `main`.** Include regenerated `ARCHITECTURE.md` in every commit (`python3 scripts/generate-architecture.py && python3 scripts/generate-architecture.py --check`) so GitHub Actions does not push a bot commit behind you (`FND-004`).
2. **Per-controller sync hold (`UPG-05`).** [infrastructure-controllers.yaml](../../bootstrap/applicationsets/infrastructure-controllers.yaml) supports optional `"automated": false` (or `"selfHeal": false`) in `infrastructure/controllers/<name>/config.json` via `templatePatch`. Use `"automated": false` in a prep commit before Steps 10 (`vault-secrets-operator`) and 11 (`metallb`) so `selfHeal: true` does not revert your pre-sync JSON patches.
3. **Read-only tracking on every step.** Run [track-migration-step.sh](../../scripts/track-migration-step.sh) before and after every step against `~/.local/state/package-upgrade-backup` and append rows to `.audit/package-upgrade.tsv`. Use `--allow-pod-rollout` for Steps 1 through 11 and `--allow-namespace-rollout` for Longhorn Steps 12 through 18.
4. **Argo CD CLI context (`FND-014`).** When using `argocd --core`, use a kubeconfig context whose default namespace is `argocd`, or log into `argocd.teegeedoubleyou.work`.

## 2. Phase 0: Pre-upgrade backups, tooling, and hygiene

Run these steps before bumping any package version.

### 2.1 Land Phase 0 tooling updates

Commit and push the updated [infrastructure-controllers.yaml](../../bootstrap/applicationsets/infrastructure-controllers.yaml) (per-controller `"automated": false` and `"selfHeal": false` `templatePatch`) and [track-migration-step.sh](../../scripts/track-migration-step.sh) (`--allow-namespace-rollout` and unconditional `Prune=false` PVC checks). Wait for `root-app` to report `Synced` and `Healthy`, and verify all 22 Argo CD `Application`s remain `Synced` and `Healthy`.

### 2.2 Verify cluster baseline and create backup directory

```bash
BACKUP_DIR="${HOME}/.local/state/package-upgrade-backup"
mkdir -p "${BACKUP_DIR}/steps"
chmod 700 "${BACKUP_DIR}"

kubectl get nodes -o wide | tee "${BACKUP_DIR}/nodes.txt"
kubectl get pods -n vault -o wide | tee "${BACKUP_DIR}/vault-pods.txt"
kubectl exec -n vault vault-0 -- vault status | tee "${BACKUP_DIR}/vault-0-status.txt"
kubectl exec -n vault vault-0 -- vault operator raft list-peers | tee "${BACKUP_DIR}/vault-raft-peers.txt"
kubectl get volumes.longhorn.io -n longhorn-system -o wide | tee "${BACKUP_DIR}/longhorn-volumes.txt"
kubectl get pv -o custom-columns=NAME:.metadata.name,CLAIM:.spec.claimRef.name,NS:.spec.claimRef.namespace,RECLAIM:.spec.persistentVolumeReclaimPolicy,STATUS:.status.phase | tee "${BACKUP_DIR}/pv-reclaim.txt"
argocd app list | tee "${BACKUP_DIR}/argocd-apps.txt"
```

Stop if any node is not `Ready`, any Vault pod is sealed or missing Raft quorum, any Longhorn volume is not `attached` and `healthy`, or any Longhorn PV is not `Retain`.

### 2.3 Generate `pvc-baseline.txt` for `track-migration-step.sh`

`track-migration-step.sh` requires `${BACKUP_DIR}/pvc-baseline.txt` in exact `PVC PV SIZE` columns:

```bash
kubectl get pvc -n home \
  -o 'custom-columns=PVC:.metadata.name,PV:.spec.volumeName,SIZE:.spec.resources.requests.storage' \
  > "${BACKUP_DIR}/pvc-baseline.txt"
cat "${BACKUP_DIR}/pvc-baseline.txt"
```

### 2.4 Capture in-cluster snapshots and off-cluster backups

1. Create 6 Longhorn `Snapshot` CRs (`pre-upgrade-bookstack-storage`, `pre-upgrade-bookstack-uploads`, `pre-upgrade-pihole-1`, `pre-upgrade-pihole-2`, `pre-upgrade-scrypted`, `pre-upgrade-uptime-kuma`) against the 6 `home` Longhorn volume names and wait until all 6 report `READYTOUSE=true`:

   ```bash
   kubectl get snapshots.longhorn.io -n longhorn-system
   ```

2. Capture a fresh Vault Raft snapshot and restrict permissions:

   ```bash
   kubectl exec -n vault vault-0 -- vault operator raft snapshot save /tmp/pre-upgrade.snap
   kubectl cp vault/vault-0:/tmp/pre-upgrade.snap "${BACKUP_DIR}/vault-pre-upgrade.snap"
   chmod 600 "${BACKUP_DIR}/vault-pre-upgrade.snap"
   kubectl exec -n vault vault-0 -- rm -f /tmp/pre-upgrade.snap
   ```

3. Export a BookStack MariaDB SQL dump on `192.168.1.6` and save it off-cluster (`chmod 600`).
4. Export off-cluster copies of small stateful app configs so recovery does not depend solely on in-cluster Longhorn snapshots:
   - Copy Uptime Kuma's SQLite database (`kuma.db`) from the running `uptime-kuma` pod to `${BACKUP_DIR}/uptime-kuma-backup/`.
   - Export Pi-hole settings via Teleporter or copy `/etc/pihole` configs from `pihole-1` and `pihole-2` to `${BACKUP_DIR}/pihole-backup/`.
   - Export Scrypted's configuration backup from `/server/volume` to `${BACKUP_DIR}/scrypted-backup/`.

### 2.5 Clean up stale failed job and tag baseline

```bash
kubectl delete job longhorn-uninstall -n longhorn-system --ignore-not-found
git tag -a pre-package-upgrade -m "Baseline before Argo CD stack package upgrades"
```

### 2.6 Run offline pre-flight checks

Execute the full offline suite in [test-plan.md](./test-plan.md#1-static-and-offline-verification-suite), including:

- Post-Phase-6 `helm template` and live SSA dry-runs for `headlamp` (`0.46.0`), `pihole-2` (`2.39.0`), and `pihole-1` (`2.39.0`).
- Offline `helm template` plus container-list, CRD, webhook, and `NetworkPolicy` inspection across all 7 Longhorn hops (`1.7.3` through `1.13.0`).

## 3. Standard single-package commit loop

Repeat this loop for every step unless a step defines an explicit pre-sync hold.

1. Run offline render (`kubectl kustomize` or `helm template`) and live `kubectl apply --server-side --force-conflicts --dry-run=server` per [test-plan.md](./test-plan.md).
2. Capture pre-step snapshot:

   ```bash
   ./scripts/track-migration-step.sh snapshot --pre <step> <app> <namespace> "${HOME}/.local/state/package-upgrade-backup"
   ```

3. Edit the target manifest, regenerate `ARCHITECTURE.md` (`python3 scripts/generate-architecture.py && python3 scripts/generate-architecture.py --check`), commit, and push to `main`.
4. Wait for Argo CD sync and rollout (`kubectl rollout status` with `--timeout=180s` or `--timeout=300s`).
5. Capture post-step snapshot (`--allow-pod-rollout` for Steps 1–11; `--allow-namespace-rollout` for Steps 12–18):

   ```bash
   ./scripts/track-migration-step.sh snapshot --allow-pod-rollout <step> <app> <namespace> "${HOME}/.local/state/package-upgrade-backup"
   ```

6. Run the step's functional probes from [test-plan.md](./test-plan.md) and append one row to `.audit/package-upgrade.tsv`.
7. Hold across at least one 3-minute Argo CD refresh cycle (15 to 30 minutes for `pihole-2` and `pihole-1`) before starting the next step.

## 4. Phase 1: Application workloads (Steps 1 through 7)

### Step 1: `homepage` (`v2.9.1`)

- Edit [apps/homepage/deployment.yaml](../../apps/homepage/deployment.yaml): change `ghcr.io/gethomepage/homepage:latest` to `ghcr.io/gethomepage/homepage:v2.9.1`.
- Verify `kubectl rollout status deploy/homepage -n home --timeout=180s`, check logs for zero `YAMLException` or RBAC errors, verify `https://homepage.teegeedoubleyou.work` returns `HTTP 200`, and confirm cluster and node widgets render.

### Step 2: `headlamp` (`0.46.0`)

- Confirm post-Phase-6 `helm template` and live SSA dry-run pass for `releaseName: headlamp` and `0.46.0` (note `headlamp` runs with `"prune": true`).
- Edit [infrastructure/controllers/headlamp/config.json](../../infrastructure/controllers/headlamp/config.json): bump `targetRevision` from `0.43.0` to `0.46.0`.
- Verify `kubectl rollout status deploy/headlamp -n kube-system --timeout=180s` and `https://headlamp.teegeedoubleyou.work` returns `HTTP 200`.

### Step 3: `uptime-kuma` (`2.5.13`)

- Edit [apps/uptime-kuma/deployment.yaml](../../apps/uptime-kuma/deployment.yaml): change `louislam/uptime-kuma:2` to `louislam/uptime-kuma:2.5.13`.
- Update non-selector `metadata.labels["app.kubernetes.io/version"]` to `"2.5.13"` across `apps/uptime-kuma/deployment.yaml`, `service.yaml`, and `pvc.yaml`.
- Expect brief `Recreate` downtime; wait `kubectl rollout status deploy/uptime-kuma -n home --timeout=180s`. Verify `home-uptime-kuma` keeps its Phase 0 PV binding and existing monitors load at `https://uptime-kuma.teegeedoubleyou.work`.

### Step 4: `bookstack` (`26.9.3`)

- Confirm the Phase 0 MariaDB dump on `192.168.1.6` is readable.
- Edit [apps/bookstack/deployment.yaml](../../apps/bookstack/deployment.yaml): change `solidnerd/bookstack:26.5.1` to `solidnerd/bookstack:26.9.3`.
- Expect brief `Recreate` downtime with two Longhorn RWO PVCs (`bookstack-uploads-pvc`, `bookstack-storage-uploads-pvc`) and startup Laravel migrations; wait `kubectl rollout status deploy/bookstack-web -n home --timeout=180s`.
- Inspect `kubectl logs -n home deploy/bookstack-web` for clean migration completion, confirm both PV bindings match Phase 0, and test OIDC SSO login plus shelves at `https://bookstack.teegeedoubleyou.work`.

### Step 5: `scrypted` (`v0.147.0-noble-full`)

- Edit [apps/scrypted/deployment.yaml](../../apps/scrypted/deployment.yaml): change `koush/scrypted:latest` to `koush/scrypted:v0.147.0-noble-full`.
- Update non-selector `metadata.labels["app.kubernetes.io/version"]` to `"v0.147.0-noble-full"` across `apps/scrypted/deployment.yaml`, `service.yaml`, and `pvc.yaml`.
- Wait `kubectl rollout status deploy/scrypted -n home --timeout=180s`. Verify the pod schedules on `zack-node-01` with `hostNetwork: true`, `home-scrypted` keeps its Phase 0 PV binding, and camera feeds stay live.

### Step 6: `pihole-2` (`2.39.0`, `192.168.1.54`, secondary DNS)

- Confirm post-Phase-6 `helm template` and live SSA dry-run pass for `releaseName: pihole-2` on `2.39.0`, including `extraObjects` PVC `tpl` rendering for `home-pihole-2`.
- Edit [apps/pihole/pihole-2/config.json](../../apps/pihole/pihole-2/config.json): bump `targetRevision` from `2.36.0` to `2.39.0`. Leave `pihole-1` on `2.36.0`.
- Wait `kubectl rollout status deploy/pihole-2 -n home --timeout=300s`.
- Verify UDP and TCP internal (`argocd.teegeedoubleyou.work -> 192.168.1.20`) and external (`cloudflare.com`) DNS against `192.168.1.54`, `/admin/login` `HTTP 200`, unchanged `home-pihole-2` PV binding, and clean FTL logs.
- **Hold 15 to 30 minutes** and run a hold-window snapshot with `--baseline-pods` and `--baseline-events` before Step 7.

### Step 7: `pihole-1` (`2.39.0`, `192.168.1.53`, primary DNS)

- Proceed only after Step 6 passes its hold window and `pihole-1` passes post-Phase-6 `2.39.0` dry-run verification (including `extraObjects` PVC `tpl` rendering for `home-pihole-1`).
- Edit [apps/pihole/pihole-1/config.json](../../apps/pihole/pihole-1/config.json): bump `targetRevision` from `2.36.0` to `2.39.0`.
- Wait `kubectl rollout status deploy/pihole-1 -n home --timeout=300s`, repeat all DNS, UI, PV, and log checks against `192.168.1.53`, and hold 15 to 30 minutes.

## 5. Phase 2: TLS and trust security controllers (Steps 8 and 9)

### Step 8: `cert-manager` (`v1.21.3`)

- Edit [infrastructure/controllers/cert-manager/config.json](../../infrastructure/controllers/cert-manager/config.json): bump `targetRevision` from `v1.20.2` to `v1.21.3`.
- Wait for `cert-manager`, `cert-manager-cainjector`, and `cert-manager-webhook` rollouts (`--timeout=180s`).
- Verify all `Certificate` resources report `READY=True` and `ClusterIssuer/letsencrypt-cluster-issuer` reports `Ready=True`.
- If Argo CD flags obsolete `Role/cert-manager-tokenrequest` and `RoleBinding/cert-manager-tokenrequest` as requiring pruning under `prune: false`, delete both once after confirming health.

### Step 9: `trust-manager` (`v0.26.0`)

- Edit [infrastructure/controllers/trust-manager/config.json](../../infrastructure/controllers/trust-manager/config.json): bump `targetRevision` from `v0.22.1` to `v0.26.0`.
- Wait for `deploy/trust-manager` rollout (`--timeout=180s`) and verify `Synced` and `Healthy`.

## 6. Phase 3: SSA-guarded infrastructure controllers (Steps 10 and 11)

Both controllers require pausing `automated` sync (and `selfHeal: true`) before applying their pre-sync JSON patches.

### Step 10: `vault-secrets-operator` (`2.0.0`, `UPG-01`)

1. Confirm zero HCP CRs exist:

   ```bash
   kubectl get hcpauth,hcpvaultsecretsapp -A
   ```

2. Pause automated sync via Git: add `"automated": false` to [infrastructure/controllers/vault-secrets-operator/config.json](../../infrastructure/controllers/vault-secrets-operator/config.json), commit, and push. Confirm `argocd app get vault-secrets-operator -o json` shows no `spec.syncPolicy.automated` block.
3. Capture pre-step snapshot (`--pre 10 vault-secrets-operator vault-secrets-operator-system`).
4. Inspect live containers on `Deployment/vault-secrets-operator-controller-manager` and confirm the exact array index of `kube-rbac-proxy`:

   ```bash
   kubectl get deploy vault-secrets-operator-controller-manager -n vault-secrets-operator-system \
     -o jsonpath='{range $i,$c := .spec.template.spec.containers[*]}{$i}{": "}{$c.name}{"\n"}{end}'
   ```

5. Validate the JSON patch with `--dry-run=server` before applying live (replace `<IDX>` with the verified index):

   ```bash
   kubectl patch deploy vault-secrets-operator-controller-manager -n vault-secrets-operator-system \
     --type=json -p='[{"op":"remove","path":"/spec/template/spec/containers/<IDX>"}]' \
     --dry-run=server
   kubectl patch deploy vault-secrets-operator-controller-manager -n vault-secrets-operator-system \
     --type=json -p='[{"op":"remove","path":"/spec/template/spec/containers/<IDX>"}]'
   ```

6. Re-run the live VSO `2.0.0` SSA dry-run from [test-plan.md](./test-plan.md) and assert `containers == ['manager']` with zero duplicate `https` port warnings.
7. Update [infrastructure/controllers/vault-secrets-operator/config.json](../../infrastructure/controllers/vault-secrets-operator/config.json): bump `targetRevision` to `"2.0.0"` (keeping `"automated": false` for diff review), regenerate `ARCHITECTURE.md`, commit, and push.
8. Inspect `argocd app diff vault-secrets-operator`, run `argocd app sync vault-secrets-operator`, and wait `kubectl rollout status deploy/vault-secrets-operator-controller-manager -n vault-secrets-operator-system --timeout=180s`.
9. Verify logs, all 4 `VaultStaticSecret` objects (`HEALTHY=True READY=True`), all 4 target Secrets, and confirm `kubectl get vaultstaticsecret -A -o wide` column positions still match [track-migration-step.sh](../../scripts/track-migration-step.sh) (`$4` `HEALTHY`, `$5` `READY`).
10. Remove `"automated": false` from `config.json`, commit, and push to restore `automated: { prune: false, selfHeal: true }`.
11. Once stable, manually delete the 2 obsolete HCP CRDs (`hcpauths.secrets.hashicorp.com`, `hcpvaultsecretsapps.secrets.hashicorp.com`) and 4 obsolete HCP ClusterRoles so `vault-secrets-operator` stays `Synced`.

### Step 11: `metallb` (`0.16.2`, `UPG-02`)

1. Confirm zero BGP objects exist:

   ```bash
   kubectl get bgppeers,bgpadvertisements -n metallb-system
   ```

2. Pause automated sync via Git: add `"automated": false` to [infrastructure/controllers/metallb/config.json](../../infrastructure/controllers/metallb/config.json), commit, and push. Confirm `spec.syncPolicy.automated` is cleared on `Application/metallb`.
3. Capture pre-step snapshot (`--pre 11 metallb metallb-system`).
4. Dump live `DaemonSet/metallb-speaker` to inspect the exact indices of:
   - the 3 legacy FRR containers (`frr`, `reloader`, `frr-metrics`),
   - FRR `initContainers`,
   - FRR `volumes`,
   - `speaker`'s own FRR `volumeMounts` (such as `reloader`), and
   - `speaker`'s own `METALLB_BGP_TYPE` / `FRR_*` env vars.

   ```bash
   kubectl get ds metallb-speaker -n metallb-system -o yaml > "${HOME}/.local/state/package-upgrade-backup/steps/11-metallb/pre-speaker-ds.yaml"
   ```

5. Construct one atomic JSON patch removing those items in reverse index order (or replacing `containers`, `initContainers`, and `volumes` cleanly while keeping `speaker` intact), validate with `kubectl patch ds metallb-speaker -n metallb-system --type=json --dry-run=server`, then apply live.
6. Wait `kubectl rollout status ds/metallb-speaker -n metallb-system --timeout=180s`, confirm all 3 nodes run `1/1 Running`, confirm VIPs `.20`, `.53`, and `.54` answer cleanly, and re-run the live MetalLB `0.16.2` SSA dry-run asserting `containers == ['speaker']`.
7. Update [infrastructure/controllers/metallb/values.yaml](../../infrastructure/controllers/metallb/values.yaml) with:

   ```yaml
   frrk8s:
     enabled: false
   speaker:
     frr:
       enabled: false
   ```

   Update [infrastructure/controllers/metallb/config.json](../../infrastructure/controllers/metallb/config.json) `targetRevision` to `"0.16.2"`, regenerate `ARCHITECTURE.md`, commit, and push.
8. Inspect `argocd app diff metallb`, run `argocd app sync metallb`, and wait for `deploy/metallb-controller` and `ds/metallb-speaker` rollouts (`--timeout=180s`).
9. Verify `IPAddressPool/production`, `L2Advertisement/production`, VIP `.20` HTTPS, and VIPs `.53`/`.54` DNS. Remove obsolete `ConfigMap/metallb-frr-startup` if flagged for pruning.
10. Remove `"automated": false` from `config.json`, commit, and push to restore `automated: { prune: false, selfHeal: true }`.

## 7. Phase 4: Longhorn 7-hop sequential storage upgrade (Steps 12 through 18)

Never skip a minor version and never downgrade a Longhorn minor version in place.

| Step | Hop | `values.yaml` changes | Key extra checks |
| :---: | :--- | :--- | :--- |
| 12 | `1.6.1` -> `1.7.3` | Add `preUpgradeChecker: { jobEnabled: false, upgradeVersionCheck: true }` | Remove legacy manager Services if flagged for pruning |
| 13 | `1.7.3` -> `1.8.2` | None | Verify 9/9 volumes healthy and serialized engine upgrade |
| 14 | `1.8.2` -> `1.9.2` | None | Verify 9/9 volumes healthy and engine compatibility |
| 15 | `1.9.2` -> `1.10.5` | None | Verify 9/9 volumes healthy and k3s CSI pods |
| 16 | `1.10.5` -> `1.11.3` | Keep `v2-data-engine` disabled | Verify V1 volumes healthy |
| 17 | `1.11.3` -> `1.12.2` | None | Verify `v1beta2` CRDs and conversion webhook cleanup |
| 18 | `1.12.2` -> `1.13.0` | Commit pre-verified `networkPolicies` values (`UPG-04`) | Verify `https://longhorn.teegeedoubleyou.work` and cross-node I/O |

### Per-hop execution loop (Steps 12 through 18)

1. Confirm all 3 nodes are `Ready`, all 9 Longhorn volumes (`6` in `home`, `3` in `vault`) report `attached` and `healthy`, zero replica rebuilds are active, and `concurrent-automatic-engine-upgrade-per-node-limit` is `0`:

   ```bash
   kubectl get setting concurrent-automatic-engine-upgrade-per-node-limit -n longhorn-system -o jsonpath='{.value}{"\n"}'
   ```

2. Run live SSA dry-run for `<next>` per [test-plan.md](./test-plan.md).
3. Capture pre-hop snapshot (`--pre <step> longhorn longhorn-system`).
4. Update [infrastructure/controllers/longhorn/config.json](../../infrastructure/controllers/longhorn/config.json) `targetRevision` (plus `values.yaml` on Steps 12 and 18), regenerate `ARCHITECTURE.md`, commit, and push.
5. Wait for `ds/longhorn-manager`, `deploy/longhorn-driver-deployer`, `deploy/longhorn-ui`, and CSI deployments (`csi-attacher`, `csi-provisioner`, `csi-resizer`, `csi-snapshotter`) to roll cleanly across all 3 nodes.
6. Perform serialized per-volume live V1 engine upgrades when needed (at minimum every 1 to 2 minor hops and after Hop 7 `1.13.0`), keeping `concurrent-automatic-engine-upgrade-per-node-limit: 0`:
   - Upgrade the 6 `home` volumes one by one, confirming each stays `attached` and `healthy`.
   - Upgrade the 3 Vault Raft volumes (`data-vault-0`, `data-vault-1`, `data-vault-2`) strictly one volume at a time, running `kubectl exec -n vault vault-0 -- vault status` and `vault operator raft list-peers` between each volume.
7. Run post-hop snapshot with `--allow-namespace-rollout`:

   ```bash
   ./scripts/track-migration-step.sh snapshot --allow-namespace-rollout <step> longhorn longhorn-system "${HOME}/.local/state/package-upgrade-backup"
   ```

8. Delete any obsolete removed Longhorn Services flagged for pruning once the hop settles, verify `argocd/longhorn` is `Synced` and `Healthy`, verify all 6 stateful `home` apps respond, log the row in `.audit/package-upgrade.tsv`, and hold at least one 3-minute refresh cycle before the next hop.

## 8. Phase 5 (Optional): Out-of-band Argo CD upgrade

Only after Phases 1 through 4 complete and soak cleanly:

1. Back up `argocd-cm`, `argocd-rbac-cm`, `argocd-cmd-params-cm`, and all `Application`, `ApplicationSet`, and `AppProject` CRs to `${BACKUP_DIR}/argocd-backup/`.
2. Upgrade Argo CD sequentially (`v3.4.4 -> v3.5.10 -> v3.6.4`), re-applying the `FND-016` `EndpointSlice` exclusion override on `argocd-cm` if the upstream install manifest resets `argocd-cm`.
3. Verify all 22 `Application`s (`root-app` plus 21 `ApplicationSet` applications) remain `Synced` and `Healthy` with zero `ExcludedResourceWarning`s.
