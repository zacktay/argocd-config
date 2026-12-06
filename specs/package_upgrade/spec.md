# Argo CD stack package upgrade specification

## 1. Overview and scope

This specification defines the target versions, pre-upgrade compatibility checks, Server-Side Apply (SSA) remediations, phased rollout order, and verification gates for upgrading all Argo CD-managed packages in the homelab Kubernetes stack following the migration completed in [specs/argocd_migration/spec.md](../argocd_migration/spec.md).

### Goals

1. Upgrade all 7 upstream Helm charts across 8 Argo CD Applications (`metallb`, `cert-manager`, `trust-manager`, `vault-secrets-operator`, `longhorn`, `headlamp`, `pihole-1`, `pihole-2`) to verified current stable releases.
2. Upgrade and pin all 4 Kustomize container workloads (`homepage`, `uptime-kuma`, `bookstack`, `scrypted`) to registry-verified explicit version tags, eliminating `:latest` and floating major tag drift for deterministic GitOps rollouts and rollbacks.
3. Remediate verified breaking changes and SSA field-ownership traps before syncing (`UPG-01` through `UPG-10`), including live-proven container merge collisions on `vault-secrets-operator` and `metallb`.
4. Bring Longhorn from EOL `1.6.1` to Kubernetes `1.35`-supported `1.13.0` via the mandatory sequential 7-hop minor upgrade chain without data loss or volume detachment failures.
5. Preserve zero-downtime dual Pi-hole DNS, intact Longhorn PV bindings, valid TLS across all 16 HTTPS endpoints, and full Vault Secrets Operator synchronization throughout the upgrade.

### Non-goals

- Upgrading the underlying k3s HA distribution (`v1.35.4+k3s1`), Ubuntu `26.04 LTS` nodes, bundled Traefik (`39.0.701+up39.0.7` / `3.6.13`), out-of-band Vault Helm release (`0.32.0` / `1.21.2`, kept out-of-band per `FND-012`), or out-of-band `cloudflare-kubernetes-gateway` (`v0.8.2`).
- Upgrading `uptime-kuma` to pre-release `3.0.0-beta.4` or `scrypted` to `beta` tags.
- Upgrading the Argo CD control plane (`v3.4.4` -> `v3.5.10` -> `v3.6.4`) concurrently with workload upgrades. Argo CD itself is documented as an optional, isolated Phase 5 out-of-band track after all workload upgrades stabilize.
- Migrating external LAN services (`192.168.1.1`, `.5`, `.6`, `.10`, `.254`) or modifying their MariaDB/host OS software (except taking a pre-upgrade MariaDB backup before BookStack `26.9.3`).

### Operational constraints (single live environment)

