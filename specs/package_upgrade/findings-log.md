# Package upgrade findings and resolution log

This document records pre-implementation review findings, independent k3s HA and Argo CD v3 SME audit findings, and live execution deviations for [spec.md](./spec.md), [plan.md](./plan.md), and [test-plan.md](./test-plan.md) on the homelab k3s HA cluster.

## 1. Purpose and scope

Live upgrades use two separate records:

| Record | Location | Purpose | Updated when |
| :--- | :--- | :--- | :--- |
| Execution ledger | `.audit/package-upgrade.tsv` | Append-only TSV log of every step checkpoint, snapshot path, anomaly alert, and rollback command. | At every checkpoint of every step (`baseline`, `pre-diff`, `post-sync`, `hold-check`, `anomaly`, `revert`). |
| Findings log | `specs/package_upgrade/findings-log.md` | Durable engineering record of gaps between written docs and live cluster behavior, live resolutions, and permanent back-ports. | Whenever live behavior diverges from written docs, requires an undocumented fix, breaks a check, or triggers a halt or rollback. |

### Numbering, severity, and status

- Number findings sequentially as `PFND-NNN`. Pre-implementation review and SME audit findings occupy `PFND-001` through `PFND-015`. Live execution findings start at `PFND-016`.
- Severity levels: `Critical`, `High`, `Medium`, `Low`.
- Status states: `Open`, `Resolved (back-port pending)`, `Closed (back-ported)`.
- Secret hygiene: never paste Kubernetes `Secret` data, base64 payloads, Vault tokens, AWS KMS keys, TLS private keys, Cloudflare tokens, OIDC client secrets, or admin passwords. Replace sensitive values with `<REDACTED>`.

## 2. Summary index

