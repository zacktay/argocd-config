# Argo CD stack and k3s HA package upgrade specification

## 1. Overview and scope

This specification defines the target versions, pre-upgrade compatibility checks, Server-Side Apply (SSA) remediations, multi-wave phased rollout order, and verification gates for upgrading the remaining Argo CD-managed packages, the Argo CD control plane, and the 3-node k3s HA cluster following the migration completed in [specs/argocd_migration/spec.md](../argocd_migration/spec.md).

Four application upgrades originally in this scope already landed on `main` and are running at their target versions (`b567a0b`):

- `pihole-2` chart `2.39.0` (`pihole/pihole:2026.11.0`, commit `573b2f5`)
- `pihole-1` chart `2.39.0` (`pihole/pihole:2026.11.0`, commit `ec04e9c`)
- `uptime-kuma` image `louislam/uptime-kuma:2.5.13` (commit `6b33641`)
- `scrypted` image `koush/scrypted:v0.147.0-noble-full` (commit `b567a0b`)

### Goals

1. Upgrade the remaining 6 upstream Helm charts (`headlamp`, `cert-manager`, `trust-manager`, `vault-secrets-operator`, `metallb`, `longhorn`) to verified current stable releases.
2. Upgrade and pin the remaining 2 Kustomize workloads (`homepage`, `bookstack`), eliminating the last floating `:latest` tag in `apps/`.
3. Remediate verified breaking changes and SSA field-ownership traps before syncing (`UPG-01` through `UPG-13`), including live-proven container merge collisions on `vault-secrets-operator` and `metallb`, Helm 4 diffs in Argo CD `v3.5`, and Traefik chart `v40.x` `service.spec.*` changes in k3s.
4. Bring Longhorn from EOL `1.6.1` to Kubernetes `1.35` and `1.36`-supported `1.13.0` (with safe intermediate parking points at `1.11.3` and `1.12.2`) via the mandatory sequential 7-hop minor upgrade chain without data loss or volume detachment failures.
5. Upgrade the Argo CD control plane (`v3.4.4 -> v3.5.10 -> v3.6.4`) so Argo CD officially supports Kubernetes `1.36` (`>=1.34` and `<1.38`) and absorbs Helm 3 -> Helm 4 render changes before upgrading k3s.
6. Perform a two-wave rolling 3-node k3s HA server upgrade: **Wave 6A** (`v1.35.4+k3s1 -> v1.35.11+k3s1`, de-risking `config.yaml`, node drains, and bundled Traefik chart `v40.x` on Kubernetes `1.35`), followed by **Wave 6B** (`v1.35.11+k3s1 -> v1.36.7+k3s1`), strictly one node at a time while preserving `etcd` quorum, Vault HA Raft quorum, Longhorn volume health, dual Pi-hole DNS, and all 16 HTTPS endpoints.
7. Structure the entire upgrade into **independent stopping waves (Wave 0 through Wave 6B)** so the cluster can pause safely for days or weeks between waves rather than upgrading everything in one session.

### Non-goals

- Upgrading Ubuntu `26.04 LTS` host OS kernels, the out-of-band Vault Helm release (`0.32.0` / `1.21.2`, kept out-of-band per `FND-012`), or out-of-band `cloudflare-kubernetes-gateway` (`v0.8.2`).
- Upgrading `uptime-kuma` to pre-release `3.0.0-beta.4` or `scrypted` to `beta` tags.
- Migrating external LAN services (`192.168.1.1`, `.5`, `.6`, `.10`, `.254`) or modifying their MariaDB/host OS software (except taking a pre-upgrade MariaDB backup before BookStack `26.9.3`).

### Operational constraints (single live environment)