This homelab runs on a single live 3-node k3s HA cluster with no staging environment. Every upgrade step must obey six non-destructive rules carried forward from [specs/argocd_migration/spec.md](../argocd_migration/spec.md#operational-constraints-single-live-environment):

1. **Zero data loss and snapshot-first discipline.** Take fresh Longhorn snapshots of all 6 `home` PVCs, export off-cluster copies of small critical stateful data (Uptime Kuma SQLite DB, Pi-hole config/teleporter, Scrypted config), take a Vault Raft snapshot (or verify Vault backup), export a BookStack MariaDB SQL dump on `192.168.1.6`, and confirm all 9 Longhorn PVs remain `reclaimPolicy: Retain` and all 6 `home` PVCs carry `argocd.argoproj.io/sync-options: Prune=false` before changing any version. (In-cluster Longhorn snapshots live inside Longhorn itself and do not protect against a Longhorn control-plane or replica-metadata failure.)
2. **No cascade deletion and no controller auto-pruning by default.** Keep `preserveResourcesOnDeletion: true` on all 4 `ApplicationSet`s, keep zero `resources-finalizer.argocd.argoproj.io` finalizers, and keep `infrastructure-controllers` on `prune: false` by default (only stateless UI `headlamp` opts into `prune: true` via `templatePatch` in commit `7c7a224`).
3. **Read-only render and live SSA dry-run gate before every bump.** Every Helm chart and Kustomize upgrade must pass `helm template` or `kubectl kustomize`, live `kubectl apply --server-side --force-conflicts --dry-run=server`, container-list inspection (unwrapping `kind: List` per `FND-017`), and `python3 scripts/generate-architecture.py --check` before pushing to `main`. Re-run live SSA dry-runs for `headlamp`, `pihole-2`, and `pihole-1` against post-Phase-6 manifests (`6df9cee`), and offline-render all 7 Longhorn hops before starting Hop 1.
4. **Control automated sync and `selfHeal` during pre-sync remediations.** Following commit `7c7a224`, all 4 `ApplicationSet`s run with `automated` sync and `selfHeal: true` enabled (`prune: true` on configs, apps, and `headlamp`; `prune: false` on the remaining 5 controllers). `bootstrap/applicationsets/infrastructure-controllers.yaml` supports optional `"automated": false` and `"selfHeal": false` per-controller toggles in `config.json` via `templatePatch`. Use `"automated": false` in a prep commit before executing `UPG-01` (VSO) and `UPG-02` (MetalLB) so `selfHeal: true` does not revert pre-sync JSON patches, then remove it after sync.
5. **Mandatory Argo CD and k3s HA SME pre-deployment gate.** Before executing live upgrades, a dedicated Argo CD and k3s HA reviewer must audit and approve this spec alongside [plan.md](./plan.md), [test-plan.md](./test-plan.md), and [findings-log.md](./findings-log.md).
6. **Real-time read-only execution tracking and findings logging.** Record every live upgrade step in an append-only ledger (`.audit/package-upgrade.tsv`), capture forensic bundles under `~/.local/state/package-upgrade-backup/steps/` using `scripts/track-migration-step.sh` (with `--allow-pod-rollout` for Steps 1 through 11, `--allow-namespace-rollout` for Longhorn Steps 12 through 18, and Phase 0 `~/.local/state/package-upgrade-backup/pvc-baseline.txt`), and record any live deviations in [findings-log.md](./findings-log.md).

### Cluster baseline (verified live `2026-12-05`)

| Component | Managed by | Namespace | Current Git spec | Live running version / digest |
| :--- | :--- | :--- | :--- | :--- |
| k3s HA (3 nodes: `zack-node-01..03`) | Out-of-band | `kube-system` | N/A | `v1.35.4+k3s1` (Ubuntu `26.04 LTS`, kernel `7.0.0`) |
| Argo CD | Out-of-band | `argocd` | N/A | `v3.4.4` (`quay.io/argoproj/argocd:v3.4.4`) |
| Traefik | k3s bundled Helm | `kube-system` | N/A | chart `39.0.701+up39.0.7` / image `3.6.13` |
| Vault HA (3 replicas, Raft + `awskms`) | Out-of-band Helm | `vault` | N/A | chart `0.32.0` / `hashicorp/vault:1.21.2` |
| `cloudflare-kubernetes-gateway` | Out-of-band | `cloudflare-gateway` | N/A | `v0.8.2` |
| `metallb` | Argo CD (`infrastructure-controllers`) | `metallb-system` | chart `0.15.3` | `v0.15.3` + `frr:10.4.1` |
| `cert-manager` | Argo CD (`infrastructure-controllers`) | `cert-manager` | chart `v1.20.2` (OCI) | `v1.20.2` |
| `trust-manager` | Argo CD (`infrastructure-controllers`) | `cert-manager` | chart `v0.22.1` (OCI) | `v0.22.1` |
| `vault-secrets-operator` | Argo CD (`infrastructure-controllers`) | `vault-secrets-operator-system` | chart `1.4.0` | `1.4.0` + `kube-rbac-proxy:v0.18.1` |
| `longhorn` | Argo CD (`infrastructure-controllers`) | `longhorn-system` | chart `1.6.1` | `v1.6.1` (all 9 volume engines on `v1.6.1`) |
| `headlamp` | Argo CD (`infrastructure-controllers`) | `kube-system` | chart `0.43.0` | `v0.43.0` |
| `pihole-1` & `pihole-2` | Argo CD (`home-helm-apps`) | `home` | chart `2.36.0` | `pihole/pihole:2026.05.0` |
| `bookstack` | Argo CD (`home-kustomize-apps`) | `home` | `solidnerd/bookstack:26.5.1` | `26.5.1` (`sha256:79e70568...`) |
| `uptime-kuma` | Argo CD (`home-kustomize-apps`) | `home` | `louislam/uptime-kuma:2` (floating) | `2.3.2` (`sha256:9aeb4e51...`) |
| `homepage` | Argo CD (`home-kustomize-apps`) | `home` | `ghcr.io/gethomepage/homepage:latest` (floating) | `1.13.2` (`sha256:a0b71c8e...`) |
| `scrypted` | Argo CD (`home-kustomize-apps`) | `home` | `koush/scrypted:latest` (floating) | older `:latest` (`sha256:f23251da...`) |

---

## 2. Upgrade strategy and architecture decisions

1. **Pin all floating container tags to explicit semver tags.** Replace `ghcr.io/gethomepage/homepage:latest`, `louislam/uptime-kuma:2`, and `koush/scrypted:latest` with registry-verified explicit tags (`v2.9.1`, `2.5.13`, `v0.147.0-noble-full`). Combined with `imagePullPolicy: IfNotPresent` on `uptime-kuma` and `scrypted`, floating tags previously froze pods on stale digests while making `git revert` ambiguous. Explicit tags guarantee deterministic rollouts and exact rollback targets.
2. **Risk-tiered, single-package commit cadence.** Execute upgrades in four isolated phases, one package per Git commit (with regenerated `ARCHITECTURE.md` included in every commit per `FND-004`):
   - **Phase 1 (Applications & UI):** Stateless UIs first (`homepage`, `headlamp`), then stateful Kustomize workloads (`uptime-kuma`, `bookstack`, `scrypted`), then dual Pi-hole with mandatory `pihole-2`-first hold before `pihole-1`.
   - **Phase 2 (TLS & trust security controllers):** `cert-manager` (`v1.21.3`) and `trust-manager` (`v0.26.0`) together as a high-priority security pair removing compromised eMudhra root CAs and patching Go `1.26.10` CVEs.
   - **Phase 3 (SSA-guarded infrastructure controllers):** `vault-secrets-operator` (`2.0.0`) and `metallb` (`0.16.2`), each preceded by its verified SSA container cleanup patch and live dry-run proof.
   - **Phase 4 (Sequential 7-hop Longhorn storage chain):** `1.6.1 -> 1.7.3 -> 1.8.2 -> 1.9.2 -> 1.10.5 -> 1.11.3 -> 1.12.2 -> 1.13.0`, one minor hop per commit, with explicit `preUpgradeChecker.jobEnabled: false`, volume health validation, and engine version management between hops.
   - **Phase 5 (Optional out-of-band Argo CD upgrade):** Upgrade Argo CD `v3.4.4 -> v3.5.10 -> v3.6.4` only after Phases 1 through 4 stabilize cleanly.
3. **Adopt pure L2 mode on MetalLB `0.16.2`.** This cluster uses `L2Advertisement/production` exclusively with zero `BGPPeer` or `BGPAdvertisement` objects. Setting `frrk8s.enabled: false` and `speaker.frr.enabled: false` in `infrastructure/controllers/metallb/values.yaml` avoids deploying an unused `metallb-frr-k8s` DaemonSet, 4 FRR CRDs, and `frr-k8s-validating-webhook-configuration`, reducing resource footprint and attack surface across all 3 k3s HA nodes.
4. **Upgrade Vault Secrets Operator directly to `2.0.0` (not `1.6.2`).** Both `1.6.0` and `2.0.0` carry the same breaking removals (`HCPAuth` and `HCPVaultSecretsApp` CRDs removed, `spec.appRole.secretIDPath` removed), and live inspection proved zero HCP CRs and 100% `method: kubernetes` auth across all 3 `VaultAuth` objects. Moving directly to `2.0.0` avoids a redundant controller restart while still requiring the `UPG-01` `kube-rbac-proxy` SSA remediation.
5. **Never skip Longhorn minor versions and never downgrade Longhorn in place.** Longhorn enforces sequential minor-version upgrades (`1.6 -> 1.7 -> 1.8 -> 1.9 -> 1.10 -> 1.11 -> 1.12 -> 1.13`) and does not support minor-version rollbacks. Each hop must pass a full volume-health and engine-compatibility gate before advancing; disaster recovery for Longhorn relies on Phase 0 volume snapshots and `reclaimPolicy: Retain`.

---

## 3. Complete upgrade matrix and target versions

### 3.1 Argo CD-managed packages (in scope)

Every target version and container tag below was verified directly against its upstream Helm repository, Quay.io OCI registry, Docker Hub API, or GHCR manifest API on `2026-12-05`.

| Step | Application | Type | Current version | Target version | Jump | Live SSA dry-run | Risk tier | Key changes / security fixes |
| :---: | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | `homepage` | Kustomize image | `:latest` (live `1.13.2`) | `ghcr.io/gethomepage/homepage:v2.9.1` | Major (`v1` -> `v2`) | N/A (image bump) | Low (stateless) | Pin tag; v2 strict YAML parsing verified clean (`UPG-06`); `@kubernetes/client-node` `2.0.2`. |
| 2 | `headlamp` | Helm chart | `0.43.0` | `0.46.0` | 3 minors | Re-verify post-Phase-6 (pre-rename PASS: `6` objs) | Low (stateless) | DRA alpha, Gateway API L4 views, port-forward reconnect fixes (`releaseName: headlamp`, `prune: true`). |
| 3 | `uptime-kuma` | Kustomize image | `:2` (live `2.3.2`) | `louislam/uptime-kuma:2.5.13` | 2 minors | N/A (image bump) | Low-Med (SQLite PVC) | Pin tag; SNMPv3 & security dependency fixes; avoids `3.0.0-beta.4`. |
| 4 | `bookstack` | Kustomize image | `26.5.1` | `solidnerd/bookstack:26.9.3` | 1 feature + patches | N/A (image bump) | Medium (MariaDB) | OIDC social-login & API security fixes; `APP_KEY` verified set (`UPG-07`). |
| 5 | `scrypted` | Kustomize image | `:latest` (stale digest) | `koush/scrypted:v0.147.0-noble-full` | Pin stable | N/A (image bump) | Medium (`hostNetwork`) | Pin verified tag (`UPG-08`); Node `22.21.0`, `engine.io` routing security fix. |
| 6 | `pihole-2` | Helm chart | `2.36.0` (`2026.05.0`) | `2.39.0` (`2026.11.0`) | 3 chart minors | Re-verify post-Phase-6 (pre-rename PASS: `9` objs) | Medium (secondary DNS) | Secondary DNS `.54` first; verify `extraObjects` PVC `tpl`; hold 15 to 30m before `pihole-1`. |
| 7 | `pihole-1` | Helm chart | `2.36.0` (`2026.05.0`) | `2.39.0` (`2026.11.0`) | 3 chart minors | Re-verify post-Phase-6 (pre-rename PASS: `9` objs) | High (primary DNS) | Primary DNS `.53`, upgraded only after `pihole-2` holds cleanly; verify `extraObjects` PVC `tpl`. |
| 8 | `cert-manager` | OCI Helm chart | `v1.20.2` | `v1.21.3` | 1 minor | PASS (`50` objs, `0` breaks) | Medium (TLS) | **Security:** removes compromised eMudhra root CA, Go `1.26.10` CVEs (`UPG-09`). |
| 9 | `trust-manager` | OCI Helm chart | `v0.22.1` | `v0.26.0` | 4 minors | PASS (`15` objs, `0` breaks) | Low-Med (CA bundles) | **Security:** removes compromised eMudhra roots from default CA bundle (`UPG-09`). |
| 10 | `vault-secrets-operator` | Helm chart | `1.4.0` | `2.0.0` | Major (`v1` -> `v2`) | PASS after `UPG-01` fix (`45` objs) | High (SSA patch) | Removes `kube-rbac-proxy` sidecar & EOL HCP CRDs (`UPG-01`); instant updates. |
| 11 | `metallb` | Helm chart | `0.15.3` | `0.16.2` | 1 minor | PASS after `UPG-02` fix | High (SSA patch + VIPs) | Switches to pure L2 (`frrk8s.enabled: false`, `speaker.frr.enabled: false`) (`UPG-02`). |
| 12 | `longhorn` (Hop 1) | Helm chart | `1.6.1` | `1.7.3` | Minor hop 1/7 | PASS (`41` objs) | Critical (storage) | Add `preUpgradeChecker.jobEnabled: false`; removes legacy manager Services (`UPG-03`). |
| 13 | `longhorn` (Hop 2) | Helm chart | `1.7.3` | `1.8.2` | Minor hop 2/7 | Offline render pre-Hop-1; live SSA dry-run pre-hop | Critical (storage) | Sequential hop; verify 9/9 volumes healthy & serialized engine upgrade policy. |
| 14 | `longhorn` (Hop 3) | Helm chart | `1.8.2` | `1.9.2` | Minor hop 3/7 | Offline render pre-Hop-1; live SSA dry-run pre-hop | Critical (storage) | Sequential hop; verify 9/9 volumes healthy & engine version compatibility. |
| 15 | `longhorn` (Hop 4) | Helm chart | `1.9.2` | `1.10.5` | Minor hop 4/7 | Offline render pre-Hop-1; live SSA dry-run pre-hop | Critical (storage) | Sequential hop; verify 9/9 volumes healthy & k3s CSI health. |
| 16 | `longhorn` (Hop 5) | Helm chart | `1.10.5` | `1.11.3` | Minor hop 5/7 | Offline render pre-Hop-1; live SSA dry-run pre-hop | Critical (storage) | Sequential hop (V1 data engine only; `v2-data-engine` stays `false`). |
| 17 | `longhorn` (Hop 6) | Helm chart | `1.11.3` | `1.12.2` | Minor hop 6/7 | Offline render pre-Hop-1; live SSA dry-run pre-hop | Critical (storage) | Sequential hop; verify `v1beta2` CRDs & conversion webhook cleanup. |
| 18 | `longhorn` (Hop 7) | Helm chart | `1.12.2` | `1.13.0` | Minor hop 7/7 | PASS (`63` objs); pre-verify `NetworkPolicy` | Critical (storage) | Final target unlocking full k3s `1.35` support; commit `networkPolicies` values with hop (`UPG-04`). |

### 3.2 Out-of-band platform components (awareness only)

| Component | Current version | Latest upstream | Status in this spec |
| :--- | :--- | :--- | :--- |
| Argo CD (`argocd`) | `v3.4.4` | `v3.6.4` (`v3.5.10`, `v3.4.16`) | Optional Phase 5 isolated control-plane upgrade (`v3.4.4 -> v3.5.10 -> v3.6.4`). |
| k3s HA | `v1.35.4+k3s1` | Current `1.35` line | Out of scope. |
| Traefik (k3s bundled) | `39.0.701+up39.0.7` (`3.6.13`) | Bundled with k3s | Out of scope. |
| Vault (`vault`) | chart `0.32.0` / `1.21.2` | Out-of-band Helm | Out of scope (`FND-012` inline AWS KMS keys stay out of Git). |

---

## 4. Pre-upgrade compatibility audit and risks (`UPG-01` through `UPG-10`)

Every item below was discovered by rendering target charts against the live repository `values.yaml` files and running read-only checks against the live `v1.35.4+k3s1` cluster.

| ID | Severity | Affected package | Verified issue and evidence | Required remediation before or during upgrade |
| :--- | :--- | :--- | :--- | :--- |
| `UPG-01` | `Critical` | `vault-secrets-operator` (`1.4.0` -> `2.0.0`) | VSO `2.0.0` removes the `kube-rbac-proxy` sidecar and moves the `https` metrics port directly onto `manager`. Live `--show-managed-fields` proved `Deployment/vault-secrets-operator-controller-manager` containers are owned by `('helm', 'Apply')`. Live `--server-side --force-conflicts --dry-run=server` kept both containers (`['kube-rbac-proxy', 'manager']`) and emitted `Warning: spec.template.spec.containers[1].ports[0]: duplicate port definition / duplicate port name "https"`, which would CrashLoopBackOff on sync. Separately, VSO `2.0.0` removes `HCPAuth` and `HCPVaultSecretsApp` CRDs (live cluster confirmed `No resources found`) and `spec.appRole.secretIDPath` (all 3 `VaultAuth`s use `method: kubernetes`). | Pause `selfHeal` / automated sync on `vault-secrets-operator` using the Phase 0 `infrastructure-controllers.yaml` mechanism (`UPG-05`), run a surgical JSON patch removing `kube-rbac-proxy` from `Deployment/vault-secrets-operator-controller-manager` (validated first with `--dry-run=server`), re-run live SSA dry-run asserting `containers == ['manager']` with zero duplicate port warnings, push and sync `2.0.0`, verify VSO `2.0.0` `VaultStaticSecret` `-o wide` columns still match `scripts/track-migration-step.sh` (`$4` `HEALTHY`, `$5` `READY`), and restore automated sync. Optionally prune the 2 unused HCP CRDs and 4 HCP ClusterRoles afterward (safe because zero HCP CRs exist). |
| `UPG-02` | `Critical` | `metallb` (`0.15.3` -> `0.16.2`) | MetalLB `0.16.2` moves FRR out of `DaemonSet/metallb-speaker` into a new `frrk8s` subchart (`+17` objects including `DaemonSet/metallb-frr-k8s` and `ValidatingWebhookConfiguration/frr-k8s-validating-webhook-configuration`). Live `--show-managed-fields` proved `DaemonSet/metallb-speaker` containers (`['speaker', 'frr', 'reloader', 'frr-metrics']`) are owned by `('argocd-application-controller', 'Update')`. Live SSA dry-run retained all 4 containers (`['speaker', 'frr', 'reloader', 'frr-metrics']`), creating zombie FRR sidecars and risking broken `ConfigMap/metallb-frr-startup` mounts. Furthermore, under `0.15.3`, the `speaker` container itself mounts FRR volumes (such as `reloader`) and carries `METALLB_BGP_TYPE=frr` / `FRR_*` env vars. | Because the homelab uses L2 mode exclusively (`L2Advertisement/production`, zero BGP objects), set `frrk8s.enabled: false` and `speaker.frr.enabled: false` in `infrastructure/controllers/metallb/values.yaml`. Pause `selfHeal` / automated sync on `metallb` using the Phase 0 `infrastructure-controllers.yaml` mechanism (`UPG-05`). Inspect live `DaemonSet/metallb-speaker`, build one atomic JSON patch removing the 3 legacy FRR containers, FRR `initContainers`, FRR `volumes`, and `speaker`'s own FRR `volumeMounts` and `METALLB_BGP_TYPE` / `FRR_*` env vars, validate the patch with `--dry-run=server`, apply it live, verify via live SSA dry-run of MetalLB `0.16.2` that `containers == ['speaker']`, push and sync `0.16.2`, and restore automated sync. |
| `UPG-03` | `Critical` | `longhorn` (`1.6.1` -> `1.13.0`) | Longhorn forbids skipping minor versions (`1.6.1 -> 1.7.3 -> 1.8.2 -> 1.9.2 -> 1.10.5 -> 1.11.3 -> 1.12.2 -> 1.13.0`). Chart `values.yaml` line 179 explicitly requires `preUpgradeChecker.jobEnabled: false` under Argo CD (while keeping `upgradeVersionCheck: true`). Live `volumes.longhorn.io` shows all 9 volumes on `longhornio/longhorn-engine:v1.6.1` with `concurrent-automatic-engine-upgrade-per-node-limit: 0`; older engine images lose compatibility across multiple minor jumps. Setting `concurrent-automatic-engine-upgrade-per-node-limit: 1` is unsafe on this 3-node cluster because Vault HA spreads `vault-0`, `vault-1`, and `vault-2` one per node, so a per-node limit of `1` can upgrade all 3 Vault Raft volumes simultaneously. | Set `preUpgradeChecker.jobEnabled: false` (and `upgradeVersionCheck: true`) in `infrastructure/controllers/longhorn/values.yaml` starting at Hop 1 (`1.7.3`). Offline-render all 7 hops and diff container lists and CRDs before starting Hop 1. Execute all 7 hops sequentially, keeping `concurrent-automatic-engine-upgrade-per-node-limit: 0` throughout and performing explicit, serialized single-volume engine upgrades (especially one Vault volume at a time with `vault operator raft list-peers` and `3/3` unsealed checks between volumes). |
| `UPG-04` | `High` | `longhorn` (`1.13.0`) + cluster hygiene | Live `longhorn-system` has a stale failed `job.batch/longhorn-uninstall` (`pod/longhorn-uninstall-7ncvn`, `k49vz`) from Phase 2 handoff. Additionally, Longhorn `1.13.0` adds 6 internal `NetworkPolicy` objects (`networkPolicies.restrictInternalTraffic: true` default) and removes `Service/longhorn-conversion-webhook`, `Service/longhorn-engine-manager`, and `Service/longhorn-replica-manager`. | Delete the stale failed `job.batch/longhorn-uninstall` in Phase 0. Render `1.13.0`'s `NetworkPolicy` manifests pre-flight before Hop 1 so the exact required `networkPolicies` values (such as `networkPolicies.type: "k3s"` and Traefik access from `kube-system` to `longhorn-frontend`) are committed *with* Hop 7 rather than fixed reactively after traffic breaks. Verify `https://longhorn.teegeedoubleyou.work` and cross-node pod volume mounts immediately after Hop 7 syncs. |
| `UPG-05` | `High` | Automated sync and `selfHeal: true` race on pre-sync patches | After commit `7c7a224`, all 4 `ApplicationSet`s run with `automated` sync, `selfHeal: true`, and `CreateNamespace=true` (`prune: true` on configs, apps, and `headlamp`; `prune: false` on the other 5 controllers). Running a manual pre-sync `kubectl patch` gets reverted within seconds by `selfHeal: true`, while disabling auto-sync on a single `Application` gets overwritten back to `automated` by the `ApplicationSet` controller. | Land the `bootstrap/applicationsets/infrastructure-controllers.yaml` `templatePatch` update (supporting `"automated": false` and `"selfHeal": false` per controller in `config.json`) in Phase 0. Set `"automated": false` in a prep commit for `vault-secrets-operator` (Step 10) and `metallb` (Step 11) before running their pre-sync JSON patches and live SSA dry-runs, then remove `"automated": false` once each controller is `Synced / Healthy`. For Longhorn hops, confirm the previous hop is `Synced / Healthy` and all 9 volumes are `healthy` before pushing the next hop's commit. |
| `UPG-06` | `Medium` | `homepage` (`1.13.2` -> `v2.9.1`) | Major version jump from `v1.13.2` to `v2.9.1` introduces strict YAML parsing for `{{HOMEPAGE_VAR_*}}` and updates `@kubernetes/client-node` to `2.0.2`. Live inspection verified `HOMEPAGE_ALLOWED_HOSTS` is already configured in `apps/homepage/deployment.yaml` and `apps/homepage/configmap.yaml` contains zero `{{HOMEPAGE_VAR_*}}` references. | Pin `ghcr.io/gethomepage/homepage:v2.9.1`, check pod logs for zero `YAMLException` or RBAC errors, and verify Kubernetes cluster/node widgets render on `https://homepage.teegeedoubleyou.work`. |
| `UPG-07` | `Medium` | `bookstack` (`26.5.1` -> `26.9.3`) | BookStack `v26.09` enforces explicit `APP_KEY` (removes fallback default) and runs forward-only Laravel database migrations against external MariaDB (`192.168.1.6:3306`). Live audit confirmed `APP_KEY` is wired to `Secret/bookstack-secret` key `app_key` and `app_key` is present. | Take a `mysqldump` backup of the `bookstack` database on `192.168.1.6` plus Longhorn snapshots of both BookStack PVCs in Phase 0 before upgrading. After rollout, verify OIDC SSO login, shelves, and uploaded image rendering. |
| `UPG-08` | `Medium` | `uptime-kuma` & `scrypted` | `apps/uptime-kuma/deployment.yaml` (`:2`, live `2.3.2`) and `apps/scrypted/deployment.yaml` (`:latest`, stale digest) use floating tags with `imagePullPolicy: IfNotPresent`. Tag verification proved `koush/scrypted:v0.147.0` returns HTTP `404`; the real Docker Hub stable tag matching `:latest` is `koush/scrypted:v0.147.0-noble-full`. Both apps also carry `app.kubernetes.io/version` labels on `deployment.yaml`, `service.yaml`, and `pvc.yaml`. | Pin `louislam/uptime-kuma:2.5.13` (avoiding `3.0.0-beta.4`) and `koush/scrypted:v0.147.0-noble-full`, update non-selector `app.kubernetes.io/version` metadata labels across `deployment.yaml`, `service.yaml`, and `pvc.yaml`, and verify SQLite monitors (`uptime-kuma`) and `zack-node-01` hostNetwork camera streams (`scrypted`). |
| `UPG-09` | `Medium` | `cert-manager` (`v1.21.3`) & `trust-manager` (`v0.26.0`) | Both releases remove compromised eMudhra root CAs (`emSign ECC Root CA - G3` and `AAA Certificate Services`) and patch Go `1.26.10` CVEs. `cert-manager v1.21.3` removes `Role/cert-manager-tokenrequest` and `RoleBinding/cert-manager-tokenrequest`; because `infrastructure-controllers` keeps `prune: false`, those 2 obsolete RBAC objects remain as `OutOfSync (Requires Pruning)` unless manually deleted once. | Upgrade `cert-manager` to `v1.21.3` first, then `trust-manager` to `v0.26.0`. Verify all Certificates remain `READY=True` and `ClusterIssuer/letsencrypt-cluster-issuer` stays `Ready=True`, then manually delete the 2 obsolete `cert-manager-tokenrequest` RBAC objects if Argo CD reports them requiring pruning. |
| `UPG-10` | `Low` | Legacy Helm Secrets in controller namespaces | `helm list -A` still shows initial revision `1` Helm release Secrets for `cert-manager`, `trust-manager`, and `vault-secrets-operator` from pre-Argo-CD installs. | Harmless during Argo CD upgrades (Argo CD does not read Helm release Secrets). Optionally archive and delete those 3 stale `sh.helm.release.v1.*` Secrets after Phase 4 completes so `helm list -A` reflects only truly Helm-managed releases (`traefik`, `vault`). |

---

## 5. Upgrade dependency topology and rollout sequence

```mermaid
flowchart TD
    P0["Phase 0: Backups & Hygiene\n- 6 Longhorn snapshots + Vault Raft check\n- BookStack MariaDB dump on 192.168.1.6\n- Delete failed job/longhorn-uninstall\n- Tag pre-package-upgrade"]

    P1A["Phase 1A: Stateless UIs\nStep 1: homepage v2.9.1\nStep 2: headlamp 0.46.0"]
    P1B["Phase 1B: Stateful Kustomize Apps\nStep 3: uptime-kuma 2.5.13\nStep 4: bookstack 26.9.3\nStep 5: scrypted v0.147.0-noble-full"]
    P1C["Phase 1C: Dual Pi-hole Pair\nStep 6: pihole-2 2.39.0 (.54)\n-> 15-30m Hold Gate ->\nStep 7: pihole-1 2.39.0 (.53)"]

    P2["Phase 2: TLS & Trust Security\nStep 8: cert-manager v1.21.3\nStep 9: trust-manager v0.26.0"]

    P3["Phase 3: SSA-Guarded Controllers\nStep 10: VSO 2.0.0 (UPG-01 patch)\nStep 11: MetalLB 0.16.2 L2-only (UPG-02 patch)"]

    P4["Phase 4: Longhorn 7-Hop Chain (UPG-03)\nSteps 12-18:\n1.6.1 -> 1.7.3 -> 1.8.2 -> 1.9.2\n-> 1.10.5 -> 1.11.3 -> 1.12.2 -> 1.13.0"]

    P5["Phase 5 (Optional, Out-of-Band)\nArgo CD v3.4.4 -> v3.5.10 -> v3.6.4\n+ 24-72h Final Soak"]

    P0 --> P1A --> P1B --> P1C --> P2 --> P3 --> P4 --> P5
```

---

## 6. Layer-by-layer upgrade specifications

### 6.1 Phase 1: Application workloads (Steps 1 through 7)

1. **Step 1 (`homepage` `v2.9.1`):** Update `apps/homepage/deployment.yaml` image from `ghcr.io/gethomepage/homepage:latest` to `ghcr.io/gethomepage/homepage:v2.9.1`. Verify `RollingUpdate` succeeds with zero `YAMLException` in logs, `https://homepage.teegeedoubleyou.work` returns `HTTP 200` (`SSL_VERIFY=0`), and Kubernetes widgets load.
2. **Step 2 (`headlamp` `0.46.0`):** Re-run `helm template` and live SSA dry-run against post-Phase-6 `releaseName: headlamp` and `infrastructure/controllers/headlamp/values.yaml` (note `headlamp` opts into `prune: true`). Update `infrastructure/controllers/headlamp/config.json` `targetRevision` from `0.43.0` to `0.46.0`. Verify `Deployment/headlamp` rolls cleanly in `kube-system` and `https://headlamp.teegeedoubleyou.work` returns `HTTP 200` (`SSL_VERIFY=0`).
3. **Step 3 (`uptime-kuma` `2.5.13`):** Update `apps/uptime-kuma/deployment.yaml` image from `louislam/uptime-kuma:2` to `louislam/uptime-kuma:2.5.13` and update non-selector `metadata.labels["app.kubernetes.io/version"]` to `"2.5.13"` across `apps/uptime-kuma/deployment.yaml`, `service.yaml`, and `pvc.yaml`. Because strategy is `Recreate` with a Longhorn RWO PVC, allow `--timeout=180s`. Verify PV `pvc-c4576b44-...` stays bound, `https://uptime-kuma.teegeedoubleyou.work` returns `302`/`200`, and existing monitors load.
4. **Step 4 (`bookstack` `26.9.3`):** Confirm Phase 0 MariaDB dump exists on `192.168.1.6`. Update `apps/bookstack/deployment.yaml` image from `solidnerd/bookstack:26.5.1` to `solidnerd/bookstack:26.9.3`. Because `bookstack-web` uses `strategy: Recreate` with two Longhorn RWO PVCs (`bookstack-uploads-pvc`, `bookstack-storage-uploads-pvc`) and runs Laravel DB migrations on boot, expect brief downtime and allow `--timeout=180s`. Verify Laravel migrations complete cleanly in pod logs (`kubectl logs -n home deploy/bookstack-web`), both PVs remain bound, and OIDC SSO login plus shelves work at `https://bookstack.teegeedoubleyou.work`.
5. **Step 5 (`scrypted` `v0.147.0-noble-full`):** Update `apps/scrypted/deployment.yaml` image from `koush/scrypted:latest` to `koush/scrypted:v0.147.0-noble-full` and update non-selector `metadata.labels["app.kubernetes.io/version"]` across `apps/scrypted/deployment.yaml`, `service.yaml`, and `pvc.yaml`. Verify pod schedules on `zack-node-01` (`hostNetwork: true`), PV `pvc-e387df4a-...` remains bound, `https://scrypted.teegeedoubleyou.work` returns `302`/`200`, and camera feeds stay live.
6. **Step 6 (`pihole-2` `2.39.0`, `192.168.1.54`, secondary DNS):** Re-run `helm template` and live SSA dry-run against post-Phase-6 `releaseName: pihole-2` and `apps/pihole/pihole-2/values.yaml` (confirming `extraObjects` PVC `tpl` rendering for `home-pihole-2` succeeds cleanly on `2.39.0`). Update ONLY `apps/pihole/pihole-2/config.json` `targetRevision` from `2.36.0` to `2.39.0` while `pihole-1` stays on `2.36.0`. Wait `--timeout=300s` for `Recreate` rollout + 60s readiness probe. Verify UDP/TCP internal DNS (`192.168.1.20`), external DNS (`cloudflare.com`), `/admin/login` (`HTTP 200`, `SSL_VERIFY=0`), original PV `pvc-7a939ad8-...`, and FTL logs. **Hold 15 to 30 minutes** (`20-hold` pattern) before Step 7.
7. **Step 7 (`pihole-1` `2.39.0`, `192.168.1.53`, primary DNS):** Only after `pihole-2` passes its hold gate and `pihole-1` passes post-Phase-6 `2.39.0` dry-run verification (confirming `extraObjects` PVC `tpl` rendering for `home-pihole-1`), update `apps/pihole/pihole-1/config.json` `targetRevision` to `2.39.0`, wait `--timeout=300s`, and repeat identical DNS, UI, PV, and hold checks against `192.168.1.53`.

### 6.2 Phase 2: TLS and trust security controllers (Steps 8 and 9)

8. **Step 8 (`cert-manager` `v1.21.3`):** Update `infrastructure/controllers/cert-manager/config.json` `targetRevision` from `v1.20.2` to `v1.21.3`. Verify all 3 pods (`cert-manager`, `cainjector`, `webhook`) roll to `v1.21.3`, all Certificates remain `READY=True`, and `ClusterIssuer/letsencrypt-cluster-issuer` stays `Ready=True`. Delete obsolete `Role/cert-manager-tokenrequest` and `RoleBinding/cert-manager-tokenrequest` if Argo CD reports them requiring pruning under `prune: false`.
9. **Step 9 (`trust-manager` `v0.26.0`):** Update `infrastructure/controllers/trust-manager/config.json` `targetRevision` from `v0.22.1` to `v0.26.0`. Verify `Deployment/trust-manager` rolls cleanly with zero errors and `Synced / Healthy` status.

### 6.3 Phase 3: SSA-guarded core infrastructure controllers (Steps 10 and 11)

10. **Step 10 (`vault-secrets-operator` `2.0.0`, `UPG-01`):**
    - Pre-sync guard (BEFORE committing `2.0.0` to `main`): pause `selfHeal` / automated sync on `vault-secrets-operator` via the Phase 0 `infrastructure-controllers.yaml` mechanism (`UPG-05`), confirm `kubectl get hcpauth,hcpvaultsecretsapp -A` returns empty, validate the surgical JSON patch removing the legacy `helm`-owned `kube-rbac-proxy` container from `Deployment/vault-secrets-operator-controller-manager` with `--dry-run=server`, apply the patch, and re-run live SSA dry-run of VSO `2.0.0` asserting `containers == ['manager']` with zero duplicate `https` port warnings.
    - Commit and push `infrastructure/controllers/vault-secrets-operator/config.json` (`targetRevision: "2.0.0"`), sync `2.0.0`, and restore automated sync once healthy.
    - Verify `Deployment/vault-secrets-operator-controller-manager` runs `1/1` (`hashicorp/vault-secrets-operator:2.0.0`), zero errors in VSO logs, all 4 `VaultStaticSecret`s report `HEALTHY=True READY=True`, VSO `2.0.0` `kubectl get vaultstaticsecret -A -o wide` columns still match `scripts/track-migration-step.sh` (`$4` `HEALTHY`, `$5` `READY`), and all 4 target Secrets (`cloudflare-secret`, `headlamp-secret`, `pihole-secret`, `bookstack-secret`) remain intact.
    - Clean up the 2 removed HCP CRDs (`hcpauths.secrets.hashicorp.com`, `hcpvaultsecretsapps.secrets.hashicorp.com`) and 4 removed HCP ClusterRoles once VSO `2.0.0` holds cleanly so `vault-secrets-operator` stays `Synced` under `prune: false`.

11. **Step 11 (`metallb` `0.16.2`, `UPG-02`):**
    - Pre-sync guard (BEFORE committing `0.16.2` to `main`): confirm zero `BGPPeer` and `BGPAdvertisement` objects exist (`kubectl get bgppeers,bgpadvertisements -n metallb-system`). Pause `selfHeal` / automated sync on `metallb` via the Phase 0 `infrastructure-controllers.yaml` mechanism (`UPG-05`). Prepare `infrastructure/controllers/metallb/values.yaml` with:
      ```yaml
      frrk8s:
        enabled: false
      speaker:
        frr:
          enabled: false
      ```
    - Inspect live `DaemonSet/metallb-speaker` and construct one atomic JSON patch removing the 3 legacy `argocd-application-controller`-owned FRR containers (`frr`, `reloader`, `frr-metrics`), FRR `initContainers`, FRR `volumes`, and `speaker`'s own FRR `volumeMounts` and `METALLB_BGP_TYPE` / `FRR_*` env vars. Validate the patch with `--dry-run=server`, apply it live, wait for `DaemonSet/metallb-speaker` rollout across all 3 k3s HA nodes (`1/1 Running` per node), verify `.20`, `.53`, and `.54` stay reachable, and re-run live SSA dry-run of MetalLB `0.16.2` asserting `containers == ['speaker']`.
    - Commit and push `infrastructure/controllers/metallb/{config.json,values.yaml}` (`targetRevision: "0.16.2"`), sync `0.16.2`, and restore automated sync once healthy.
    - Verify `metallb-controller` and all 3 `metallb-speaker` pods run `v0.16.2` (`1/1 Running`), `IPAddressPool/production` and `L2Advertisement/production` remain intact, Traefik VIP `192.168.1.20` and Pi-hole VIPs `.53`/`.54` answer cleanly, and remove obsolete `ConfigMap/metallb-frr-startup` if flagged for pruning.

### 6.4 Phase 4: Longhorn 7-hop sequential storage upgrade (Steps 12 through 18)

Execute all 7 minor hops strictly one hop per commit in exact order:
`1.6.1 -> 1.7.3 -> 1.8.2 -> 1.9.2 -> 1.10.5 -> 1.11.3 -> 1.12.2 -> 1.13.0`

- **Pre-Hop-1 offline audit:** Render all 7 chart versions offline (`helm template`) and inspect container lists, CRD/webhook changes, and `1.13.0`'s `NetworkPolicy` manifests before starting Hop 1 (because Longhorn cannot downgrade once Hop 1 lands).
- **Hop 1 (`1.6.1 -> 1.7.3`) config prerequisite:** Update `infrastructure/controllers/longhorn/values.yaml` from `{}` to:
  ```yaml
  preUpgradeChecker:
    jobEnabled: false
    upgradeVersionCheck: true
  ```
- **Mandatory per-hop loop (Steps 12 through 18):**
  1. Verify all 3 k3s HA nodes are `Ready`, all 9 Longhorn volumes (`6` in `home`, `3` in `vault`) report `STATE=attached` and `ROBUSTNESS=healthy`, and zero replica rebuilds are in progress.
  2. Render the next hop offline (`helm template longhorn ... --version <next>`) and run live `kubectl apply --server-side --force-conflicts --dry-run=server` checking zero CRD/webhook errors.
  3. Update `infrastructure/controllers/longhorn/config.json` `targetRevision` to `<next>`, regenerate `ARCHITECTURE.md`, commit, and push.
  4. Wait for `longhorn-manager` DaemonSet, `longhorn-driver-deployer`, `longhorn-ui`, and CSI pods to roll cleanly across all 3 nodes.
  5. Keep `concurrent-automatic-engine-upgrade-per-node-limit: 0` throughout all 7 hops and perform explicit, serialized per-volume live engine upgrades to the current hop's engine image (`longhornio/longhorn-engine:v<next>`) when required by Longhorn's engine compatibility window (at minimum every 1 to 2 minor hops and after final Hop 7 `1.13.0`). Upgrade the 3 Vault Raft volumes (`data-vault-0`, `data-vault-1`, `data-vault-2`) strictly one volume at a time, verifying `vault operator raft list-peers` and `3/3` unsealed quorum between each volume.
  6. Verify `argocd/longhorn` is `Synced / Healthy` (cleaning up any obsolete removed Services such as `longhorn-engine-manager`, `longhorn-replica-manager`, or `longhorn-conversion-webhook` once the hop settles), all 9 volumes remain `attached` and `healthy`, Vault stays `3/3` unsealed, and all 6 stateful `home` workloads remain responsive before starting the next hop.
- **Hop 7 (`1.12.2 -> 1.13.0`) proactive `NetworkPolicy` config (`UPG-04`):** Commit the pre-verified `networkPolicies` values (such as `networkPolicies.type: "k3s"` and any required Traefik ingress allowance from `kube-system`) in `infrastructure/controllers/longhorn/values.yaml` *with* Hop 7, and confirm `https://longhorn.teegeedoubleyou.work` (`HTTP 200`, `SSL_VERIFY=0`) and cross-node pod/volume I/O pass immediately after sync.

### 6.5 Phase 5 (Optional): Out-of-band Argo CD control-plane upgrade

Only after Phases 1 through 4 complete and soak cleanly:
- Back up `argocd-cm`, `argocd-rbac-cm`, `argocd-cmd-params-cm`, and all `Application`, `ApplicationSet`, and `AppProject` CRs.
- Upgrade Argo CD sequentially one minor version at a time (`v3.4.4 -> v3.5.10 -> v3.6.4`), re-applying the `FND-016` `EndpointSlice` exclusion override on `argocd-cm` if the upstream install manifest resets `argocd-cm`.
- Verify all 22 `Application`s (`root-app` plus 21 `ApplicationSet` applications) remain `Synced` and `Healthy` with zero `ExcludedResourceWarning`s.

---

## 7. Cutover, safety gates, and execution governance

### Phase 0: Pre-upgrade backups, tooling, and cluster hygiene

1. Land the Phase 0 tooling commit containing updated `bootstrap/applicationsets/infrastructure-controllers.yaml` (per-controller `"automated": false` / `"selfHeal": false` `templatePatch`) and `scripts/track-migration-step.sh` (`--allow-namespace-rollout` and unconditional `Prune=false` PVC verification), and verify `root-app` and all 22 `Application`s stay `Synced` and `Healthy`.
2. Create `~/.local/state/package-upgrade-backup/steps/` (`chmod 700`).
3. Verify all 3 k3s HA nodes `Ready`, all 3 Vault pods `1/1 Running` (`Initialized: true`, `Sealed: false`), and all 9 Longhorn volumes `attached` and `healthy`.
4. Create 6 fresh `longhorn.io/v1beta2` `Snapshot` CRs (`pre-upgrade-bookstack-storage`, `pre-upgrade-bookstack-uploads`, `pre-upgrade-pihole-1`, `pre-upgrade-pihole-2`, `pre-upgrade-scrypted`, `pre-upgrade-uptime-kuma`) and wait until all 6 report `READYTOUSE=true`. Export off-cluster copies of small critical stateful data (Uptime Kuma SQLite DB, Pi-hole config/teleporter, Scrypted config) into `~/.local/state/package-upgrade-backup/`.
5. Capture a fresh Vault Raft snapshot (`vault operator raft snapshot save`, `chmod 600`) and a BookStack MariaDB SQL dump on `192.168.1.6`.
6. Delete the stale failed `job.batch/longhorn-uninstall` in `longhorn-system` (`UPG-04`).
7. Export baseline Pod/PVC/Argo CD state, explicitly generating `~/.local/state/package-upgrade-backup/pvc-baseline.txt` in exact `PVC PV SIZE` columns so `scripts/track-migration-step.sh` runs PV-binding and `Prune=false` anomaly checks.
8. Create annotated Git tag `pre-package-upgrade` on `main`.

### Standard single-package commit loop

1. Run offline rendering (`kubectl kustomize` or `helm template`) and live `--server-side --force-conflicts --dry-run=server` (plus container-list assertion for any controller whose container list changes).
2. Execute any required pre-sync guard (`UPG-01` or `UPG-02`) before committing.
3. Update the target `config.json` / `values.yaml` / `deployment.yaml` and regenerate `ARCHITECTURE.md` (`python3 scripts/generate-architecture.py && python3 scripts/generate-architecture.py --check`).
4. Capture pre-upgrade snapshot via `./scripts/track-migration-step.sh snapshot --pre <step> <app> <namespace> ~/.local/state/package-upgrade-backup`.
5. Commit and push to `main`. Wait for Argo CD sync and `kubectl rollout status --timeout=300s`.
6. Run post-upgrade snapshot (`--allow-pod-rollout` because image/chart upgrades replace Pods), functional probes, and record one row in `.audit/package-upgrade.tsv`.
7. Hold across at least one 3-minute Argo CD refresh cycle (15 to 30 minutes for `pihole-2` and `pihole-1`) before advancing.

---

## 8. Acceptance criteria, verification, and rollback invariants

### Static checks (pre-commit)

- Zero floating tags remain in `apps/` (`grep -rnE 'image:.*(:latest|:2(["[:space:]]|$))' apps/` returns empty).
- Every Kustomize app passes `kubectl kustomize <dir> >/dev/null` and every Helm controller passes `helm template` at its target revision.
- `python3 scripts/generate-architecture.py --check` exits `0` with every step commit.
- `specs/package_upgrade/findings-log.md` passes the secret-hygiene regex scan with zero findings left `Open`.

### Runtime checks (post-upgrade)

- All **22 of 22** Argo CD `Application`s (`root-app` plus 21 `ApplicationSet` applications) report `Synced`, `Healthy`, and `<none>` conditions.
- All **16** HTTPS endpoints (`argocd`, `longhorn`, `vault`, `traefik`, `headlamp`, `bookstack`, `homepage`, `pihole-1`, `pihole-2`, `scrypted`, `uptime-kuma`, `plex`, `proxmox`, `synology`, `unifi`, `wireguard`) return expected HTTP status codes with `SSL_VERIFY=0`.
- Both Pi-hole VIPs (`192.168.1.53` and `192.168.1.54`) resolve internal (`argocd.teegeedoubleyou.work -> 192.168.1.20`) and external (`cloudflare.com`) queries over UDP and TCP, and `/admin/login` returns `HTTP 200`.
- All **6** `home` PVCs match Phase 0 PV bindings with `Prune=false`; all **9** Longhorn volumes report `attached` and `healthy` on `longhornio/longhorn-engine:v1.13.0`; all **9** PVs remain `Retain`.
- All **4** `VaultStaticSecret`s report `HEALTHY=True READY=True` under VSO `2.0.0`, all Certificates report `READY=True` under `cert-manager v1.21.3`, and Vault remains `3/3` unsealed.

### Rollback procedures and invariants

| Failure point | Rollback procedure and caveats |
| :--- | :--- |
| Stateless apps (`homepage`, `headlamp`) or `cert-manager` / `trust-manager` / `pihole-2` / `pihole-1` | `git pull --ff-only origin main && git revert <step-sha> --no-edit && git push origin main`. Automated sync rolls the workload back to the prior pinned tag or chart version. (For `pihole-2`, primary DNS `pihole-1` stays untouched during hold.) |
| Stateful app with DB schema migration (`bookstack`, `uptime-kuma`, `scrypted`) | `git revert <step-sha> && git push` rolls back the container image. If forward-only schema migrations prevent older app startup, restore `bookstack` MariaDB from Phase 0 `mysqldump` or restore the affected Longhorn volume from its Phase 0 `pre-upgrade-*` snapshot. |
| SSA-guarded controllers (`vault-secrets-operator`, `metallb`) | `git revert <step-sha> && git push` restores the previous chart version (`1.4.0` or `0.15.3`). Because `infrastructure-controllers` has `prune: false`, no CRDs or VIP pools are deleted during rollback. |
| Longhorn (`1.6.1 -> 1.13.0` hops) | **Longhorn does not support minor-version downgrades.** Never revert `targetRevision` to a lower Longhorn minor version after `longhorn-manager` has migrated CRDs. Pause progression, inspect `longhorn-manager` logs and `volumes.longhorn.io`, fix forward within the current minor patch, or restore critical volumes from Phase 0 Longhorn snapshots (`reclaimPolicy: Retain`). |