| ID | Stage | Wave / Step | App / Component | Severity | Summary | Back-port target | Status |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `PFND-001` | Pre-implementation | Wave 0 and Wave 3A–3B / Steps 6, 7 | `infrastructure-controllers`, `vso`, `metallb` | `Critical` | Commit `7c7a224` enabled `selfHeal: true` on `infrastructure-controllers` with no per-app sync pause mechanism. | `bootstrap/applicationsets/infrastructure-controllers.yaml`, `spec.md`, `plan.md` | `Closed (back-ported)` |
| `PFND-002` | Pre-implementation | Wave 4A–4B / Steps 8–14 | `longhorn`, `vault` | `Critical` | `concurrent-automatic-engine-upgrade-per-node-limit: 1` caps per node, risking simultaneous upgrade of all 3 Vault Raft volumes. | `spec.md`, `plan.md` | `Closed (back-ported)` |
| `PFND-003` | Pre-implementation | Wave 3B / Step 7 | `metallb` | `Critical` | `UPG-02` pre-sync patch on `DaemonSet/metallb-speaker` omitted stripping `speaker`'s own FRR `volumeMounts` and env vars. | `spec.md`, `plan.md` | `Closed (back-ported)` |
| `PFND-004` | Pre-implementation | Wave 0 and Wave 4 / Steps 8–14 | `track-migration-step.sh` | `High` | `--allow-pod-rollout` failed on `longhorn-system` (`csi-*`, `engine-image-*`, `instance-manager-*`), and missing `pvc-baseline.txt` skipped `Prune=false` checks. | `scripts/track-migration-step.sh`, `spec.md`, `plan.md` | `Closed (back-ported)` |
| `PFND-005` | Pre-implementation | Wave 1 / Step 2 | `headlamp`, `pihole-1`, `pihole-2` | `High` | Phase 6 migration (`6df9cee`) renamed `home-headlamp` to `headlamp` and enabled `prune: true` (`pihole` subsequently upgraded in `573b2f5`/`ec04e9c`). | `spec.md`, `plan.md`, `test-plan.md` | `Closed (back-ported)` |
| `PFND-006` | Pre-implementation | Wave 0 and Wave 4 / Steps 8–14 | `longhorn` | `High` | Hops 2–6 were unrendered pre-flight, Hop 7 `NetworkPolicy` was reactive, and Wave 0 lacked off-cluster backups for small stateful apps. | `spec.md`, `plan.md`, `test-plan.md` | `Closed (back-ported)` |
| `PFND-007` | Pre-implementation | Wave 1 / Step 3 | `uptime-kuma`, `bookstack`, `scrypted` | `Medium` | Floating-tag regex missed unquoted `louislam/uptime-kuma:2` (`uptime-kuma`/`scrypted` later upgraded in `6b33641`/`b567a0b`); BookStack `Recreate` timeout missing. | `spec.md`, `plan.md`, `test-plan.md` | `Closed (back-ported)` |
| `PFND-008` | Pre-implementation | Governance | `specs/package_upgrade/` | `Medium` | Companion `plan.md`, `test-plan.md`, and `findings-log.md` were missing, and `21` vs `22` Application count was ambiguous. | `spec.md`, `plan.md`, `test-plan.md`, `findings-log.md` | `Closed (back-ported)` |
| `PFND-009` | Pre-implementation | Waves 5 and 6 / Steps 15–22 | `argocd`, `k3s`, `traefik` | `Critical` | Adding k3s `v1.36.7+k3s1` requires Argo CD `v3.6.4` (`v3.4.4` supports K8s `<1.36` only) and Longhorn `>=1.11.3` first, plus preserving `k3s.service` flags and draining `zack-node-01` last. | `spec.md`, `plan.md`, `test-plan.md` | `Closed (back-ported)` |
| `PFND-010` | Pre-implementation (SME `C-1`) | Wave 5A–5B / Steps 15–16 | `argocd` | `Critical` | Argo CD `install.yaml` requires `--server-side --force-conflicts`, resets `argocd-cmd-params-cm` (`server.insecure: "true"`, breaking `argocd.teegeedoubleyou.work` with `307` loops), and `v3.5` upgrades Helm 3 to Helm 4 (`v4.2.0`). | `spec.md`, `plan.md`, `test-plan.md` | `Closed (back-ported)` |
| `PFND-011` | Pre-implementation (SME `C-2`, `M-1`) | Wave 6A–6B / Steps 17–22 | `k3s`, `traefik` | `Critical` | `get.k3s.io` also overwrites `/etc/systemd/system/k3s.service.env` (HA follower `K3S_TOKEN`/`K3S_URL`), and bundled Traefik chart `v40.x` silently ignores legacy top-level `service.*` keys unless moved under `service.spec.*`. Splitting Wave 6A (`v1.35.11+k3s1`) de-risks Traefik `v40` before irreversible `1.36` etcd writes. | `spec.md`, `plan.md`, `test-plan.md` | `Closed (back-ported)` |
| `PFND-012` | Pre-implementation (SME `C-3`) | Wave 0 and Wave 3A–3B | `infrastructure-controllers` | `Critical` | Emitting `spec.syncPolicy.automated: null` via `templatePatch` relies on fragile Strategic Merge Patch null-deletion on pointer structs; omitting `automated` from base `template` and emitting it only in `templatePatch` eliminates the risk. | `bootstrap/applicationsets/infrastructure-controllers.yaml`, `spec.md`, `plan.md`, `test-plan.md` | `Closed (back-ported)` |
| `PFND-013` | Pre-implementation (SME `C-4`) | Wave 0 and Wave 4A–4B | `longhorn`, `open-iscsi` | `Critical` | Missing `open-iscsi 2.1.12` Ubuntu 26.04 check (Longhorn `#13733`), per-hop `EngineImage.cliAPIMinVersion` gate, k3s `kube-router` enforcement check for `1.13.0` NetworkPolicies, and non-stop transit warning for `1.7.3–1.10.5` (first safe park `1.11.3`, optional safe park `1.12.2`). | `spec.md`, `plan.md`, `test-plan.md` | `Closed (back-ported)` |
| `PFND-014` | Pre-implementation (SME `H-1`, `M-2`) | Wave 6A–6B / Steps 17–22 | `pihole`, `longhorn`, `vault` | `High` | `pihole` lacks `podAntiAffinity` (draining `node-03` can co-locate both Pi-holes on `node-02`), Longhorn `numberOfReplicas >= 2` / `node-drain-policy` was unchecked, and `pvc-baseline.txt` omitted `vault` PVCs (`data-vault-0..2`). | `spec.md`, `plan.md`, `test-plan.md` | `Closed (back-ported)` |
| `PFND-015` | Pre-implementation (SME `H-2`, `H-3`) | Waves 2–4 / Steps 4–14 | `track-migration-step.sh`, `trust-manager` | `High` | `track-migration-step.sh` exits `2` on `OutOfSync (Requires Pruning)` if run before pruning obsolete objects under `prune: false`; `trust-manager v0.25+` changed webhook CA bundle injection to TLS `Secret`. | `spec.md`, `plan.md`, `test-plan.md` | `Closed (back-ported)` |
| `PFND-016` | Live implementation (Wave 0) | Wave 0 and Wave 4B / Steps 13–14 | `longhorn` | `High` | Offline pre-render of Longhorn `1.12.2` proved `1.12.2` already defaults `networkPolicies.restrictInternalTraffic: true` and renders the same 6 internal `NetworkPolicy` objects as `1.13.0`; `1.11.3` is the last hop without them. | `spec.md`, `plan.md`, `upgrade-flow.md`, `findings-log.md` | `Closed (back-ported)` |
| `PFND-017` | Live implementation (Wave 4A) | Wave 4A / Step 11 (`1.9.2 -> 1.10.5`) | `longhorn` | `High` | Five Longhorn CRDs kept `spec.conversion.strategy: Webhook` from `1.9.2` while `1.10.5` dropped `v1beta1` and `longhorn-conversion-webhook`, causing Argo CD SSA sync failure and `longhorn-manager` crash-loops until `spec.conversion` was reset to `None`. | `plan.md`, `findings-log.md` | `Closed (back-ported)` |
| `PFND-018` | Live implementation (Wave 6A) | Wave 6A / Steps 17–19 | `vault`, `longhorn`, `k3s` | `Medium` | `PodDisruptionBudget/vault` has `maxUnavailable: 0` (blocking `kubectl drain`), and a 169-day-old legacy `v1.6.1` `instance-manager` on `zack-node-02` retained an orphaned ghost engine entry for `data-vault-0` (live on `zack-node-03`) blocking Longhorn PDB release. | `plan.md`, `findings-log.md` | `Closed (back-ported)` |