This homelab runs on a single live 3-node k3s HA cluster with no staging environment. Every upgrade step must obey six non-destructive rules carried forward from [specs/argocd_migration/spec.md](../argocd_migration/spec.md#operational-constraints-single-live-environment):

1. **Zero data loss and snapshot-first discipline.** Take fresh Longhorn snapshots of all 6 `home` PVCs, export off-cluster copies of small critical stateful data (Uptime Kuma SQLite DB, Pi-hole config/teleporter, Scrypted config), take a Vault Raft snapshot, capture an on-demand k3s `etcd` snapshot (`k3s etcd-snapshot save`) plus `/var/lib/rancher/k3s/server/token` backup, export a BookStack MariaDB SQL dump on `192.168.1.6`, verify `open-iscsi` is not `2.1.12` on all 3 nodes, confirm all 9 Longhorn volumes have `numberOfReplicas >= 2`, and confirm all 9 Longhorn PVs (6 in `home` plus 3 `data-vault-0..2` in `vault`) remain `reclaimPolicy: Retain` with `Prune=false` on `home` PVCs.
2. **No cascade deletion and no controller auto-pruning by default.** Keep `preserveResourcesOnDeletion: true` on all 4 `ApplicationSet`s, keep zero `resources-finalizer.argocd.argoproj.io` finalizers, and keep `infrastructure-controllers` on `prune: false` by default (only stateless UI `headlamp` opts into `prune: true` via `templatePatch`).
3. **Read-only render and live SSA dry-run gate before every bump.** Every Helm chart and Kustomize upgrade must pass `helm template` or `kubectl kustomize`, live `kubectl apply --server-side --force-conflicts --dry-run=server`, container-list inspection (unwrapping `kind: List` per `FND-017`), and `python3 scripts/generate-architecture.py --check` before pushing to `main`. Re-run the live SSA dry-run for `headlamp` against post-Phase-6 manifests (`6df9cee`), and offline-render all 7 Longhorn hops before starting Wave 4A.
4. **Explicit per-controller sync control without `null`-merge ambiguity.** [bootstrap/applicationsets/infrastructure-controllers.yaml](../../bootstrap/applicationsets/infrastructure-controllers.yaml) omits `spec.syncPolicy.automated` from its base `template` and emits `spec.syncPolicy.automated` only inside `templatePatch` when `"automated"` is not `false`. Setting `"automated": false` in a controller's `config.json` removes `spec.syncPolicy.automated` cleanly with zero Strategic Merge Patch `null` risk. Use `"automated": false` in a prep commit before Wave 3A (VSO) and Wave 3B (MetalLB) so `selfHeal: true` does not revert pre-sync JSON patches, then remove it after sync.
5. **Mandatory Argo CD and k3s HA SME pre-deployment gate.** All SME audit findings (`C-1` through `C-4`, `H-1` through `H-3`, `M-1`, `M-2`) are incorporated here and tracked in [findings-log.md](./findings-log.md). Verify offline `argocd appset generate` before starting Wave 3A.
6. **Real-time read-only execution tracking and findings logging.** Record every live upgrade step in `.audit/package-upgrade.tsv`, capture forensic bundles under `~/.local/state/package-upgrade-backup/steps/` using `scripts/track-migration-step.sh` (with `--allow-pod-rollout` for Waves 1–3, `--allow-namespace-rollout` for Wave 4 Longhorn hops, and Phase 0 `pvc-baseline.txt` plus `vault` PVC baseline), delete confirmed-obsolete objects under `prune: false` *before* taking the final clean post-step snapshot, and log deviations in [findings-log.md](./findings-log.md).

### Cluster baseline (verified `2026-12-06` at `HEAD` `b567a0b`)

| Component | Managed by | Namespace | Current Git spec | Live running version / status |
| :--- | :--- | :--- | :--- | :--- |
| k3s HA (3 nodes: `zack-node-01..03`) | Out-of-band | `kube-system` | N/A | `v1.35.4+k3s1` (`5dc8fe68`, Go `1.25.9`, Ubuntu `26.04 LTS`) |
| Argo CD | Out-of-band | `argocd` | N/A | `v3.4.4` (`quay.io/argoproj/argocd:v3.4.4`) |
| Traefik | k3s bundled Helm | `kube-system` | N/A | chart `39.0.701+up39.0.7` / image `3.6.13` (upgraded with k3s) |
| Vault HA (3 replicas, Raft + `awskms`) | Out-of-band Helm | `vault` | N/A | chart `0.32.0` / `hashicorp/vault:1.21.2` |
| `cloudflare-kubernetes-gateway` | Out-of-band | `cloudflare-gateway` | N/A | `v0.8.2` |
| `metallb` | Argo CD (`infrastructure-controllers`) | `metallb-system` | chart `0.15.3` | `v0.15.3` + `frr:10.4.1` |
| `cert-manager` | Argo CD (`infrastructure-controllers`) | `cert-manager` | chart `v1.20.2` (OCI) | `v1.20.2` |
| `trust-manager` | Argo CD (`infrastructure-controllers`) | `cert-manager` | chart `v0.22.1` (OCI) | `v0.22.1` |
| `vault-secrets-operator` | Argo CD (`infrastructure-controllers`) | `vault-secrets-operator-system` | chart `1.4.0` | `1.4.0` + `kube-rbac-proxy:v0.18.1` |
| `longhorn` | Argo CD (`infrastructure-controllers`) | `longhorn-system` | chart `1.6.1` | `v1.6.1` (all 9 volume engines on `v1.6.1`) |
| `headlamp` | Argo CD (`infrastructure-controllers`) | `kube-system` | chart `0.43.0` | `v0.43.0` (`releaseName: headlamp`, `prune: true`) |
| `pihole-1` & `pihole-2` | Argo CD (`home-helm-apps`) | `home` | chart `2.39.0` | **Already upgraded** (`573b2f5`, `ec04e9c`) |
| `uptime-kuma` | Argo CD (`home-kustomize-apps`) | `home` | `louislam/uptime-kuma:2.5.13` | **Already upgraded** (`6b33641`) |
| `scrypted` | Argo CD (`home-kustomize-apps`) | `home` | `koush/scrypted:v0.147.0-noble-full` | **Already upgraded** (`b567a0b`) |
| `bookstack` | Argo CD (`home-kustomize-apps`) | `home` | `solidnerd/bookstack:26.5.1` | `26.5.1` (`sha256:79e70568...`) |
| `homepage` | Argo CD (`home-kustomize-apps`) | `home` | `ghcr.io/gethomepage/homepage:latest` (floating) | `1.13.2` (`sha256:a0b71c8e...`) |

---

## 2. Multi-wave phased rollout strategy and safe parking states

Instead of executing all 22 upgrade steps in one sitting, execute them in **independent stopping waves (Wave 0 through Wave 6B)**. Every wave ends in a verified **safe parking state** where the cluster can stay healthy for days or weeks before you start the next wave.

### Three strict non-stop transit zones (never park here)

1. **Wave 3A and Wave 3B mid-SSA patch windows:** Once you patch out legacy `kube-rbac-proxy` (VSO) or legacy FRR sidecars (MetalLB), finish syncing the target chart (`2.0.0` or `0.16.2`) and restoring automated sync in the same sitting.
2. **Wave 4A Longhorn `1.7.3` through `1.10.5`:** Those intermediate releases are untested on Kubernetes `1.35.4`; do not pause indefinitely mid-chain. Push through to **`1.11.3`** (first safe parking state supporting Kubernetes `1.35` and `1.36`), then pause as long as you want before Wave 4B (`1.12.2` -> `1.13.0`).
3. **Wave 6A / Wave 6B mid-k3s node skew:** Once you upgrade `zack-node-03` onto a new k3s version (`v1.35.11+k3s1` or `v1.36.7+k3s1`), finish `zack-node-02` and `zack-node-01` in the same maintenance window so the 3-node HA control plane never parks in mixed-version skew.

### Wave summary

| Wave | What it upgrades | Safe parking state after wave? | Blast radius |
| :--- | :--- | :--- | :--- |
| **Wave 0** | Pre-flight audits, backups, and `infrastructure-controllers.yaml` refactor | **Yes** (indefinitely) | None |
| **Wave 1** | Remaining apps: `homepage` (`v2.9.1`), `headlamp` (`0.46.0`), `bookstack` (`26.9.3`) | **Yes**, after every single app | Low–Medium |
| **Wave 2** | TLS & trust controllers: `cert-manager` (`v1.21.3`), `trust-manager` (`v0.26.0`) | **Yes** (days/weeks) | Low–Medium |
| **Wave 3A** | Secrets sync controller: `vault-secrets-operator` (`1.4.0 -> 2.0.0`) | **Yes**, after `2.0.0` syncs and auto-sync restores | High (secrets) |
| **Wave 3B** | Bare-metal LB: `metallb` (`0.15.3 -> 0.16.2`, pure L2 mode) | **Yes**, after `0.16.2` syncs and VIPs pass | High (all VIPs) |
| **Wave 4A** | Longhorn transit to K8s `1.35` support: `1.6.1 -> 1.7.3 -> 1.8.2 -> 1.9.2 -> 1.10.5 -> 1.11.3` | **Strict non-stop on `1.7.3–1.10.5`**; **Yes at `1.11.3`** | Critical (storage) |
| **Wave 4B** | Longhorn convergence: `1.11.3 -> 1.12.2` *(optional park)* `-> 1.13.0` | **Yes at `1.12.2`** (supports K8s `1.34–1.37`; already enables the 6 internal `NetworkPolicy` objects per `PFND-016`) **and at `1.13.0`** | Critical (storage) |
| **Wave 5A** | Argo CD Helm 4 transition: `v3.4.4 -> v3.5.10` (already supports K8s `1.36`) | **Yes** (absorbs Helm 4 diffs before `v3.6.4`) | Medium–High (GitOps) |
| **Wave 5B** | Argo CD latest: `v3.5.10 -> v3.6.4` (adds K8s `1.37` headroom) | **Yes** (indefinitely) | Medium (GitOps) |
| **Wave 6A** | k3s patch + Traefik `v40.x` de-risk: `v1.35.4+k3s1 -> v1.35.11+k3s1` (`node-03 -> 02 -> 01`) | **Yes** (long-term patched K8s `1.35` without irreversible `1.36` etcd writes) | High (drains + Traefik `v40`) |
| **Wave 6B** | k3s minor upgrade: `v1.35.11+k3s1 -> v1.36.7+k3s1` (`node-03 -> 02 -> 01`) | **Non-stop across 3 nodes**; **Yes** after `node-01` + 24–72h soak | Critical (`etcd` minor) |

---

## 3. Upgrade flow diagram (step-by-step)

Also available as a standalone document in [upgrade-flow.md](./upgrade-flow.md). Each node explains what the step upgrades, from which version to which version, and whether you can pause safely after it.

```mermaid
flowchart TD
    W0["Wave 0: Pre-Flight Audit and Backups\n- Land infrastructure-controllers.yaml refactor\n- Verify argocd appset generate, open-iscsi != 2.1.12, Longhorn replicas >= 2\n- Audit k3s.service, k3s.service.env, config.yaml, HelmChartConfig/traefik\n- Snapshot etcd, Vault Raft, MariaDB, 6 Longhorn PVCs + off-cluster configs\n- Offline-render all 7 Longhorn hops\n[SAFE PARK]"]

    subgraph WAVE1["Wave 1: Remaining Applications (Safe Park After Each Step)"]
        S1["Step 1: Upgrade homepage dashboard\n:latest (1.13.2) -> v2.9.1 (pin last floating tag)"]
        S2["Step 2: Upgrade headlamp Kubernetes UI\nchart 0.43.0 -> 0.46.0 (releaseName: headlamp, prune: true)"]
        S3["Step 3: Upgrade bookstack wiki + Laravel DB migrations\n26.5.1 -> 26.9.3 (Recreate, MariaDB backup required)"]
        S1 --> S2 --> S3
    end

    subgraph WAVE2["Wave 2: TLS and Trust Security (Safe Park)"]
        S4["Step 4: Upgrade cert-manager TLS controller\nv1.20.2 -> v1.21.3 (drops compromised eMudhra CA + Go CVEs)"]
        S5["Step 5: Upgrade trust-manager CA bundle controller\nv0.22.1 -> v0.26.0 (eMudhra removal + webhook TLS Secret check)"]
        S4 --> S5
    end

    subgraph WAVE3A["Wave 3A: Vault Secrets Operator (Non-Stop Inside Patch Window)"]
        S6["Step 6: Upgrade vault-secrets-operator\n1.4.0 -> 2.0.0\nPause via automated:false -> patch out kube-rbac-proxy -> sync 2.0.0 -> prune HCP CRDs -> restore auto-sync\n[SAFE PARK AFTER SYNC]"]
    end

    subgraph WAVE3B["Wave 3B: MetalLB Pure L2 Cutover (Non-Stop Inside Patch Window)"]
        S7["Step 7: Upgrade metallb LoadBalancer\n0.15.3 -> 0.16.2 (pure L2: frrk8s=false, speaker.frr=false)\nPause via automated:false -> atomic patch speaker+FRR -> sync 0.16.2 -> verify VIPs .20/.53/.54 -> restore auto-sync\n[SAFE PARK AFTER SYNC]"]
    end

    subgraph WAVE4A["Wave 4A: Longhorn Transit to K8s 1.35 Support (STRICT NON-STOP ON 1.7-1.10)"]
        S8["Step 8: Upgrade Longhorn Hop 1\n1.6.1 -> 1.7.3 (set preUpgradeChecker.jobEnabled=false)"]
        S9["Step 9: Upgrade Longhorn Hop 2\n1.7.3 -> 1.8.2 + serialized V1 engine upgrade (1 Vault vol at a time)"]
        S10["Step 10: Upgrade Longhorn Hop 3\n1.8.2 -> 1.9.2 (check EngineImage cliAPIMinVersion)"]
        S11["Step 11: Upgrade Longhorn Hop 4\n1.9.2 -> 1.10.5 + serialized V1 engine upgrade"]
        S12["Step 12: Upgrade Longhorn Hop 5\n1.10.5 -> 1.11.3 (FIRST K8s 1.35/1.36-supported version)\n[SAFE PARK AT 1.11.3]"]
        S8 --> S9 --> S10 --> S11 --> S12
    end

    subgraph WAVE4B["Wave 4B: Longhorn Final Convergence"]
        S13["Step 13: Upgrade Longhorn Hop 6\n1.11.3 -> 1.12.2 + commit NetworkPolicy values + serialized V1 engine upgrade (supports K8s 1.34-1.37)\n[OPTIONAL SAFE PARK AT 1.12.2]"]
        S14["Step 14: Upgrade Longhorn Hop 7\n1.12.2 -> 1.13.0 + final V1 engine upgrade\n[SAFE PARK AT 1.13.0]"]
        S13 --> S14
    end

    subgraph WAVE5["Wave 5: Argo CD Control Plane (Prerequisite for K8s 1.36)"]
        S15["Step 15 (Wave 5A): Upgrade Argo CD Hop 1\nv3.4.4 -> v3.5.10 (SSA apply, restore argocd-cm + server.insecure, absorb Helm 4 diffs)\n[SAFE PARK - SUPPORTS K8s 1.36]"]
        S16["Step 16 (Wave 5B): Upgrade Argo CD Hop 2\nv3.5.10 -> v3.6.4 (K8s 1.34-1.37 support)\n[SAFE PARK]"]
        S15 --> S16
    end

    subgraph WAVE6A["Wave 6A: k3s Patch + Traefik v40 De-Risk (Recommended, Non-Stop Across 3 Nodes)"]
        S17["Step 17: Upgrade k3s on zack-node-03\nv1.35.4+k3s1 -> v1.35.11+k3s1 (bundles Traefik chart v40.x; tests config.yaml + drains)"]
        S18["Step 18: Upgrade k3s on zack-node-02\nv1.35.4+k3s1 -> v1.35.11+k3s1 (check Pi-hole split + 9/9 Longhorn healthy)"]
        S19["Step 19: Upgrade k3s on zack-node-01 LAST\nv1.35.4+k3s1 -> v1.35.11+k3s1 (brief scrypted downtime; verify Traefik v40 + 16 endpoints)\n[SAFE LONG-TERM PARK ON K8s 1.35]"]
        S17 --> S18 --> S19
    end

    subgraph WAVE6B["Wave 6B: k3s Minor Upgrade to K8s 1.36 (Non-Stop Across 3 Nodes)"]
        S20["Step 20: Upgrade k3s on zack-node-03\nv1.35.11+k3s1 -> v1.36.7+k3s1 (etcd 3.6.14, containerd 2.3.7, Traefik 3.7.19)"]
        S21["Step 21: Upgrade k3s on zack-node-02\nv1.35.11+k3s1 -> v1.36.7+k3s1 (verify etcd 3/3, Vault 3/3, Longhorn 9/9)"]
        S22["Step 22: Upgrade k3s on zack-node-01 LAST\nv1.35.11+k3s1 -> v1.36.7+k3s1 (brief scrypted downtime; post-upgrade etcd snapshot + 24-72h soak)\n[FINAL STATE]"]
        S20 --> S21 --> S22
    end

    W0 --> S1
    S3 --> S4
    S5 --> S6
    S6 --> S7
    S7 --> S8
    S12 --> S13
    S14 --> S15
    S16 --> S17
    S19 --> S20
```

---

## 4. Complete upgrade matrix and target versions

### 4.1 Remaining in-scope upgrades (Steps 1 through 22)

Every target version and container tag below was verified against its upstream Helm repository, Quay.io OCI registry, Docker Hub API, GHCR manifest API, or k3s GitHub releases (`v1.36.7+k3s1` released `2026-12-02`).

| Step | Wave | Component | Type | Current version | Target version | Pre-flight / SSA gate | Risk tier | Key changes / security fixes |
| :---: | :---: | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | 1 | `homepage` | Kustomize image | `:latest` (`1.13.2`) | `ghcr.io/gethomepage/homepage:v2.9.1` | Kustomize build | Low | Pin last floating tag; v2 strict YAML verified clean (`UPG-06`). |
| 2 | 1 | `headlamp` | Helm chart | `0.43.0` | `0.46.0` | Re-verify post-Phase-6 SSA dry-run | Low | DRA alpha, Gateway API L4 views, PKCE OIDC (`releaseName: headlamp`, `prune: true`). |
| 3 | 1 | `bookstack` | Kustomize image | `26.5.1` | `solidnerd/bookstack:26.9.3` | MariaDB dump verified | Medium | OIDC social-login & API security fixes; `APP_KEY` set (`UPG-07`). |
| 4 | 2 | `cert-manager` | OCI Helm chart | `v1.20.2` | `v1.21.3` | PASS (`50` objs) | Medium | Removes compromised eMudhra root CA, Go `1.26.10` CVEs (`UPG-09`). |
| 5 | 2 | `trust-manager` | OCI Helm chart | `v0.22.1` | `v0.26.0` | PASS (`15` objs) | Low-Med | Removes eMudhra roots; verify webhook TLS `Secret` CA injection (`UPG-09`). |
| 6 | 3A | `vault-secrets-operator` | Helm chart | `1.4.0` | `2.0.0` | PASS after `UPG-01` patch | High | Direct jump verified safe; removes `kube-rbac-proxy` & EOL HCP CRDs (`UPG-01`). |
| 7 | 3B | `metallb` | Helm chart | `0.15.3` | `0.16.2` | PASS after `UPG-02` patch | High | Pure L2 (`frrk8s.enabled: false`, `speaker.frr.enabled: false`) (`UPG-02`). |
| 8 | 4A | `longhorn` (Hop 1) | Helm chart | `1.6.1` | `1.7.3` | PASS (`41` objs) | Critical | Set `preUpgradeChecker.jobEnabled: false`; check `EngineImage` (`UPG-03`). |
| 9 | 4A | `longhorn` (Hop 2) | Helm chart | `1.7.3` | `1.8.2` | Offline pre-render + live SSA dry-run | Critical | Transit hop; serialized V1 engine upgrade (1 Vault vol at a time). |
| 10 | 4A | `longhorn` (Hop 3) | Helm chart | `1.8.2` | `1.9.2` | Offline pre-render + live SSA dry-run | Critical | Transit hop; verify `EngineImage.cliAPIMinVersion`. |
| 11 | 4A | `longhorn` (Hop 4) | Helm chart | `1.9.2` | `1.10.5` | Offline pre-render + live SSA dry-run | Critical | Transit hop; serialized V1 engine upgrade. |
| 12 | 4A | `longhorn` (Hop 5) | Helm chart | `1.10.5` | `1.11.3` | Offline pre-render + live SSA dry-run | Critical | **First safe parking state** supporting Kubernetes `1.35` and `1.36`. |
| 13 | 4B | `longhorn` (Hop 6) | Helm chart | `1.11.3` | `1.12.2` | Offline pre-render + live SSA dry-run + `NetworkPolicy` audit | Critical | **Optional safe parking state** (supports K8s `1.34–1.37`); commit `networkPolicies` config here (`PFND-016`); serialized V1 engine upgrade. |
| 14 | 4B | `longhorn` (Hop 7) | Helm chart | `1.12.2` | `1.13.0` | PASS (`63` objs) + `NetworkPolicy` audit | Critical | Final Longhorn target; adds `longhorn-global-manager` + final V1 engine upgrade (`UPG-04`). |
| 15 | 5A | `argocd` (Hop 1) | Out-of-band | `v3.4.4` | `v3.5.10` | `--server-side --force-conflicts` + ConfigMap restore | High | Helm 3 -> Helm 4 transition (`UPG-13`); already supports K8s `1.36`. |
| 16 | 5B | `argocd` (Hop 2) | Out-of-band | `v3.5.10` | `v3.6.4` | Verify `argocd-cm` + `argocd-cmd-params-cm` | High | Supports Kubernetes `1.34–1.37` (`UPG-12`). |
| 17–19 | 6A | `k3s` (`node-03 -> 02 -> 01`) | Out-of-band server | `v1.35.4+k3s1` | `v1.35.11+k3s1` | `config.yaml` migration + `HelmChartConfig/traefik` v40 audit | High | **De-risking wave:** validates drains and Traefik chart `v40.x` on K8s `1.35` before irreversible `1.36` etcd writes (`UPG-11`, `UPG-12`). |
| 20–22 | 6B | `k3s` (`node-03 -> 02 -> 01`) | Out-of-band server | `v1.35.11+k3s1` | `v1.36.7+k3s1` | Fresh `etcd` snapshot + Pi-hole split + `9/9` Longhorn healthy | Critical | Final K8s `1.36.7`, `etcd 3.6.14`, `containerd 2.3.7`, `Traefik 3.7.19` (`UPG-11`, `UPG-12`). |

### 4.2 Already-completed and out-of-scope components

| Component | Current version | Status |
| :--- | :--- | :--- |
| `pihole-2` & `pihole-1` | chart `2.39.0` (`2026.11.0`) | Already upgraded on `main` (`573b2f5`, `ec04e9c`). Retained as DNS regression probes; check pod placement before each k3s drain (no `podAntiAffinity`). |
| `uptime-kuma` | `louislam/uptime-kuma:2.5.13` | Already upgraded on `main` (`6b33641`). |
| `scrypted` | `koush/scrypted:v0.147.0-noble-full` | Already upgraded on `main` (`b567a0b`). Pinned to `zack-node-01`; brief downtime during Steps 19 and 22. |
| Vault (`vault`) | chart `0.32.0` / `1.21.2` | Out of scope (`FND-012` inline AWS KMS keys stay out of Git); smoke-tested during Wave 6. |
| `cloudflare-kubernetes-gateway` | `v0.8.2` | Out of scope; smoke-tested during Wave 6. |

---

## 5. Pre-upgrade compatibility audit and risks (`UPG-01` through `UPG-13`)

Every item below was verified against the live cluster, repository manifests, or upstream release matrices (including the independent k3s HA and Argo CD v3 SME audit).

| ID | Severity | Affected package | Verified issue and evidence | Required remediation before or during upgrade |
| :--- | :--- | :--- | :--- | :--- |
| `UPG-01` | `Critical` | `vault-secrets-operator` (`1.4.0` -> `2.0.0`) | VSO `2.0.0` removes `kube-rbac-proxy` and moves `https` onto `manager`. Live `--show-managed-fields` proved `Deployment/vault-secrets-operator-controller-manager` containers are owned by `('helm', 'Apply')`; SSA kept both containers with duplicate `"https"` port warnings. Direct `1.4.0 -> 2.0.0` jump is safe (zero HCP CRs; all 3 `VaultAuth`s use `method: kubernetes`). | Set `"automated": false` in `config.json` (`UPG-05`), validate and apply the JSON patch removing `kube-rbac-proxy`, re-run live SSA dry-run asserting `containers == ['manager']`, push and sync `2.0.0`, prune the 2 HCP CRDs and 4 HCP ClusterRoles *before* taking the final clean `track-migration-step.sh` snapshot, verify VSO `2.0.0` `-o wide` columns (`$4` `HEALTHY`, `$5` `READY`), and restore auto-sync. |
| `UPG-02` | `Critical` | `metallb` (`0.15.3` -> `0.16.2`) | MetalLB `0.16.2` moves FRR into a `frrk8s` subchart (`+17` objects). Live SSA retained legacy `['speaker', 'frr', 'reloader', 'frr-metrics']` owned by `('argocd-application-controller', 'Update')`. Under `0.15.3`, `speaker` also mounts FRR volumes (`reloader`) and carries `METALLB_BGP_TYPE=frr` / `FRR_*` env vars. | Set `frrk8s.enabled: false` and `speaker.frr.enabled: false` in `values.yaml`. Set `"automated": false` in `config.json` (`UPG-05`). Inspect live `DaemonSet/metallb-speaker`, validate (`--dry-run=server`) and apply one atomic JSON patch removing the 3 FRR containers, FRR `initContainers`, FRR `volumes`, and `speaker`'s FRR `volumeMounts` and env vars, verify SSA dry-run `containers == ['speaker']`, push and sync `0.16.2`, prune `ConfigMap/metallb-frr-startup` *before* taking the final clean snapshot, verify VIPs `.20`/`.53`/`.54`, and restore auto-sync. |
| `UPG-03` | `Critical` | `longhorn` (`1.6.1` -> `1.13.0`) | Longhorn forbids skipping minor versions; requires `preUpgradeChecker.jobEnabled: false` under Argo CD; enforces `EngineImage` `cliAPIMinVersion` compatibility; has a critical attachment bug on **`open-iscsi 2.1.12`** (Longhorn `#13733`); and `1.7.3–1.10.5` are untested on K8s `1.35`. Setting `concurrent-automatic-engine-upgrade-per-node-limit: 1` can upgrade all 3 Vault Raft volumes across `zack-node-01..03` simultaneously. | Verify `dpkg -l open-iscsi` is not `2.1.12` on all 3 nodes in Wave 0. Offline-render all 7 hops pre-Wave-4A. Set `preUpgradeChecker.jobEnabled: false` on Hop 1. Transit `1.7.3–1.10.5` without long pauses to reach safe parking point `1.11.3`. Keep `concurrent-automatic-engine-upgrade-per-node-limit: 0`, inspect `EngineImage` `cliAPIMinVersion` / `incompatible` on every hop, and run serialized single-volume V1 engine upgrades (1 Vault volume at a time) at `1.8.2`, `1.10.5`, `1.12.2`, and `1.13.0`. |
| `UPG-04` | `High` | `longhorn` (`1.12.2` & `1.13.0`) + k3s `kube-router` | Stale failed `job.batch/longhorn-uninstall` existed in `longhorn-system`. Both Longhorn `1.12.2` and `1.13.0` default `networkPolicies.restrictInternalTraffic: true` (`enabled: false`, `type: "k3s"`), rendering 6 internal `NetworkPolicy` objects (`PFND-016`) enforced by k3s `kube-router` (`--disable-network-policy` is not set). None select `app: longhorn-ui`. | Delete `job.batch/longhorn-uninstall` in Wave 0. Commit validated `networkPolicies` values (default `restrictInternalTraffic: true` with `type: "k3s"`, or `restrictInternalTraffic: false`) on Step 13 (`1.11.3 -> 1.12.2`), or park safely at **`1.11.3`** if avoiding `NetworkPolicy` enforcement altogether. |
| `UPG-05` | `High` | Per-controller sync hold under `selfHeal: true` | Commit `7c7a224` enabled `selfHeal: true` on `infrastructure-controllers`, and `templatePatch` `automated: null` Strategic Merge Patch on pointer structs is fragile. | Refactored [infrastructure-controllers.yaml](../../bootstrap/applicationsets/infrastructure-controllers.yaml) to omit `automated` from base `template` and emit `spec.syncPolicy.automated` only in `templatePatch` when enabled. Verify offline with `argocd appset generate` before Wave 3A. |
| `UPG-06` | `Medium` | `homepage` (`1.13.2` -> `v2.9.1`) | Major version jump enforces strict YAML parsing and `@kubernetes/client-node 2.0.2`. `HOMEPAGE_ALLOWED_HOSTS` is already configured and zero `{{HOMEPAGE_VAR_*}}` references exist. | Pin `ghcr.io/gethomepage/homepage:v2.9.1`, verify zero `YAMLException` / RBAC errors, and confirm cluster/node widgets render. |
| `UPG-07` | `Medium` | `bookstack` (`26.5.1` -> `26.9.3`) | Enforces explicit `APP_KEY` (verified wired via `bookstack-secret/app_key`) and runs forward-only Laravel DB migrations on `192.168.1.6:3306`. Uses `strategy: Recreate` with 2 RWO PVCs. | Capture MariaDB `mysqldump` in Wave 0, allow `--timeout=180s` for `Recreate`, and verify migrations, OIDC SSO, and shelves. |
| `UPG-08` | `Low` (`Closed`) | `uptime-kuma` & `scrypted` | Completed in `6b33641` and `b567a0b`. | Keep in post-upgrade regression probes; expect brief `scrypted` downtime during Steps 19 and 22 (`zack-node-01` drain). |
| `UPG-09` | `Medium` | `cert-manager` (`v1.21.3`) & `trust-manager` (`v0.26.0`) | Removes compromised eMudhra root CAs and Go `1.26.10` CVEs. `cert-manager v1.21.3` drops 2 `cert-manager-tokenrequest` RBAC objects. `trust-manager v0.25.0` switched webhook CA bundle injection from `Certificate` to TLS `Secret`. | Upgrade `cert-manager` first, delete the 2 obsolete `cert-manager-tokenrequest` objects *before* final clean snapshot, then upgrade `trust-manager` and verify `ValidatingWebhookConfiguration/trust-manager` CA bundle and `Bundle` CRs. |
| `UPG-10` | `Low` | Legacy Helm Secrets | Pre-Argo-CD revision `1` Helm Secrets remain for `cert-manager`, `trust-manager`, and `vault-secrets-operator`. | Harmless; optionally archive and delete after Wave 6B completes. |
| `UPG-11` | `Critical` | `k3s` HA (`v1.35.4+k3s1 -> v1.35.11+k3s1 -> v1.36.7+k3s1`) | `get.k3s.io` overwrites **both** `/etc/systemd/system/k3s.service` AND `/etc/systemd/system/k3s.service.env` (where `K3S_TOKEN` and `K3S_URL` often live on followers `zack-node-02`/`03`). Losing `--disable=servicelb` re-enables KlipperLB and breaks MetalLB VIPs. Additionally, `apps/pihole/` has no `podAntiAffinity` (draining `node-03` can co-locate both Pi-holes on `node-02`), and Longhorn `node-drain-policy` blocks drain if any volume has `numberOfReplicas: 1`. | Audit `k3s.service`, `k3s.service.env`, and `/etc/rancher/k3s/config.yaml` on all 3 nodes in Wave 0 and migrate all per-node flags/tokens into `/etc/rancher/k3s/config.yaml` before Wave 6A. Verify `numberOfReplicas >= 2` on all 9 Longhorn volumes and verify `pihole-1` and `pihole-2` are not co-located on the next target node before each drain. Upgrade `node-03 -> node-02 -> node-01` (last), stepping down Vault leader before drain and waiting for `3/3` etcd, `3/3` Vault unsealed, and `9/9` Longhorn healthy between nodes. |
| `UPG-12` | `Critical` | `k3s` bundled Traefik chart `v40.x` (`v3.7.19`) + K8s `1.36` gate | Bundled Traefik Helm chart `v40.0.0` (shipped in both `v1.35.11+k3s1` and `v1.36.7+k3s1`) moved `service.type`, `service.loadBalancerIP`, `service.externalIPs`, and `service.externalTrafficPolicy` under **`service.spec.*`** and **silently ignores** legacy top-level `service.*` keys. Argo CD `v3.4.4` only supports K8s `<1.36`. | Audit `kubectl get helmchart,helmchartconfig -A -o yaml` and `/var/lib/rancher/k3s/server/manifests/*` in Wave 0; update any legacy `HelmChartConfig/traefik` `service.*` keys to `service.spec.*` in lockstep with Wave 6A. Complete Wave 4 (Longhorn `>=1.11.3`) and Wave 5 (Argo CD `>=v3.5.10`) before Wave 6B (`v1.36.7+k3s1`). De-risk Traefik `v40.x` in Wave 6A (`v1.35.11+k3s1`) before irreversible `1.36` etcd writes in Wave 6B. |
| `UPG-13` | `Critical` | `argocd` (`v3.4.4 -> v3.5.10 -> v3.6.4`) | Client-side `kubectl apply` fails on >262KB Argo CD v3 CRDs. Applying upstream `install.yaml` resets `argocd-cmd-params-cm` (`server.insecure: "true"`), causing an infinite HTTP `307` redirect loop behind Traefik `IngressRoute` (`argocd-server:80`). Argo CD `v3.5` also upgrades embedded **Helm 3 -> Helm 4 (`v4.2.0`)**, which can produce render diffs and trigger unplanned auto-syncs across all 8 Helm apps. | Apply Argo CD manifests using `kubectl apply -n argocd --server-side --force-conflicts -f ...`, immediately restore `argocd-cm` (`FND-016`), `argocd-cmd-params-cm` (`server.insecure: "true"`), and `argocd-rbac-cm`, restart `deploy/argocd-server`, and soak Wave 5A (`v3.5.10`) while verifying `oci://quay.io/jetstack/charts/*` and inspecting all 8 Helm apps under Helm 4 before advancing to Wave 5B (`v3.6.4`). |

---

## 6. Acceptance criteria, verification, and rollback invariants

### Static checks (pre-commit)

- Zero floating tags remain in `apps/` after Step 1 (`grep -rnE 'image:.*(:latest|:2(["[:space:]]|$))' apps/` returns empty).
- Every Kustomize app passes `kubectl kustomize <dir> >/dev/null` and every Helm controller passes `helm template` at its target revision.
- `argocd appset generate bootstrap/applicationsets/infrastructure-controllers.yaml` proves `"automated": false` omits `spec.syncPolicy.automated` completely.
- `python3 scripts/generate-architecture.py --check` exits `0` with every step commit.
- [findings-log.md](./findings-log.md) passes the secret-hygiene regex scan with zero findings left `Open`.

### Runtime checks (post-upgrade)

- All **3 of 3** k3s HA nodes (`zack-node-01..03`) report `Ready` on `v1.36.7+k3s1` (or `v1.35.11+k3s1` if parked at Wave 6A), `etcd` is `3/3` healthy, Klipper `servicelb` remains disabled, and bundled Traefik runs cleanly on `v3.7.19` (chart `v40.x`).
- Argo CD control plane runs `v3.6.4`, `argocd-cmd-params-cm` retains `server.insecure: "true"`, `argocd-cm` retains the `FND-016` override, and all **22 of 22** Argo CD `Application`s (`root-app` plus 21 `ApplicationSet` applications) report `Synced`, `Healthy`, and `<none>` conditions.
- All **16** HTTPS endpoints (`argocd`, `longhorn`, `vault`, `traefik`, `headlamp`, `bookstack`, `homepage`, `pihole-1`, `pihole-2`, `scrypted`, `uptime-kuma`, `plex`, `proxmox`, `synology`, `unifi`, `wireguard`) return expected HTTP status codes with `SSL_VERIFY=0`.
- Both Pi-hole VIPs (`192.168.1.53` and `192.168.1.54`) resolve internal (`argocd.teegeedoubleyou.work -> 192.168.1.20`) and external (`cloudflare.com`) queries over UDP and TCP, and `/admin/login` returns `HTTP 200`.
- All **6** `home` PVCs and all **3** `vault` PVCs (`data-vault-0..2`) match Wave 0 PV bindings; `home` PVCs retain `Prune=false`; all **9** Longhorn volumes report `attached` and `healthy` on the target engine version (`v1.13.0`, or `v1.12.2` if parked at Wave 4B Hop 6); all **9** PVs remain `Retain`.
- All **4** `VaultStaticSecret`s report `HEALTHY=True READY=True` under VSO `2.0.0`, all Certificates report `READY=True` under `cert-manager v1.21.3`, `ValidatingWebhookConfiguration/trust-manager` has a valid CA bundle, Vault remains `3/3` unsealed, and `cloudflare-kubernetes-gateway` remains `Running`.

### Rollback procedures and invariants

| Failure point | Rollback procedure and caveats |
| :--- | :--- |
| Wave 1 (`homepage`, `headlamp`) or Wave 2 (`cert-manager`, `trust-manager`) | `git pull --ff-only origin main && git revert <step-sha> --no-edit && git push origin main`. Automated sync rolls the workload back cleanly. |
| Wave 1 (`bookstack`) | `git revert <step-sha> && git push` rolls back the image. If forward-only Laravel migrations prevent `26.5.1` startup, restore `bookstack` MariaDB from the Wave 0 `mysqldump`. |
| Wave 3A (`vault-secrets-operator`) or Wave 3B (`metallb`) | `git revert <step-sha> && git push` restores `1.4.0` or `0.15.3`. Because `infrastructure-controllers` keeps `prune: false`, no CRDs or VIP pools are deleted during rollback. |
| Wave 4A / 4B (Longhorn `1.6.1 -> 1.13.0` hops) | **Longhorn does not support minor-version downgrades.** Never revert `targetRevision` to a lower Longhorn minor version after `longhorn-manager` migrates CRDs. Pause progression, inspect `longhorn-manager` logs and `volumes.longhorn.io`, fix forward within the current minor patch, or restore critical volumes from Wave 0 snapshots and off-cluster backups (`reclaimPolicy: Retain`). |
| Wave 5A / 5B (Argo CD `v3.4.4 -> v3.5.10 -> v3.6.4`) | Re-apply the prior Argo CD minor release manifest with `--server-side --force-conflicts`, restore backed-up `argocd-cm`, `argocd-cmd-params-cm`, and `argocd-rbac-cm`, and restart `deploy/argocd-server`. Live workloads stay running unaffected. |
| Wave 6A (`k3s v1.35.4+k3s1 -> v1.35.11+k3s1`) | Patch rollback within `1.35` is straightforward if needed, and any `HelmChartConfig/traefik` edit is reversible in place without touching `etcd` minor schema. |
| Wave 6B (`k3s v1.35.11+k3s1 -> v1.36.7+k3s1`) | **Kubernetes / k3s does not support in-place minor-version downgrades** after `etcd` schema writes on `v1.36`. If `zack-node-03` fails before touching `node-02`/`01`, keep it cordoned and fix forward; full rollback to `v1.35.11+k3s1` requires stopping k3s on all 3 nodes, restoring the pre-Wave-6B `etcd` snapshot (`k3s server --cluster-reset --cluster-reset-restore-path=...`) with the backed-up server token, and reinstalling `v1.35.11+k3s1`. |
