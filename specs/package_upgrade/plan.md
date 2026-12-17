# Argo CD stack and k3s HA package upgrade implementation plan

This runbook executes [spec.md](./spec.md) in independent stopping waves (**Wave 0 through Wave 6B**) on the single live 3-node k3s HA cluster (`v1.35.4+k3s1`, Argo CD `v3.4.4`). Companion documents:

- [spec.md](./spec.md): target versions and risk register (`UPG-01` through `UPG-13`).
- [upgrade-flow.md](./upgrade-flow.md): standalone Mermaid flow diagram of all 22 steps, waves, and safe parking states.
- [test-plan.md](./test-plan.md): offline checks, `argocd appset generate`, 7-hop Longhorn pre-render, live SSA dry-runs, and runtime probes.
- [findings-log.md](./findings-log.md): pre-implementation review plus SME audit findings (`PFND-001` through `PFND-015`) and live deviation log.

Four workloads already upgraded on `main` (`b567a0b`) are excluded from execution and retained as regression probes: `pihole-2` (`2.39.0`), `pihole-1` (`2.39.0`), `uptime-kuma` (`2.5.13`), and `scrypted` (`v0.147.0-noble-full`).

## 1. Execution rules and sync control

1. **One package per commit on `main`.** Include regenerated `ARCHITECTURE.md` in every commit (`python3 scripts/generate-architecture.py && python3 scripts/generate-architecture.py --check`) so GitHub Actions does not push a bot commit behind you (`FND-004`).
2. **Per-controller sync hold (`UPG-05`).** [infrastructure-controllers.yaml](../../bootstrap/applicationsets/infrastructure-controllers.yaml) omits `spec.syncPolicy.automated` from its base `template` and emits it inside `templatePatch` only when `"automated"` is not `false`. Use `"automated": false` in a prep commit before Wave 3A (VSO) and Wave 3B (MetalLB) so `selfHeal: true` does not revert pre-sync JSON patches.
3. **Prune obsolete objects before final clean snapshots (`H-2`).** On `prune: false` controllers (Steps 4, 6, 7, 8–14), verify upgraded pods are `Ready` and healthy, manually delete confirmed-obsolete objects flagged as `OutOfSync (Requires Pruning)`, and **then** run the final clean [track-migration-step.sh](../../scripts/track-migration-step.sh) snapshot so `track-migration-step.sh` exits `0`.
4. **Pause only at safe parking states.** Never park indefinitely inside the three non-stop transit zones: mid-SSA patch windows (Wave 3A/3B), Longhorn `1.7.3–1.10.5` (Wave 4A), or mixed-version k3s nodes (Wave 6A/6B).
5. **Argo CD CLI context (`FND-014`).** When using `argocd --core`, use a kubeconfig context whose default namespace is `argocd`, or log into `argocd.teegeedoubleyou.work`.

## 2. Wave 0: Pre-flight hardening, audits, and backups (Safe park)

Complete every check in Wave 0 before starting Wave 1. You may pause indefinitely after Wave 0.

### 2.1 Land the `infrastructure-controllers.yaml` refactor and verify `root-app`