## 3. Standardized finding entry template

Copy this template into Section 5 for each live finding (`PFND-016` and higher):

```markdown
### PFND-NNN Short imperative summary of the gap

| Field | Value |
| :--- | :--- |
| Stage | Live implementation |
| Wave / Step | Wave X / Step Y |
| App / Component | `<app>` |
| Severity | `Critical` \| `High` \| `Medium` \| `Low` |
| Status | `Open` \| `Resolved (back-port pending)` \| `Closed (back-ported)` |

**What differed from written docs.** Concise summary of the discrepancy.

**Observed evidence.** Sanitized command output or forensic file path (never include secrets).

**Live resolution.** Exact change applied to recover or proceed safely.

**Permanent back-port.** File(s) updated in Git to prevent recurrence.
```

## 4. Pre-implementation review and SME audit findings (`PFND-001` through `PFND-015`)

- **`PFND-001` through `PFND-009`:** Initial pre-implementation review findings covering controller `selfHeal: true`, Longhorn per-node engine concurrency, MetalLB `speaker` FRR mounts/env, `track-migration-step.sh` `--allow-namespace-rollout`, Phase 6 renames, Longhorn offline pre-render and off-cluster backups, floating-tag regex, companion governance docs, and k3s `v1.36.7+k3s1` prerequisite ordering. All closed and back-ported.
- **`PFND-010` (SME `C-1`):** Updated Wave 5A/5B in `spec.md`, `plan.md`, and `test-plan.md` to mandate `kubectl apply -n argocd --server-side --force-conflicts`, immediately restore `argocd-cm`, `argocd-cmd-params-cm` (`server.insecure: "true"`), and `argocd-rbac-cm`, restart `deploy/argocd-server`, and soak Wave 5A (`v3.5.10`) to audit Helm 3 -> Helm 4 render diffs across all 8 Helm apps.
- **`PFND-011` (SME `C-2`, `M-1`):** Added `/etc/systemd/system/k3s.service.env`, `/var/lib/rancher/k3s/server/manifests/*`, and `kubectl get helmchart,helmchartconfig -A -o yaml` audits to Wave 0, required migrating per-node flags/tokens into `/etc/rancher/k3s/config.yaml`, documented Traefik chart `v40.x` `service.spec.*` silent-ignore behavior, and split Wave 6 into Wave 6A (`v1.35.11+k3s1` de-risking hop) and Wave 6B (`v1.36.7+k3s1`).
- **`PFND-012` (SME `C-3`):** Refactored `bootstrap/applicationsets/infrastructure-controllers.yaml` to omit `spec.syncPolicy.automated` from base `template` and emit it inside `templatePatch` only when enabled, and added `argocd appset generate` verification to `test-plan.md`.
- **`PFND-013` (SME `C-4`):** Added `open-iscsi != 2.1.12` host verification, per-hop `EngineImage` `cliAPIMinVersion` / `incompatible` checks, mandatory serialized V1 engine upgrades at `1.8.2`, `1.10.5`, `1.12.2`, and `1.13.0`, k3s `kube-router` NetworkPolicy audit, strict non-stop transit labeling for `1.7.3–1.10.5`, and safe parking points at `1.11.3`, `1.12.2`, and `1.13.0`.
- **`PFND-014` (SME `H-1`, `M-2`):** Added Pi-hole pod placement checks before each k3s drain, Longhorn `numberOfReplicas >= 2` and `node-drain-policy` Wave 0 checks, transient `2/3` Vault Raft documentation during drain, and `vault` PVC baseline tracking (`pvc-baseline-vault.txt`).
- **`PFND-015` (SME `H-2`, `H-3`):** Ordered manual pruning of confirmed-obsolete objects *before* final clean `track-migration-step.sh` snapshots on `prune: false` controllers, and added `ValidatingWebhookConfiguration/trust-manager` CA bundle and `Bundle` CRD checks to Step 5.

## 5. Live implementation findings (`PFND-016` and higher)

### PFND-016 Longhorn 1.12.2 renders the same 6 default NetworkPolicy objects as 1.13.0

| Field | Value |
| :--- | :--- |
| Stage | Live implementation |
| Wave / Step | Wave 0 / Wave 4B Steps 13–14 |
| App / Component | `longhorn` |
| Severity | `High` |
| Status | `Closed (back-ported)` |

**What differed from written docs.** `spec.md`, `plan.md`, and `upgrade-flow.md` stated that Longhorn `1.12.2` avoided `1.13.0`'s default `NetworkPolicy` objects and deferred `networkPolicies` values handling to Step 14 (`1.12.2 -> 1.13.0`).

**Observed evidence.** Wave 0 offline rendering (`helm template longhorn longhorn/longhorn --version <ver>`) showed `NetworkPolicies: []` through `1.11.3`, and identical 6 internal `NetworkPolicy` objects (`backing-image-data-source`, `backing-image-manager`, `instance-manager`, `longhorn-manager`, `longhorn-recovery-backend`, `longhorn-webhook`) in both `1.12.2` and `1.13.0`. Both charts default `networkPolicies.enabled: false`, `networkPolicies.restrictInternalTraffic: true`, and `networkPolicies.type: "k3s"`. None of the 6 policies select `app: longhorn-ui`, so Traefik ingress to `longhorn-frontend` is unrestricted. Auditing `k3s.service` on `zack-node-01..03` confirmed `--disable-network-policy` is not set, so k3s `kube-router` enforces `NetworkPolicy`.

**Live resolution.** Treat `1.11.3` as the last `NetworkPolicy`-free Longhorn hop and apply any explicit `networkPolicies` override (`restrictInternalTraffic: false` or validated defaults) on Step 13 (`1.11.3 -> 1.12.2`), not Step 14.

**Permanent back-port.** Updated `specs/package_upgrade/spec.md`, `specs/package_upgrade/plan.md`, `specs/package_upgrade/upgrade-flow.md`, and `specs/package_upgrade/findings-log.md`.

### PFND-017 Longhorn 1.10.5 CRD sync blocked by legacy Webhook conversion blocks on 5 CRDs

| Field | Value |
| :--- | :--- |
| Stage | Live implementation |
| Wave / Step | Wave 4A / Step 11 (`1.9.2 -> 1.10.5`) |
| App / Component | `longhorn` |
| Severity | `High` |
| Status | `Closed (back-ported)` |