Commit and push the refactored [infrastructure-controllers.yaml](../../bootstrap/applicationsets/infrastructure-controllers.yaml) (removing `automated: null` ambiguity; note `track-migration-step.sh` already landed on `main` in `6285ba6`). Verify `root-app` and all 22 Argo CD `Application`s remain `Synced` and `Healthy`, and verify `"automated": false` offline with `argocd appset generate` per [test-plan.md](./test-plan.md#11-repository-manifest-appset-and-floating-tag-checks).

### 2.2 Verify cluster baseline, `open-iscsi`, and Longhorn replica count

```bash
BACKUP_DIR="${HOME}/.local/state/package-upgrade-backup"
mkdir -p "${BACKUP_DIR}/steps" "${BACKUP_DIR}/k3s-audit"
chmod 700 "${BACKUP_DIR}"

kubectl get nodes -o wide | tee "${BACKUP_DIR}/nodes.txt"
kubectl get pods -n vault -o wide | tee "${BACKUP_DIR}/vault-pods.txt"
kubectl exec -n vault vault-0 -- vault status | tee "${BACKUP_DIR}/vault-0-status.txt"
kubectl exec -n vault vault-0 -- vault operator raft list-peers | tee "${BACKUP_DIR}/vault-raft-peers.txt"
kubectl get volumes.longhorn.io -n longhorn-system -o custom-columns=NAME:.metadata.name,STATE:.status.state,ROBUSTNESS:.status.robustness,REPLICAS:.spec.numberOfReplicas,ENGINE:.status.currentImage | tee "${BACKUP_DIR}/longhorn-volumes.txt"
kubectl get setting node-drain-policy concurrent-automatic-engine-upgrade-per-node-limit -n longhorn-system -o custom-columns=NAME:.metadata.name,VALUE:.value | tee "${BACKUP_DIR}/longhorn-settings.txt"
kubectl get pv -o custom-columns=NAME:.metadata.name,CLAIM:.spec.claimRef.name,NS:.spec.claimRef.namespace,RECLAIM:.spec.persistentVolumeReclaimPolicy,STATUS:.status.phase | tee "${BACKUP_DIR}/pv-reclaim.txt"
argocd app list | tee "${BACKUP_DIR}/argocd-apps.txt"
```

On all 3 nodes (`zack-node-01`, `zack-node-02`, `zack-node-03`), verify `open-iscsi` is **not** `2.1.12` (Longhorn `#13733`):

```bash
dpkg -l open-iscsi | grep open-iscsi
```

Stop if any node is not `Ready`, any Vault pod is sealed or missing Raft quorum, any Longhorn volume has `REPLICAS < 2` or is not `attached`/`healthy`, any Longhorn PV is not `Retain`, or any host runs `open-iscsi 2.1.12`.

### 2.3 Generate `home` and `vault` PVC baselines

```bash
kubectl get pvc -n home \
  -o 'custom-columns=PVC:.metadata.name,PV:.spec.volumeName,SIZE:.spec.resources.requests.storage' \
  > "${BACKUP_DIR}/pvc-baseline.txt"
kubectl get pvc -n vault \
  -o 'custom-columns=PVC:.metadata.name,PV:.spec.volumeName,SIZE:.spec.resources.requests.storage' \
  > "${BACKUP_DIR}/pvc-baseline-vault.txt"
cat "${BACKUP_DIR}/pvc-baseline.txt" "${BACKUP_DIR}/pvc-baseline-vault.txt"
```

### 2.4 Audit k3s service files, `k3s.service.env`, and `HelmChartConfig/traefik` (`C-2`)

1. Inspect live k3s HelmChart and HelmChartConfig objects:

   ```bash
   kubectl get helmchart,helmchartconfig -A -o yaml > "${BACKUP_DIR}/k3s-audit/helmcharts.yaml"
   ```

   Check whether `HelmChartConfig/traefik` defines legacy v39 top-level `service.type`, `service.loadBalancerIP`, `service.externalIPs`, or `service.externalTrafficPolicy` keys (which Traefik chart `v40.x` silently ignores unless moved under `service.spec.*`).
2. On **all 3 nodes** (`zack-node-01..03`), inspect `/etc/systemd/system/k3s.service`, `/etc/systemd/system/k3s.service.env`, `/etc/rancher/k3s/config.yaml`, and `/var/lib/rancher/k3s/server/manifests/*`. Save redacted copies into `${BACKUP_DIR}/k3s-audit/`. Record whether `--disable-network-policy` is set (for Wave 4B `1.13.0` NetworkPolicies) and confirm all flags (`--disable=servicelb`, `--tls-san`, `K3S_TOKEN`, `K3S_URL` / `--cluster-init`) are migrated into `/etc/rancher/k3s/config.yaml` before Wave 6A.

### 2.5 Capture snapshots, off-cluster backups, and `etcd` snapshot

1. Create 6 Longhorn `Snapshot` CRs (`pre-upgrade-bookstack-storage`, `pre-upgrade-bookstack-uploads`, `pre-upgrade-pihole-1`, `pre-upgrade-pihole-2`, `pre-upgrade-scrypted`, `pre-upgrade-uptime-kuma`) and wait until all 6 report `READYTOUSE=true`.
2. Capture a Vault Raft snapshot (`chmod 600`), BookStack MariaDB SQL dump on `192.168.1.6` (`chmod 600`), and off-cluster copies of small stateful app data (Uptime Kuma `kuma.db`, Pi-hole Teleporter or `/etc/pihole`, Scrypted `/server/volume` config backup).
3. On `zack-node-03`, save an on-demand `etcd` snapshot and back up `/var/lib/rancher/k3s/server/token` off-cluster (`chmod 600`):

   ```bash
   sudo k3s etcd-snapshot save --name pre-package-upgrade
   sudo k3s etcd-snapshot list
   ```

4. Delete stale `job.batch/longhorn-uninstall` and tag `main`:

   ```bash
   kubectl delete job longhorn-uninstall -n longhorn-system --ignore-not-found
   git tag -a pre-package-upgrade -m "Baseline before multi-wave package and k3s upgrades"
   ```

5. Run the offline pre-render suite in [test-plan.md](./test-plan.md#1-static-and-offline-verification-suite) (post-Phase-6 `headlamp` `0.46.0` plus all 7 Longhorn hops and `1.13.0` `NetworkPolicy` inspection).

## 3. Wave 1: Remaining application workloads (Steps 1 through 3 — Safe park after each step)

Standard single-package commit loop: offline check -> `--pre` snapshot -> edit + regenerate `ARCHITECTURE.md` + commit/push -> wait rollout -> `--allow-pod-rollout` snapshot -> functional probes -> log `.audit/package-upgrade.tsv` -> 3-minute hold.

- **Step 1 (`homepage` `v2.9.1`):** Update `apps/homepage/deployment.yaml` image from `ghcr.io/gethomepage/homepage:latest` to `ghcr.io/gethomepage/homepage:v2.9.1`. Verify `kubectl rollout status deploy/homepage -n home --timeout=180s`, zero `YAMLException`/RBAC errors, `https://homepage.teegeedoubleyou.work` `HTTP 200`, cluster/node widgets render, and `grep -rnE 'image:.*(:latest|:2(["[:space:]]|$))' apps/` returns empty.
- **Step 2 (`headlamp` `0.46.0`):** Confirm post-Phase-6 `helm template` and live SSA dry-run pass for `releaseName: headlamp`. Bump `infrastructure/controllers/headlamp/config.json` `targetRevision` from `0.43.0` to `0.46.0`. Verify `deploy/headlamp` rolls in `kube-system`, OIDC/PKCE login works, and `https://headlamp.teegeedoubleyou.work` returns `HTTP 200`.
- **Step 3 (`bookstack` `26.9.3`):** Confirm Wave 0 MariaDB dump is readable. Update `apps/bookstack/deployment.yaml` image from `solidnerd/bookstack:26.5.1` to `solidnerd/bookstack:26.9.3`. Expect brief `Recreate` downtime (`--timeout=180s`), inspect `kubectl logs -n home deploy/bookstack-web` for clean Laravel migrations, verify both PV bindings, and test OIDC SSO plus shelves at `https://bookstack.teegeedoubleyou.work`.

## 4. Wave 2: TLS and trust security controllers (Steps 4 and 5 — Safe park)

- **Step 4 (`cert-manager` `v1.21.3`):** Bump `infrastructure/controllers/cert-manager/config.json` `targetRevision` from `v1.20.2` to `v1.21.3`. Wait for `cert-manager`, `cainjector`, and `webhook` rollouts (`--timeout=180s`). Verify all `Certificate` resources are `READY=True` and `ClusterIssuer/letsencrypt-cluster-issuer` is `Ready=True`. Delete obsolete `Role/cert-manager-tokenrequest` and `RoleBinding/cert-manager-tokenrequest` if flagged under `prune: false`, **then** capture the final clean `--allow-pod-rollout` snapshot (`H-2`).
- **Step 5 (`trust-manager` `v0.26.0`):** Bump `infrastructure/controllers/trust-manager/config.json` `targetRevision` from `v0.22.1` to `v0.26.0`. Wait for `deploy/trust-manager` (`--timeout=180s`), verify `ValidatingWebhookConfiguration/trust-manager` has a populated CA bundle and `kubectl get bundles.trust.cert-manager.io` is clean (`H-3`), and capture the post-step snapshot.

## 5. Wave 3A and Wave 3B: SSA-guarded controllers (Steps 6 and 7)

Complete each wave in one sitting (non-stop between JSON patch and chart sync); safe to park once synced and auto-sync is restored.

### Wave 3A — Step 6: `vault-secrets-operator` (`1.4.0` -> `2.0.0`, `UPG-01`)

1. Confirm `kubectl get hcpauth,hcpvaultsecretsapp -A` returns empty.
2. Add `"automated": false` to `infrastructure/controllers/vault-secrets-operator/config.json`, commit, and push. Confirm `argocd app get vault-secrets-operator -o json` has no `spec.syncPolicy.automated` block.
3. Capture `--pre 06 vault-secrets-operator vault-secrets-operator-system`.
4. Confirm the container index of `kube-rbac-proxy`, validate the JSON patch with `--dry-run=server`, then apply live:

   ```bash
   kubectl get deploy vault-secrets-operator-controller-manager -n vault-secrets-operator-system \
     -o jsonpath='{range $i,$c := .spec.template.spec.containers[*]}{$i}{": "}{$c.name}{"\n"}{end}'
   kubectl patch deploy vault-secrets-operator-controller-manager -n vault-secrets-operator-system \
     --type=json -p='[{"op":"remove","path":"/spec/template/spec/containers/<IDX>"}]' --dry-run=server
   kubectl patch deploy vault-secrets-operator-controller-manager -n vault-secrets-operator-system \
     --type=json -p='[{"op":"remove","path":"/spec/template/spec/containers/<IDX>"}]'
   ```

5. Re-run live VSO `2.0.0` SSA dry-run asserting `containers == ['manager']` with zero duplicate `https` warnings.
6. Bump `targetRevision` to `"2.0.0"` (keeping `"automated": false`), regenerate `ARCHITECTURE.md`, commit, push, inspect `argocd app diff vault-secrets-operator`, and run `argocd app sync vault-secrets-operator`.
7. Verify `deploy/vault-secrets-operator-controller-manager` (`1/1 Running`), all 4 `VaultStaticSecret` objects (`HEALTHY=True READY=True`), `-o wide` column positions (`$4` `HEALTHY`, `$5` `READY`), and all 4 target Secrets.
8. Delete the 2 obsolete HCP CRDs and 4 obsolete HCP ClusterRoles so `vault-secrets-operator` reports `Synced` (`H-2`), capture the clean `--allow-pod-rollout` snapshot, then remove `"automated": false` from `config.json`, commit, and push.

### Wave 3B — Step 7: `metallb` (`0.15.3` -> `0.16.2`, `UPG-02`)

1. Confirm `kubectl get bgppeers,bgpadvertisements -n metallb-system` returns empty.
2. Add `"automated": false` to `infrastructure/controllers/metallb/config.json`, commit, and push. Confirm `spec.syncPolicy.automated` is absent.
3. Capture `--pre 07 metallb metallb-system` and dump live `DaemonSet/metallb-speaker` to `${BACKUP_DIR}/steps/07-metallb/pre-speaker-ds.yaml`.
4. Build one atomic JSON patch removing the 3 FRR containers (`frr`, `reloader`, `frr-metrics`), FRR `initContainers`, FRR `volumes`, and `speaker`'s own FRR `volumeMounts` and `METALLB_BGP_TYPE` / `FRR_*` env vars. Validate with `--dry-run=server`, apply live, wait `kubectl rollout status ds/metallb-speaker -n metallb-system --timeout=180s` (`1/1 Running` on all 3 nodes), verify VIPs `.20`, `.53`, and `.54`, and run live MetalLB `0.16.2` SSA dry-run asserting `containers == ['speaker']`.
5. Update `infrastructure/controllers/metallb/values.yaml` (`frrk8s: { enabled: false }`, `speaker: { frr: { enabled: false } }`) and `config.json` (`targetRevision: "0.16.2"`), regenerate `ARCHITECTURE.md`, commit, push, inspect `argocd app diff metallb`, and run `argocd app sync metallb`.
6. Verify `metallb-controller`, `metallb-speaker` (`3/3`), `IPAddressPool/production`, `L2Advertisement/production`, VIP `.20` HTTPS, and VIPs `.53`/`.54` DNS.
7. Delete obsolete `ConfigMap/metallb-frr-startup` if flagged for pruning (`H-2`), capture the clean `--allow-pod-rollout` snapshot, then remove `"automated": false` from `config.json`, commit, and push.

## 6. Wave 4A and Wave 4B: Longhorn 7-hop storage upgrade (Steps 8 through 14)

- **Wave 4A (Steps 8–12: `1.6.1 -> 1.7.3 -> 1.8.2 -> 1.9.2 -> 1.10.5 -> 1.11.3`):** **Strict non-stop transit zone** across `1.7.3–1.10.5`; **`1.11.3` is the first safe parking state** (supports K8s `1.35` and `1.36`).
- **Wave 4B (Steps 13–14: `1.11.3 -> 1.12.2 -> 1.13.0`):** **`1.12.2` is an optional safe parking state** (supports K8s `1.34–1.37`, already enables the 6 internal `NetworkPolicy` objects per `PFND-016`; `1.11.3` is the last `NetworkPolicy`-free hop); **`1.13.0`** is the final target.

| Step | Wave | Hop | `values.yaml` changes | Mandatory engine / hygiene checkpoint |
| :---: | :---: | :--- | :--- | :--- |
| 8 | 4A | `1.6.1 -> 1.7.3` | Set `preUpgradeChecker: { jobEnabled: false, upgradeVersionCheck: true }` | Delete legacy removed manager Services before clean snapshot |
| 9 | 4A | `1.7.3 -> 1.8.2` | None | **Serialized V1 engine upgrade** (all 9 vols, 1 Vault vol at a time) |
| 10 | 4A | `1.8.2 -> 1.9.2` | None | Check `EngineImage` `cliAPIMinVersion` / `incompatible` |
| 11 | 4A | `1.9.2 -> 1.10.5` | None | Reset legacy `spec.conversion` to `None` on the 5 Webhook CRDs before sync and prune `Service/longhorn-conversion-webhook` (`PFND-017`); **Serialized V1 engine upgrade** using `default-engine-image` (`docker.io/longhornio/...`, all 9 vols, 1 Vault vol at a time) |
| 12 | 4A | `1.10.5 -> 1.11.3` | Keep `v2-data-engine` disabled | Check `EngineImage`; **Safe parking state (`1.11.3`)** |
| 13 | 4B | `1.11.3 -> 1.12.2` | Commit pre-verified `networkPolicies` values (`UPG-04`, `PFND-016`) | **Serialized V1 engine upgrade**; **Optional safe parking state (`1.12.2`)** |
| 14 | 4B | `1.12.2 -> 1.13.0` | None (inherits Step 13 `networkPolicies` values) | **Final serialized V1 engine upgrade**; verify Traefik -> `longhorn-frontend` |

### Per-hop loop (Steps 8 through 14)

1. Confirm all 3 nodes are `Ready`, all 9 Longhorn volumes are `attached` and `healthy` with `numberOfReplicas >= 2`, zero rebuilds are active, and `concurrent-automatic-engine-upgrade-per-node-limit` is `0`.
2. Inspect `EngineImage` API compatibility:

   ```bash
   kubectl get engineimage -n longhorn-system \
     -o custom-columns=NAME:.metadata.name,IMAGE:.spec.image,STATE:.status.state,INCOMPATIBLE:.status.incompatible,CLI_API:.status.cliAPIVersion,CLI_MIN:.status.cliAPIMinVersion
   ```

3. Run live SSA dry-run for `<next>`, capture `--pre <step> longhorn longhorn-system`, bump `config.json` (plus `values.yaml` on Steps 8 and 13), regenerate `ARCHITECTURE.md`, commit, and push.
4. Wait for `ds/longhorn-manager`, `deploy/longhorn-driver-deployer`, `deploy/longhorn-ui`, and CSI deployments to roll across all 3 nodes.
5. On mandatory engine-upgrade hops (Steps 9, 11, 13, 14, or whenever active engines approach `cliAPIMinVersion`), keep `concurrent-automatic-engine-upgrade-per-node-limit: 0` and run serialized per-volume live V1 engine upgrades (6 `home` volumes one by one, then `data-vault-0`, `data-vault-1`, `data-vault-2` strictly one volume at a time with `vault status` and `vault operator raft list-peers` between each).
6. Delete confirmed-obsolete removed Longhorn Services if flagged under `prune: false` (`H-2`), **then** run `./scripts/track-migration-step.sh snapshot --allow-namespace-rollout <step> longhorn longhorn-system "${HOME}/.local/state/package-upgrade-backup"`, verify `vault` PVCs against `${BACKUP_DIR}/pvc-baseline-vault.txt`, and log the step in `.audit/package-upgrade.tsv`.

## 7. Wave 5A and Wave 5B: Argo CD control plane (Steps 15 and 16 — Safe park after each wave)

Mandatory prerequisite before Wave 6B (`UPG-12`, `UPG-13`).

1. Back up live Argo CD ConfigMaps and CRs:

   ```bash
   mkdir -p "${BACKUP_DIR}/argocd-backup"
   kubectl get cm argocd-cm argocd-rbac-cm argocd-cmd-params-cm -n argocd -o yaml > "${BACKUP_DIR}/argocd-backup/configmaps.yaml"
   kubectl get applications,applicationsets,appprojects -n argocd -o yaml > "${BACKUP_DIR}/argocd-backup/crs.yaml"
   ```

2. **Wave 5A — Step 15 (`v3.4.4 -> v3.5.10`, Helm 3 -> Helm 4 transition):**
   - Apply using Server-Side Apply (`C-1`):

     ```bash
     kubectl apply -n argocd --server-side --force-conflicts \
       -f https://raw.githubusercontent.com/argoproj/argo-cd/v3.5.10/manifests/install.yaml
     ```

   - Immediately restore custom keys in `argocd-cm` (`FND-016` `EndpointSlice` override), `argocd-cmd-params-cm` (`server.insecure: "true"`), and `argocd-rbac-cm`, then restart `argocd-server`:

     ```bash
     kubectl rollout restart deploy/argocd-server -n argocd
     kubectl rollout status deploy/argocd-server deploy/argocd-repo-server deploy/argocd-applicationset-controller -n argocd --timeout=180s
     kubectl rollout status statefulset/argocd-application-controller -n argocd --timeout=180s
     ```

   - Verify `https://argocd.teegeedoubleyou.work` returns `HTTP 200` (no `307` loop), verify `oci://quay.io/jetstack/charts/*` pulls cleanly under Helm 4, and inspect `argocd app diff` across all 8 Helm-based Applications for unexpected Helm 4 render diffs. **Safe parking state** (`v3.5.10` already supports Kubernetes `1.36`).
3. **Wave 5B — Step 16 (`v3.5.10 -> v3.6.4`):**
   - Repeat the exact `--server-side --force-conflicts` apply, ConfigMap restoration (`argocd-cm`, `argocd-cmd-params-cm`, `argocd-rbac-cm`), `deploy/argocd-server` restart, and `22/22` `Synced / Healthy` verification. **Safe parking state**.

## 8. Wave 6A and Wave 6B: Rolling 3-node k3s HA upgrade (Steps 17 through 22)

- **Wave 6A (Steps 17–19, recommended de-risking wave):** `v1.35.4+k3s1 -> v1.35.11+k3s1` (`zack-node-03 -> zack-node-02 -> zack-node-01`). Validates `/etc/rancher/k3s/config.yaml`, node drains, and **bundled Traefik chart `v40.x`** while staying on Kubernetes `1.35`. **Safe long-term parking state** once all 3 nodes complete.
- **Wave 6B (Steps 20–22, minor upgrade):** `v1.35.11+k3s1 -> v1.36.7+k3s1` (`zack-node-03 -> zack-node-02 -> zack-node-01`). **Non-stop across all 3 nodes** once `zack-node-03` starts.

### 8.1 Pre-wave hard gate (run before Wave 6A and again before Wave 6B)

1. Confirm Longhorn is on `>= 1.11.3` (`1.12.2` or `1.13.0`), Argo CD is on `>= v3.5.10` (`v3.6.4`), all 9 Longhorn volumes report `attached`, `healthy`, and `numberOfReplicas >= 2`, and `Vault` is `3/3` unsealed.
2. Confirm all per-node k3s flags (`disable: [servicelb]`, `tls-san`, `token`, `cluster-init` / `server`) live in `/etc/rancher/k3s/config.yaml` on all 3 nodes (`C-2`, so `get.k3s.io` overwriting `k3s.service` and `k3s.service.env` cannot drop any flag or token).
3. If Wave 0 found legacy `service.*` keys in `HelmChartConfig/traefik`, apply the updated `service.spec.*` `HelmChartConfig/traefik` in lockstep with Wave 6A (`C-2`).
4. Take a fresh `etcd` snapshot on `zack-node-03`:

   ```bash
   sudo k3s etcd-snapshot save --name pre-k3s-<TARGET_VERSION>
   sudo k3s etcd-snapshot list
   ```

### 8.2 Per-node rolling procedure (execute `zack-node-03` -> `zack-node-02` -> `zack-node-01` last)

For each `<NODE>` with `<TARGET_VERSION>` (`v1.35.11+k3s1` in Wave 6A; `v1.36.7+k3s1` in Wave 6B):

1. Verify pre-drain health and **Pi-hole pod placement** (`H-1`):

   ```bash
   kubectl get nodes -o wide
   kubectl get pods -n home -l 'app in (pihole-1,pihole-2)' -o wide
   kubectl get volumes.longhorn.io -n longhorn-system -o wide
   kubectl exec -n vault vault-0 -- vault operator raft list-peers
   ```

   If both `pihole-1` and `pihole-2` are currently on `<NODE>`, reschedule one cleanly to another node first so DNS stays redundant during drain.
2. Cordon `<NODE>`, then gracefully delete only `<NODE>`'s single Vault pod (`PodDisruptionBudget/vault` sets `maxUnavailable: 0`, so Eviction API blocks `kubectl drain`; deleting the active Vault pod sends `SIGTERM` for clean Raft leader handoff while keeping all Longhorn PDBs protected during `drain`, `PFND-018`):

   ```bash
   kubectl cordon <NODE>
   kubectl delete pod <vault-pod-on-node> -n vault --wait=true
   ```

   Confirm the remaining 2 Vault pods hold active 2/3 Raft quorum before draining.
3. Drain `<NODE>` (`kubectl drain` preserves Longhorn PDB protection):

   ```bash
   kubectl drain <NODE> --ignore-daemonsets --delete-emptydir-data --timeout=300s
   ```

   *(Never delete a Longhorn `instance-manager` PDB while a volume is still attached to `<NODE>`. On `zack-node-01`, expect brief `scrypted` downtime.)*
4. SSH into `<NODE>` and upgrade k3s (with all flags already in `/etc/rancher/k3s/config.yaml`):

   ```bash
   curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION="<TARGET_VERSION>" sh -
   sudo systemctl status k3s --no-pager
   k3s --version
   ```

5. Confirm `<NODE>` rejoins `Ready` on `<TARGET_VERSION>` and uncordon:

   ```bash
   kubectl get nodes -o wide
   kubectl uncordon <NODE>
   ```

6. Wait for full convergence before touching the next node:
   - `kubectl get nodes` shows `3/3 Ready`.
   - `kubectl get pods -n kube-system | grep -E 'svclb|klipper'` returns empty.
   - `vault` returns to `3/3 Running` and `3/3` unsealed Raft peers.
   - All `9/9` Longhorn volumes finish rebuilding to `healthy` (zero degraded replicas) and both `home` and `vault` PVCs match Wave 0 bindings.
   - `cloudflare-kubernetes-gateway` remains `Running`.
   - Dual Pi-hole DNS (`.53`, `.54`) and all 16 HTTPS endpoints pass.
   - Append one row to `.audit/package-upgrade.tsv`.

### 8.3 Post-Wave-6A and Post-Wave-6B completion

1. Run Section 3.5 probes in [test-plan.md](./test-plan.md) confirming bundled Traefik chart `v40.x` (`v3.7.19` in Wave 6B), `scrypted` `1/1 Running` on `zack-node-01`, and `22/22` Argo CD `Synced / Healthy`.
2. Save a post-wave `etcd` snapshot (`sudo k3s etcd-snapshot save --name post-k3s-<TARGET_VERSION>`).
3. Soak 24 to 72 hours after Wave 6B.