**What differed from written docs.** Step 11 assumed `1.9.2 -> 1.10.5` would sync all CRDs directly under Argo CD `ServerSideApply=true`, and did not note that `1.10.5` removes `Service/longhorn-conversion-webhook` or prefixes default engine and instance-manager images with `docker.io/`.

**Observed evidence.** On commit `67788ba`, five CRDs (`backingimages.longhorn.io`, `backuptargets.longhorn.io`, `engineimages.longhorn.io`, `nodes.longhorn.io`, `volumes.longhorn.io`) failed Argo CD SSA with `spec.conversion.strategy: Required value` and `spec.conversion.webhookClientConfig: Forbidden: should not be set when strategy is not set to Webhook`, while all five already reported `v1beta1:served=false,storage=false` and `v1beta2:served=true,storage=true`. Because `volumes.longhorn.io` stayed on `longhorn-1.9.2`, `longhorn-manager` `v1.10.5` crash-looped on `strict decoding error: unknown field "spec.backupBlockSize", unknown field "spec.replicaRebuildingBandwidthLimit"`, and Argo CD's sync operation stalled waiting for `DaemonSet/longhorn-manager`. All 9 volumes stayed `attached` and `healthy` on `v1.8.2` engines, and Vault stayed 3/3 unsealed (`Raft 56299`).

**Live resolution.** Patched `spec.conversion` to `{"strategy":"None","webhook":null}` on those 5 CRDs, terminated the stalled Argo CD operation (`argocd app terminate-op longhorn`), re-ran `argocd app sync longhorn`, recreated the 3 `longhorn-manager` pods, and pruned obsolete `Service/longhorn-conversion-webhook`. All 22 CRDs synced to `1.10.5`, `longhorn-post-upgrade` succeeded, and all 9 volumes upgraded serially to `docker.io/longhornio/longhorn-engine:v1.10.5`.

**Permanent back-port.** Updated `specs/package_upgrade/plan.md` and `specs/package_upgrade/findings-log.md`.

### PFND-018 Vault `maxUnavailable: 0` PDB and orphaned `v1.6.1` Longhorn instance-manager blocked node drains

| Field | Value |
| :--- | :--- |
| Stage | Live implementation |
| Wave / Step | Wave 6A / Steps 17–19 |
| App / Component | `vault`, `longhorn`, `k3s` |
| Severity | `Medium` |
| Status | `Closed (back-ported)` |

**What differed from written docs.** Section 8.2 assumed `kubectl drain` could evict Vault pods directly after leader step-down, and assumed Longhorn would release `instance-manager` PDBs automatically once all live volumes detached from a drained node.

**Observed evidence.** Pre-flight inspection showed `PodDisruptionBudget/vault` sets `maxUnavailable: 0` (`disruptionsAllowed: 0`), preventing Eviction API drains on every node. During Step 18 (`zack-node-02`), zero volumes remained attached to `zack-node-02`, yet `longhorn-manager` logged `removing zack-node-02 PDB is blocked: some volumes are still attached InstanceEngines count 1 pvc-e2c51bc4-cf64-4340-a71a-784662793b98-e-0` because the 169-day-old `v1.6.1` pod `instance-manager-f33f45d1422dbb82d67b9da817c9e2e4` still held an orphaned ghost engine record for `data-vault-0` (whose live engine CR was confirmed running on `zack-node-03` in `instance-manager-979b773c8cb025defaee9b89fa34ce9d`).

**Live resolution.** On each node, cordoned the node first and gracefully deleted only that node's single Vault pod (`kubectl delete pod <vault-pod> -n vault --wait=true`, triggering clean `SIGTERM` Raft leadership handoff when deleting active `vault-1` on `zack-node-01`) before running `kubectl drain` with full PDB protection intact. On `zack-node-02`, confirmed zero live engines on `zack-node-02` and deleted only the orphaned `v1.6.1` pod `instance-manager-f33f45d1422dbb82d67b9da817c9e2e4`; Longhorn then released the `v1.13.0` `instance-manager` PDB automatically within 22s. All 3 nodes now run pure `v1.13.0` `instance-manager` pods.

**Permanent back-port.** Updated `specs/package_upgrade/plan.md` and `specs/package_upgrade/findings-log.md`.
