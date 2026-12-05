# Argo CD v3.4.4 homelab migration specification

## 1. Overview and scope

This specification defines the target GitOps architecture, resource ownership model, pre-migration defect fixes, and cutover requirements for migrating the homelab Kubernetes cluster from the legacy `home/` umbrella Helm chart into Argo CD v3.4.4.

### Goals

1. Migrate all 97 non-hook Kubernetes resources currently rendered by the `home/` umbrella Helm chart into discrete, single-owner Argo CD `Application` resources.
2. Consolidate the five already-adopted infrastructure controllers (`cert-manager`, `longhorn`, `metallb`, `vault`, `vault-secrets-operator`) with their companion cluster configurations under one GitOps control plane.
3. Retire the legacy `home` Helm release and delete the `home/` directory from Git without losing Longhorn PersistentVolumeClaim data or interrupting dual-instance Pi-hole DNS.
4. Establish a repeatable `AppProject`, `ApplicationSet`, and Sync Wave topology for Argo CD v3.4.4 using plain YAML and Kustomize for custom workloads and multi-source Helm Applications for upstream charts.

### Non-goals

- Upgrading application container versions or upstream Helm chart versions during the migration cutover.
- Provisioning or replacing the underlying k3s cluster, Traefik ingress controller shipped with k3s, or Vault KMS unseal infrastructure.
- Migrating external services off their host machines (`192.168.1.1`, `.5`, `.6`, `.10`, `.254`). Only their Kubernetes reverse-proxy and EndpointSlice resources move to Argo CD.

### Operational constraints (single live environment)

This homelab runs on a single live k3s HA Kubernetes cluster with no staging or test environment. Every implementation step must obey six non-destructive rules:

1. **Zero destructive mutations during adoption.** No cutover step may delete, recreate, or detach live Services, Ingresses, TLS Secrets, MetalLB IPs, Longhorn PVCs, or Vault data. (The only planned Pod replacements during cutover are two brief `Recreate` rollouts per Pi-hole instance caused by `.Chart.Name` changing from `pihole-2`/`pihole-1` to `pihole` and `checksum.config.*` updating, guarded by a pre-sync container rename patch and `--timeout=300s` while the peer instance serves DNS.)
2. **No cascade deletion on Argo CD rollback.** Omit `resources-finalizer.argocd.argoproj.io` from migrated `Application` templates and set `spec.syncPolicy.preserveResourcesOnDeletion: true` on every `ApplicationSet`. Deleting or reverting an `Application`, `ApplicationSet`, or `root-app` must leave every live workload running untouched.
3. **Read-only diff gate before every sync.** Every change must pass local rendering (`kubectl kustomize` or `helm template`), server-side dry-run or `argocd app diff --local`, and live diff review before any resource is synced.
4. **Reversible at every phase.** Keep the `home/` chart directory in Git (with a `pre-argocd-migration` tag) and keep `sh.helm.release.v1.home.*` Secrets intact through an explicit soak period (with a persistent backup in `~/.local/state/argocd-migration-backup/` outside Git and outside `/tmp`). On single-step rollback, revert Git first (`git pull --ff-only && git revert <sha> && git push`) before deleting any `Application` so running `ApplicationSet`s cannot recreate it.
5. **Mandatory Argo CD and k3s HA SME pre-deployment gate.** Before deploying any migration manifests against the live cluster, a dedicated Argo CD and Kubernetes (k3s HA) subject matter expert reviewer must audit and approve the finalized plan, test plan, tracker, and manifests. Do not apply changes to the cluster until SME review passes.
6. **Real-time read-only execution tracking.** Run a dedicated read-only execution tracker agent alongside every live cutover step, recording append-only rows in `.audit/argocd-migration.tsv` and per-step forensic bundles under `~/.local/state/argocd-migration-backup/steps/` (see [execution-tracker.md](./execution-tracker.md)).

### Cluster baseline

| Component | Current state | Namespace |
| :--- | :--- | :--- |
| Kubernetes distribution | k3s in HA mode (multi-node control plane, bundled Traefik ingress controller) | `kube-system` |
| GitOps controller | Argo CD `v3.4.4` | `argocd` |
| Git repository | `git@github.com:zacktay/argocd-config.git` (`main`) | N/A |
| Load balancer | MetalLB chart `0.15.3` (adopted in Argo CD) | `metallb-system` |
| TLS management | cert-manager chart `v1.20.2` (adopted in Argo CD) | `cert-manager` |
| Block storage | Longhorn chart `1.6.1` (adopted in Argo CD) | `longhorn-system` |
| Secrets store | HashiCorp Vault chart `v0.32.0` (adopted in Argo CD, HA 2 replicas) | `vault` |
| Secrets sync | Vault Secrets Operator chart `1.4.0` (adopted in Argo CD) | `vault-secrets-operator-system` |
| Legacy workloads | Umbrella Helm release `home` (`home/Chart.yaml` `v0.1.1`) | `home` (plus cross-namespace manifests) |

---

## 2. Architecture decisions

1. **Manifest format.** Use plain YAML with Kustomize (`kustomization.yaml`) for all custom workloads, reverse proxies, and infrastructure companion configurations. Use Argo CD multi-source Helm `Application` manifests only for upstream Helm charts (`metallb`, `cert-manager`, `longhorn`, `vault`, `vault-secrets-operator`, `headlamp`, `pihole-1`, `pihole-2`).
2. **Full retirement scope.** Include every resource currently in `home/` (`bookstack`, `pihole-1`, `pihole-2`, `scrypted`, `uptime-kuma`, `homepage`, `headlamp`, `reverse-proxy`, `traefik` dashboard, `argocd` ingress, and all companion configs for `cert-manager`, `longhorn`, `metallb`, and `vault`) so the legacy `home` Helm release can be retired completely.
3. **Orchestration model.** Use a bootstrap root `Application` (`bootstrap/root-app.yaml`) that reconciles two `AppProject` resources (`infrastructure` and `apps`) and Git-driven `ApplicationSet` generators ordered by Argo CD Sync Waves.
4. **Non-destructive phased cutover.** Adopt every migrated `Application` in Stage 1A with manual sync only (`spec.syncPolicy.automated` omitted) so Argo CD computes live diffs without mutating the cluster. Sync applications one at a time in canary order (stateless first, DNS last), run a Stage 1B soak with `automated: { prune: false, selfHeal: false }` while keeping `home/` and Helm release Secrets intact, and promote to Stage 2 (`selfHeal: true`, `prune: true` with `Prune=false` on every PVC) only after the soak passes.

---

## 3. Target repository layout

After migration and retirement of `home/`, the repository must converge on the following layout.

```text
argocd-config/
├── bootstrap/
│   ├── root-app.yaml
│   ├── projects/
│   │   ├── kustomization.yaml
│   │   ├── infrastructure-project.yaml
│   │   └── apps-project.yaml
│   └── applicationsets/
│       ├── kustomization.yaml
│       ├── infrastructure-controllers.yaml
│       ├── infrastructure-configs.yaml
│       ├── home-kustomize-apps.yaml
│       └── home-helm-apps.yaml
├── infrastructure/
│   ├── controllers/
│   │   ├── metallb/
│   │   │   ├── config.json
│   │   │   └── values.yaml
│   │   ├── cert-manager/
│   │   │   ├── config.json
│   │   │   └── values.yaml
│   │   ├── longhorn/
│   │   │   ├── config.json
│   │   │   └── values.yaml
│   │   ├── vault/
│   │   │   ├── config.json
│   │   │   └── values.yaml
│   │   ├── vault-secrets-operator/
│   │   │   ├── config.json
│   │   │   └── values.yaml
│   │   └── headlamp/
│   │       ├── config.json
│   │       └── values.yaml
│   └── configs/
│       ├── metallb-config/
│       ├── cert-manager-config/
│       ├── vault-config/
│       ├── longhorn-config/
│       ├── traefik-config/
│       ├── argocd-config/
│       └── headlamp-config/
├── apps/
│   ├── home-base/
│   ├── reverse-proxy/
│   ├── bookstack/
│   ├── pihole/
│   │   ├── values-common.yaml
│   │   ├── pihole-1/
│   │   │   ├── config.json
│   │   │   └── values.yaml
│   │   └── pihole-2/
│   │       ├── config.json
│   │       └── values.yaml
│   ├── scrypted/
│   ├── uptime-kuma/
│   └── homepage/
├── scripts/
│   ├── generate-architecture.py
│   └── track-migration-step.sh
├── specs/
│   └── argocd_migration/
│       ├── spec.md
│       ├── plan.md
│       ├── test-plan.md
│       └── execution-tracker.md
├── .github/
│   └── workflows/
│       └── update-architecture.yml
├── ARCHITECTURE.md
└── README.md
```

Each Kustomize directory under `infrastructure/configs/*` and `apps/*` (except `apps/pihole/`) contains a `kustomization.yaml` and focused per-resource YAML files. Each upstream Helm directory under `infrastructure/controllers/*` and `apps/pihole/pihole-*` contains a `config.json` consumed by an `ApplicationSet` Git files generator and a `values.yaml` referenced through Argo CD multi-source `$values`.

---

## 4. Argo CD v3.4.4 control-plane design

### 4.1 Resource tracking and sync options

Argo CD v3.x defaults to annotation-based resource tracking (`application.resourceTrackingMethod: annotation` in `argocd-cm`). This spec relies on annotation tracking rather than the legacy `app.kubernetes.io/instance` label method because live Deployments for `home-scrypted`, `home-uptime-kuma`, and `home-headlamp` already set `app.kubernetes.io/instance: home` in their immutable `spec.selector.matchLabels`.

All generated `Application` manifests and `ApplicationSet` controllers must enforce the following non-destructive defaults:

- `ApplicationSet` deletion protection: Set `spec.syncPolicy.preserveResourcesOnDeletion: true` on every `ApplicationSet`, and omit `resources-finalizer.argocd.argoproj.io` from `spec.template.metadata.finalizers`. Editing, disabling, or deleting an `ApplicationSet` or `Application` removes only Argo CD tracking metadata and never deletes live Kubernetes resources.
- `syncOptions`:
  - `ServerSideApply=true` (required for large CRDs in `cert-manager`, `longhorn`, `metallb`, and `vault-secrets-operator`, and clean ownership transitions from Helm).
  - `RespectIgnoreDifferences=true` (prevents controller-mutated fields from blocking healthy syncs).
  - `CreateNamespace=false` during Stage 1 adoption (all target namespaces already exist in the cluster). Stage 2 may enable `CreateNamespace=true` for disaster recovery after validating namespace labels.
- PVC and volume protection: Every `PersistentVolumeClaim` manifest (and every Helm chart PVC value block) must carry the annotation `argocd.argoproj.io/sync-options: Prune=false`. Verify underlying Longhorn `PersistentVolume` objects use `persistentVolumeReclaimPolicy: Retain` before cutover so even an out-of-band PVC delete cannot destroy volume data.

### 4.2 AppProject isolation

Define two `AppProject` objects in namespace `argocd`.

| AppProject | Allowed `sourceRepos` | Allowed `destinations` | Cluster resources |
| :--- | :--- | :--- | :--- |
| `infrastructure` | `git@github.com:zacktay/argocd-config.git`, `https://metallb.github.io/metallb`, `quay.io/jetstack/charts` (or `oci://quay.io/jetstack/charts`, matching live `argocd repo list`), `https://charts.longhorn.io`, `https://helm.releases.hashicorp.com`, `https://kubernetes-sigs.github.io/headlamp/` | `argocd`, `cert-manager`, `kube-system`, `longhorn-system`, `metallb-system`, `vault`, `vault-secrets-operator-system` | Allow all (`group: '*', kind: '*'`) for CRDs, webhooks, `ClusterIssuer`, `ClusterRole`, and `ClusterRoleBinding`. |
| `apps` | `git@github.com:zacktay/argocd-config.git`, `https://mojo2600.github.io/pihole-kubernetes` | `home` | Restrict `clusterResourceWhitelist` to `rbac.authorization.k8s.io/ClusterRole` and `rbac.authorization.k8s.io/ClusterRoleBinding` (required solely by `homepage`). |

### 4.3 Sync Wave ordering

Order reconciliation across five waves using the `argocd.argoproj.io/sync-wave` annotation on each `Application` generated by the `ApplicationSet` templates.

```mermaid
flowchart TD
    W_NEG["Wave -1: Bootstrap (AppProjects, ApplicationSets)"] --> W0["Wave 0: Infra Controllers (metallb, cert-manager, longhorn, vault, vault-secrets-operator)"]
    W0 --> W1["Wave 1: Infra Configs and Base (metallb-config, cert-manager-config, vault-config, longhorn-config, traefik-config, argocd-config, headlamp-config, home-base)"]
    W1 --> W2["Wave 2: Platform and Edge (headlamp, reverse-proxy)"]
    W2 --> W3["Wave 3: Home Workloads (bookstack, pihole-1, pihole-2, scrypted, uptime-kuma, homepage)"]
```

| Wave | Applications | Dependency satisfied |
| :--- | :--- | :--- |
| `-1` | `root-app` child manifests (`AppProject`s and `ApplicationSet`s) | Registers projects and generators before child apps sync. |
| `0` | `metallb`, `cert-manager`, `longhorn`, `vault`, `vault-secrets-operator` | Installs CRDs, admission webhooks, storage drivers, and secret operators. |
| `1` | `metallb-config`, `cert-manager-config`, `vault-config`, `longhorn-config`, `traefik-config`, `argocd-config`, `headlamp-config`, `home-base` | Creates IP pools, `ClusterIssuer`s, `VaultConnection`s, `VaultAuth`s, shared `VaultStaticSecret`s, and control-plane ingresses. |
| `2` | `headlamp`, `reverse-proxy` | Consumes `headlamp-secret`, `letsencrypt-cluster-issuer`, and Traefik `IngressRoute` CRDs. |
| `3` | `bookstack`, `pihole-1`, `pihole-2`, `scrypted`, `uptime-kuma`, `homepage` | Consumes Longhorn storage, `pihole-secret` and `bookstack-secret`, MetalLB IPs, and TLS issuers. |

### 4.4 Multi-source Helm pattern

Every upstream Helm `Application` (five infrastructure controllers, `headlamp`, `pihole-1`, and `pihole-2`) must use Argo CD multi-source `spec.sources` so chart versions stay pinned in Git while value files remain versioned in this repository.

```yaml
spec:
  sources:
    - repoURL: https://mojo2600.github.io/pihole-kubernetes
      chart: pihole
      targetRevision: "2.36.0"
      helm:
        releaseName: home
        valueFiles:
          - $values/apps/pihole/values-common.yaml
          - $values/apps/pihole/pihole-1/values.yaml
    - repoURL: git@github.com:zacktay/argocd-config.git
      targetRevision: main
      ref: values
```

Note on OCI registries: `cert-manager` uses the OCI registry base (`quay.io/jetstack/charts` or `oci://quay.io/jetstack/charts`, matching the live repository registration confirmed in Phase 0 `argocd repo list`) paired with `chart: cert-manager`. Never repeat `/cert-manager` in `repoURL` when `chart: cert-manager` is set.

---

## 5. Current-state resource inventory and pre-migration defects

### 5.1 Current service and namespace topology

The living version of these topology diagrams and live inventory tables is maintained at the repository root in [`ARCHITECTURE.md`](../../ARCHITECTURE.md), generated by `scripts/generate-architecture.py` and kept up to date automatically by `.github/workflows/update-architecture.yml` on every manifest change.

The cluster currently spans eight namespaces (`metallb-system`, `kube-system`, `argocd`, `cert-manager`, `vault`, `vault-secrets-operator-system`, `longhorn-system`, and `home`) plus five external LAN hosts reached through Kubernetes `EndpointSlice` objects.

#### Namespace inventory and network traffic flow

```mermaid
flowchart TB
    LAN["LAN Clients"]

    subgraph NS_METALLB["Namespace: metallb-system"]
        MLB["MetalLB Controller and Speaker (Pool 192.168.1.20-250)"]
    end

    subgraph NS_KUBE["Namespace: kube-system"]
        TRK["Traefik Ingress Controller (VIP 192.168.1.20)"]
        TRKD["traefik-dashboard :9000"]
        HL["home-headlamp :80"]
    end

    subgraph NS_ARGOCD["Namespace: argocd"]
        ARGO["Argo CD v3.4.4 (argocd-server :80)"]
    end

    subgraph NS_LONGHORN["Namespace: longhorn-system"]
        LH["Longhorn UI (longhorn-frontend :80)"]
    end

    subgraph NS_VAULT["Namespace: vault"]
        VLT["Vault HA (vault-0, vault-1 :8200)"]
    end

    subgraph NS_HOME["Namespace: home"]
        PH1["home-pihole-1 (VIP 192.168.1.53 DNS and Web)"]
        PH2["home-pihole-2 (VIP 192.168.1.54 DNS and Web)"]
        BS["bookstack-web :8080"]
        HP["homepage :3000"]
        SCR["home-scrypted :11080 (hostNetwork, zack-node-01)"]
        UK["home-uptime-kuma :80 to :3001"]
        RP["reverse-proxy (5 IngressRoutes and EndpointSlices)"]
    end

    subgraph EXT["External LAN and Identity Services"]
        MARIADB["External MariaDB (192.168.1.6:3306)"]
        AUTHENTIK["Authentik OIDC (authentik.teegeedoubleyou.work)"]
        NAS["Synology :5001 and Plex :32400 (192.168.1.5)"]
        PVE["Proxmox :8006 (192.168.1.10)"]
        UNIFI["UniFi :443 (192.168.1.1)"]
        WG["WireGuard :10086 (192.168.1.254)"]
    end

    MLB -. "Assigns L2 VIP 192.168.1.20" .-> TRK
    MLB -. "Assigns L2 VIP 192.168.1.53" .-> PH1
    MLB -. "Assigns L2 VIP 192.168.1.54" .-> PH2

    LAN -- "Primary DNS (UDP and TCP 53)" --> PH1
    LAN -- "Secondary DNS (UDP and TCP 53)" --> PH2
    LAN -- "HTTPS *.teegeedoubleyou.work (192.168.1.20)" --> TRK

    TRK --> TRKD
    TRK --> HL
    TRK --> ARGO
    TRK --> LH
    TRK --> VLT
    TRK --> PH1
    TRK --> PH2
    TRK --> BS
    TRK --> HP
    TRK --> SCR
    TRK --> UK
    TRK --> RP

    BS -- "SQL via bookstack-mysql EndpointSlice" --> MARIADB
    BS -- "OIDC SSO" --> AUTHENTIK
    RP -- "ServersTransport (insecureSkipVerify)" --> NAS
    RP --> PVE
    RP --> UNIFI
    RP --> WG
```

#### Platform interconnections (Secrets, TLS, Storage, and Cluster API)

```mermaid
flowchart LR
    subgraph SECRETS["Secrets Pipeline (vault and vault-secrets-operator-system)"]
        VAULT["Vault HA (KV v2 mount: secret)"]
        VSO["Vault Secrets Operator"]
        VAULT -- "Kubernetes auth (vso-app-role)" --> VSO
    end

    subgraph TLS["TLS Pipeline (cert-manager)"]
        CM["cert-manager Controller"]
        LE["ClusterIssuer: letsencrypt-cluster-issuer"]
        CA["ClusterIssuer: home-ca-issuer and selfsigned-issuer"]
        CF["Cloudflare DNS API"]
        CM --> LE
        CM --> CA
        LE -- "DNS-01 challenge" --> CF
    end

    subgraph STORAGE["Storage Layer (longhorn-system)"]
        LHM["Longhorn (StorageClass: longhorn)"]
    end

    subgraph CONSUMERS["Cluster Consumers and API Clients"]
        CF_SEC["cert-manager/cloudflare-secret"]
        HL_SEC["kube-system/headlamp-secret"]
        PH_SEC["home/pihole-secret (pihole-1 and pihole-2)"]
        BS_SEC["home/bookstack-secret (bookstack-web)"]
        CERTS["16 TLS Secrets across argocd, vault, longhorn-system, kube-system, home"]
        PVCS["6 Longhorn PVCs in home (bookstack x2, pihole-1, pihole-2, scrypted, uptime-kuma)"]
        K8SAPI["Kubernetes API Server"]
        HP_API["home/homepage (ClusterRole: pods, nodes, ingresses, metrics)"]
        HL_API["kube-system/home-headlamp (ClusterRoleBinding: admin)"]
        ARGO_API["argocd/argocd v3.4.4 (GitOps reconciliation)"]
    end

    VSO -- "secret/cloudflare" --> CF_SEC
    CF_SEC --> LE
    VSO -- "secret/headlamp" --> HL_SEC
    VSO -- "secret/pihole" --> PH_SEC
    VSO -- "secret/bookstack" --> BS_SEC

    LE -- "Issues and renews" --> CERTS
    LHM -- "Provisions RWO volumes" --> PVCS

    HP_API -- "Read-only cluster discovery" --> K8SAPI
    HL_API -- "Cluster UI management" --> K8SAPI
    ARGO_API -- "Reconciles Git to cluster" --> K8SAPI
```

### 5.2 Complete rendered resource inventory

Running the following command against commit `26f2570` renders 99 manifests total: 97 live Kubernetes resources across 7 namespaces plus 2 duplicate `helm.sh/hook: test` Pods (`home-smoke-test`, which Argo CD ignores by default).

```bash
helm template home ./home --namespace home | awk '
/^---/ { if (kind != "") print kind "|" (ns == "" ? "<none>" : ns) "|" name; kind=""; name=""; ns=""; in_meta=0; next }
/^kind: / { gsub(/"/, "", $2); kind=$2; next }
/^metadata:/ { in_meta=1; next }
in_meta && /^[^ ]/ { in_meta=0 }
in_meta && /^  name: / { gsub(/"/, "", $2); name=$2 }
in_meta && /^  namespace: / { gsub(/"/, "", $2); ns=$2 }
END { if (kind != "") print kind "|" (ns == "" ? "<none>" : ns) "|" name }
' | sort | uniq -c
```

Every non-hook resource maps to exactly one target Argo CD `Application`.

| Source chart in `home/` | Rendered resource count | Live namespace(s) | Target Argo CD `Application` | Target path |
| :--- | :---: | :--- | :--- | :--- |
| `charts/metallb` | 2 (`IPAddressPool`, `L2Advertisement`) | `metallb-system` | `metallb-config` | `infrastructure/configs/metallb-config/` |
| `charts/cert-manager` | 5 (3 `ClusterIssuer`, 2 `Certificate`) | cluster, `cert-manager`, `home` | `cert-manager-config` | `infrastructure/configs/cert-manager-config/` |
| `charts/vault` (RBAC + Ingress) | 3 (`Ingress`, `ClusterRole`, `ClusterRoleBinding`) | `vault`, cluster | `vault-config` | `infrastructure/configs/vault-config/` |
| `charts/vault` (cert-manager VSO) | 3 (`VaultConnection`, `VaultAuth`, `VaultStaticSecret/cloudflare-token`) | `cert-manager` | `cert-manager-config` | `infrastructure/configs/cert-manager-config/` |
| `charts/vault` (kube-system VSO) | 3 (`VaultConnection`, `VaultAuth`, `VaultStaticSecret/headlamp-password`) | `kube-system` | `headlamp-config` | `infrastructure/configs/headlamp-config/` |
| `charts/vault` (home VSO shared) | 3 (`VaultConnection`, `VaultAuth`, `VaultStaticSecret/pihole-password`) | `home` | `home-base` | `apps/home-base/` |
| `charts/vault` (bookstack VSO) | 1 (`VaultStaticSecret/bookstack-password`) | `home` | `bookstack` | `apps/bookstack/` |
| `charts/longhorn` | 2 (`Ingress`, duplicate `Service` to drop) | `longhorn-system` | `longhorn-config` (Ingress only) | `infrastructure/configs/longhorn-config/` |
| `charts/traefik` | 2 (`Service`, `Ingress`) | `kube-system` | `traefik-config` | `infrastructure/configs/traefik-config/` |
| `charts/argocd` | 1 (`IngressRoute`, plus new `Certificate`) | `argocd` | `argocd-config` | `infrastructure/configs/argocd-config/` |
| `headlamp-0.43.0.tgz` | 6 (`Deployment`, `Service`, `Ingress`, `ServiceAccount`, `ClusterRoleBinding`, `Secret/oidc`) | `kube-system`, cluster | `headlamp` | `infrastructure/controllers/headlamp/` |
| `charts/reverse-proxy` | 25 (5 services x 5 objects: `Certificate`, `ServersTransport`, `Service`, `EndpointSlice`, `IngressRoute`) | `home` | `reverse-proxy` | `apps/reverse-proxy/` |
| `charts/bookstack` | 7 (`Deployment`, 2 `Service`, `EndpointSlice`, `Ingress`, 2 `PersistentVolumeClaim`) | `home` | `bookstack` | `apps/bookstack/` |
| `pihole-2.36.0.tgz` (`pihole-1`) | 9 (`Deployment`, 3 `Service`, 3 `ConfigMap`, `Ingress`, `PersistentVolumeClaim`; excludes test Pod) | `home` | `pihole-1` | `apps/pihole/pihole-1/` |
| `pihole-2.36.0.tgz` (`pihole-2`) | 9 (`Deployment`, 3 `Service`, 3 `ConfigMap`, `Ingress`, `PersistentVolumeClaim`; excludes test Pod) | `home` | `pihole-2` | `apps/pihole/pihole-2/` |
| `charts/scrypted` | 4 (`Deployment`, `Service`, `Ingress`, `PersistentVolumeClaim`) | `home` | `scrypted` | `apps/scrypted/` |
| `charts/uptime-kuma` | 4 (`Deployment`, `Service`, `Ingress`, `PersistentVolumeClaim`) | `home` | `uptime-kuma` | `apps/uptime-kuma/` |
| `charts/homepage` | 8 (`Deployment`, `Service`, `Ingress`, `ConfigMap`, `ServiceAccount`, `Secret`, `ClusterRole`, `ClusterRoleBinding`) | `home`, cluster | `homepage` | `apps/homepage/` |

Note on `pihole-1` and `pihole-2` counts: each instance renders 9 non-hook objects (`Deployment`, `Service` x3 for DNS TCP, DNS UDP, Web, `ConfigMap` x3 for adlists, custom-dnsmasq, whitelist, `Ingress`, `PersistentVolumeClaim`) because `serviceDhcp.enabled: false` and `admin.existingSecret: pihole-secret` suppress the DHCP Service and generated password Secret. Total across all rows: 2 + 5 + 3 + 3 + 3 + 3 + 1 + 2 + 2 + 1 + 6 + 25 + 7 + 9 + 9 + 4 + 4 + 8 = 97 non-hook resources.

### 5.3 Stateful storage inventory (Longhorn PVCs)

All six PVCs reside in namespace `home` and use `storageClassName: longhorn` with `ReadWriteOnce`.

| PVC name | Owner app | Requested size | Mount path | Adoption rule |
| :--- | :--- | :--- | :--- | :--- |
| `bookstack-uploads-pvc` | `bookstack` | `500Mi` | `/var/www/bookstack/public/uploads` | Keep exact name. Set `storageClassName: longhorn` and `argocd.argoproj.io/sync-options: Prune=false`. |
| `bookstack-storage-uploads-pvc` | `bookstack` | `1Gi` | `/var/www/bookstack/storage/uploads` | Keep exact name. Set `storageClassName: longhorn` and `argocd.argoproj.io/sync-options: Prune=false`. |
| `home-scrypted` | `scrypted` | `10Gi` | `/server/volume` | Keep exact name. Set `storageClassName: longhorn` and `argocd.argoproj.io/sync-options: Prune=false`. |
| `home-uptime-kuma` | `uptime-kuma` | `2Gi` | `/app/data` | Keep exact name. Set `storageClassName: longhorn` and `argocd.argoproj.io/sync-options: Prune=false`. |
| `home-pihole-1` | `pihole-1` | `1Gi` | Pi-hole `/etc/pihole` | Preserve via `helm.releaseName: home` + `nameOverride: pihole-1`. Add `Prune=false` via `persistentVolumeClaim.annotations`. |
| `home-pihole-2` | `pihole-2` | `1Gi` | Pi-hole `/etc/pihole` | Preserve via `helm.releaseName: home` + `nameOverride: pihole-2`. Add `Prune=false` via `persistentVolumeClaim.annotations`. |

### 5.4 Immutable Deployment selectors

Kubernetes rejects patches that change `spec.selector.matchLabels` on an existing Deployment. Every migrated manifest must preserve the exact live selector labels during adoption so Argo CD adopts Deployments in place without Pod recreation.

| Deployment name | Namespace | Strategy | Immutable `spec.selector.matchLabels` |
| :--- | :--- | :--- | :--- |
| `bookstack-web` | `home` | `Recreate` | `app: bookstack-web` |
| `homepage` | `home` | `RollingUpdate` | `app.kubernetes.io/name: homepage` |
| `home-headlamp` | `kube-system` | `RollingUpdate` | `app.kubernetes.io/name: headlamp`, `app.kubernetes.io/instance: home` |
| `home-pihole-1` | `home` | `Recreate` | `app: pihole-1`, `release: home` |
| `home-pihole-2` | `home` | `Recreate` | `app: pihole-2`, `release: home` |
| `home-scrypted` | `home` | `Recreate` | `app.kubernetes.io/name: scrypted`, `app.kubernetes.io/instance: home` |
| `home-uptime-kuma` | `home` | `Recreate` | `app.kubernetes.io/name: uptime-kuma`, `app.kubernetes.io/instance: home` |

### 5.5 Network, TLS, and Vault dependency matrix

**MetalLB address assignments:**
- Pool `production`: `192.168.1.20-192.168.1.250` (`autoAssign: true`, advertised by `L2Advertisement/production`).
- Traefik ingress VIP: `192.168.1.20` (target for all `*.teegeedoubleyou.work` DNS records in Pi-hole `FTLCONF_dns_hosts`).
- `pihole-1`: `192.168.1.53` (shared across `home-pihole-1-dns-tcp`, `home-pihole-1-dns-udp`, `home-pihole-1-web` via `metallb.io/allow-shared-ip: pihole-svc`).
- `pihole-2`: `192.168.1.54` (shared across `home-pihole-2-dns-tcp`, `home-pihole-2-dns-udp`, `home-pihole-2-web` via `metallb.io/allow-shared-ip: pihole-svc`).

**TLS endpoints (all issued by `ClusterIssuer/letsencrypt-cluster-issuer`):**

| Hostname | Kind | Namespace | TLS Secret | Backend target |
| :--- | :--- | :--- | :--- | :--- |
| `argocd.teegeedoubleyou.work` | `IngressRoute` | `argocd` | `argocd-tls-secret` | `argocd-server:80` |
| `longhorn.teegeedoubleyou.work` | `Ingress` | `longhorn-system` | `longhorn-tls-secret` | `longhorn-frontend:80` |
| `vault.teegeedoubleyou.work` | `Ingress` | `vault` | `tls-vault-cert` | `vault:8200` |
| `traefik.teegeedoubleyou.work` | `Ingress` | `kube-system` | `traefik-tls-secret` | `traefik-dashboard:9000` |
| `headlamp.teegeedoubleyou.work` | `Ingress` | `kube-system` | `headlamp-tls-secret` | `home-headlamp:80` |
| `bookstack.teegeedoubleyou.work` | `Ingress` | `home` | `bookstack-tls-secret` | `bookstack-web:8080` |
| `homepage.teegeedoubleyou.work` | `Ingress` | `home` | `homepage-tls-secret` | `homepage:3000` |
| `pihole-1.teegeedoubleyou.work` | `Ingress` | `home` | `pihole-1-tls-secret` | `home-pihole-1-web:80` |
| `pihole-2.teegeedoubleyou.work` | `Ingress` | `home` | `pihole-2-tls-secret` | `home-pihole-2-web:80` |
| `scrypted.teegeedoubleyou.work` | `Ingress` | `home` | `scrypted-tls-secret` | `home-scrypted:11080` |
| `uptime-kuma.teegeedoubleyou.work` | `Ingress` | `home` | `uptime-kuma-tls-secret` | `home-uptime-kuma:80` |
| `plex.teegeedoubleyou.work` | `IngressRoute` + `Certificate` | `home` | `plex-ui-tls` | `192.168.1.5:32400` (`https`, insecureSkipVerify) |
| `proxmox.teegeedoubleyou.work` | `IngressRoute` + `Certificate` | `home` | `proxmox-ui-tls` | `192.168.1.10:8006` (`https`, insecureSkipVerify) |
| `synology.teegeedoubleyou.work` | `IngressRoute` + `Certificate` | `home` | `synology-ui-tls` | `192.168.1.5:5001` (`https`, insecureSkipVerify) |
| `unifi.teegeedoubleyou.work` | `IngressRoute` + `Certificate` | `home` | `unifi-ui-tls` | `192.168.1.1:443` (`https`, insecureSkipVerify) |
| `wireguard.teegeedoubleyou.work` | `IngressRoute` + `Certificate` | `home` | `wireguard-ui-tls` | `192.168.1.254:10086` (`http`, insecureSkipVerify) |

**Vault KV v2 dependencies (mount `secret`, Kubernetes auth role `vso-app-role`, `refreshAfter: 1h`):**

| `VaultStaticSecret` | Namespace | Vault KV path | Target Kubernetes Secret | Consumer(s) |
| :--- | :--- | :--- | :--- | :--- |
| `cloudflare-token` | `cert-manager` | `secret/cloudflare` | `cloudflare-secret` (`api_token`) | `ClusterIssuer/letsencrypt-cluster-issuer` |
| `headlamp-password` | `kube-system` | `secret/headlamp` | `headlamp-secret` | `Deployment/home-headlamp` |
| `pihole-password` | `home` | `secret/pihole` | `pihole-secret` (`password`) | `pihole-1` and `pihole-2` |
| `bookstack-password` | `home` | `secret/bookstack` | `bookstack-secret` (`app_key`, `password`, `client_id`, `client_secret`) | `Deployment/bookstack-web` |

### 5.6 Pre-migration defects to remediate

Each defect below was identified in the current repository and must be fixed as part of the migration implementation.

| ID | Current file | Defect | Required fix |
| :--- | :--- | :--- | :--- |
| `DEF-01` | `home/charts/longhorn/templates/service.yaml` | Re-declares `Service/longhorn-frontend` in `longhorn-system`, conflicting with the upstream `longhorn` Argo CD Application. | Drop `service.yaml` from `longhorn-config`. Manage only `Ingress/longhorn-ingress` in `longhorn-config`. |
| `DEF-02` | `home/charts/vault/templates/vaultauth.yaml` | Places `namespace: home` inside `spec` (Vault Enterprise namespace) instead of `metadata.namespace`. | Move `namespace: home` into `metadata` and remove `spec.namespace` in `apps/home-base/vault-auth.yaml`. |
| `DEF-03` | `home/charts/argocd/templates/ingress.yaml` | Defines `IngressRoute/argocd-ingressroute` using `tls.secretName: argocd-tls-secret` with no `cert-manager.io/v1` `Certificate` object (Traefik `IngressRoute` does not trigger cert-manager ingress-shim). | Add `Certificate/argocd-tls-cert` in `infrastructure/configs/argocd-config/` targeting `secretName: argocd-tls-secret` and `letsencrypt-cluster-issuer`. |
| `DEF-04` | `home/charts/cert-manager/templates/letsencrypt-certificate.yaml` | Omits `metadata.namespace`, causing `Certificate/letsencrypt-certificate` (`teegeedoubleyou.work`) to land in `home` instead of `cert-manager`. | Verify during Phase 0 whether any workload consumes `letsencrypt-certificate-secret` in `home`. If retained, place it in `apps/home-base/` (`project: apps`, destination `home`) because `AppProject/infrastructure` excludes `home`; otherwise retire it. |
| `DEF-05` | `infrastructure/vault/application.yaml` | Configures only `server.ha.enabled: true` and `replicas: 2`. Live cluster may hold additional Helm values such as Raft config, storage, or AWS KMS auto-unseal. | Export live `kubectl get sts,cm -n vault -o yaml` (and `helm get values vault -n vault -o yaml` without `-a` if `vault` appears in `helm list -A`) during Phase 0 and reconcile non-secret values into `infrastructure/controllers/vault/values.yaml` before syncing. |
| `DEF-06` | `infrastructure/vault-secret-operator/` and `infrastructure/headlamp/application.yaml` | Directory name drops the plural `s` (`vault-secret-operator` vs `vault-secrets-operator`), and `infrastructure/headlamp/application.yaml` is an empty untracked file. | Standardize directory name to `infrastructure/controllers/vault-secrets-operator/` and populate `infrastructure/controllers/headlamp/` properly. |
| `DEF-07` | `home/charts/vault/templates/vaultstaticsecret.yaml` | Both `pihole-1` and `pihole-2` consume `pihole-secret` created by `VaultStaticSecret/pihole-password`. Placing it in either Pi-hole app creates asymmetric coupling; placing it in both creates an Argo CD ownership collision. | Assign `VaultStaticSecret/pihole-password` exclusively to `apps/home-base/` (Wave 1). |
| `DEF-08` | `home/charts/{bookstack,scrypted,uptime-kuma}/templates/pvc.yaml` | Templates `storageClassName: {{ .Values.global.storageClassName }}` from the umbrella chart. | Set `storageClassName: longhorn` explicitly in standalone plain YAML manifests. |
| `DEF-09` | `home/charts/homepage/templates/deploment.yaml` and `configmap.yaml` | Misspelled filename `deploment.yaml`, plus uncommitted edits in `configmap.yaml` that add Argo CD and move Headlamp under Monitoring & Routing. | Rename to `deployment.yaml` under `apps/homepage/` and carry forward the updated `configmap.yaml` (including Argo CD). |
| `DEF-10` | `home/charts/traefik/values.yaml` and `home/charts/nfs-csi/` | `traefik-dashboard` is `type: ClusterIP` but carries an unused `metallb.universe.tf/loadBalancerIPs: "192.168.1.20"` annotation. `home/charts/nfs-csi/` is empty, and `home/charts/*.tgz` archives are vendored binaries. | Remove the stale MetalLB annotation from `traefik-dashboard` (verify live Service diff first) and remove `home/` (including `nfs-csi/` and `*.tgz`) in Phase 5. |

---

## 6. Layer specifications

### 6.1 Infrastructure controllers (Wave 0 and Wave 2)

Manage all six upstream charts through `bootstrap/applicationsets/infrastructure-controllers.yaml` using a Git files generator matching `infrastructure/controllers/*/config.json`.

| Application | Wave | Repo URL | Chart | Version | Namespace | Key requirements |
| :--- | :---: | :--- | :--- | :--- | :--- | :--- |
| `metallb` | `0` | `https://metallb.github.io/metallb` | `metallb` | `0.15.3` | `metallb-system` | Keep `ServerSideApply=true`. Ignore webhook `caBundle` drift if surfaced by `argocd app diff`. |
| `cert-manager` | `0` | `quay.io/jetstack/charts` (or live OCI base from `argocd repo list`) | `cert-manager` | `v1.20.2` | `cert-manager` | `values.yaml` sets `crds.enabled: true`. Never repeat `/cert-manager` in `repoURL` when `chart: cert-manager` is set. Audit during Phase 0 whether `trust-manager` is installed in `cert-manager` namespace and add Step 9b if present. |
| `longhorn` | `0` | `https://charts.longhorn.io` | `longhorn` | `1.6.1` | `longhorn-system` | Reconcile live Helm values in Phase 0. Keep `prune: false` permanently on the controller app to prevent accidental CRD or storage engine deletion. |
| `vault` | `0` | `https://helm.releases.hashicorp.com` | `vault` | `v0.32.0` | `vault` | `values.yaml` sets `server.ha.enabled: true`, `server.ha.replicas: 2`, plus audited live Raft/seal values. Keep `prune: false` permanently and require zero `StatefulSet/vault` `spec.template` diff (2-node Raft has zero fault tolerance). Take a Raft snapshot in Phase 0 if Raft is active. |
| `vault-secrets-operator` | `0` | `https://helm.releases.hashicorp.com` | `vault-secrets-operator` | `1.4.0` | `vault-secrets-operator-system` | Standardize folder name to `vault-secrets-operator`. |
| `headlamp` | `2` | `https://kubernetes-sigs.github.io/headlamp/` | `headlamp` | `0.43.0` | `kube-system` | Set `helm.releaseName: home` in multi-source config so Deployment, Service, Ingress, and `ClusterRoleBinding/home-headlamp-admin` adopt in place. Preserve `namespaceOverride: kube-system`, `unsafeUseServiceAccountToken: true`, `externalSecret.enabled: true` (`headlamp-secret`, `hasScopes: true`), and Ingress `headlamp.teegeedoubleyou.work`. |

### 6.2 Infrastructure companion configs (Wave 1)

Manage all seven plain-YAML Kustomize folders through `bootstrap/applicationsets/infrastructure-configs.yaml` (project `infrastructure`, Wave `1`).

1. **`metallb-config`** (`metallb-system`): `ip-pool.yaml` (`IPAddressPool/production`, `192.168.1.20-192.168.1.250`, `autoAssign: true`) and `l2-advertisement.yaml` (`L2Advertisement/production`).
2. **`cert-manager-config`** (`cert-manager`): `selfsigned-issuer.yaml`, `home-ca-certificate.yaml`, `home-ca-issuer.yaml`, `letsencrypt-issuer.yaml` (Cloudflare DNS-01 using `cloudflare-secret`), `vault-connection.yaml`, `vault-auth.yaml`, and `vault-static-secret.yaml` (`cloudflare-token`). If `letsencrypt-certificate.yaml` is retained (`DEF-04`), place it in `apps/home-base/` (`project: apps`) rather than `cert-manager-config` so `AppProject/infrastructure` destination boundaries stay strict.
3. **`vault-config`** (`vault`): `ingress.yaml` (`vault.teegeedoubleyou.work`, `tls-vault-cert`, backend `vault:8200`) and `rbac.yaml` (`ClusterRole/vault-sa-reviewer` and `ClusterRoleBinding/vault-sa-reviewer-binding`).
4. **`longhorn-config`** (`longhorn-system`): `ingress.yaml` (`longhorn.teegeedoubleyou.work`, `longhorn-tls-secret`, backend `longhorn-frontend:80`). Do not include `Service/longhorn-frontend` (`DEF-01`).
5. **`traefik-config`** (`kube-system`): `service.yaml` (`traefik-dashboard`, `ClusterIP`, port `9000` -> `traefik`, selector `app.kubernetes.io/instance: traefik-kube-system`, `app.kubernetes.io/name: traefik`) and `ingress.yaml` (`traefik.teegeedoubleyou.work`, `traefik-tls-secret`).
6. **`argocd-config`** (`argocd`): `certificate.yaml` (`Certificate/argocd-tls-cert`, `secretName: argocd-tls-secret`, `letsencrypt-cluster-issuer`) and `ingressroute.yaml` (`IngressRoute/argocd-ingressroute`, `Host(argocd.teegeedoubleyou.work)`, backend `argocd-server:80`).
7. **`headlamp-config`** (`kube-system`): `vault-connection.yaml`, `vault-auth.yaml`, and `vault-static-secret.yaml` (`headlamp-password` -> `headlamp-secret`).

### 6.3 Home applications (Waves 1, 2, and 3)

Manage all `apps/` workloads under `AppProject/apps` targeting namespace `home`.

1. **`home-base`** (Wave `1`, Kustomize):
   - `vault-connection.yaml` (`VaultConnection/vault-connection` pointing to `http://vault.vault.svc.cluster.local:8200`).
   - `vault-auth.yaml` (`VaultAuth/vault-auth` with `metadata.namespace: home`, Kubernetes auth role `vso-app-role`, serviceAccount `default`).
   - `pihole-secret.yaml` (`VaultStaticSecret/pihole-password` syncing `secret/pihole` to `pihole-secret`).
2. **`reverse-proxy`** (Wave `2`, Kustomize):
   - Five self-contained manifests (`plex.yaml`, `proxmox.yaml`, `synology.yaml`, `unifi.yaml`, `wireguard.yaml`), each defining `Certificate`, `ServersTransport`, headless `Service`, `EndpointSlice`, and `IngressRoute`.
3. **`bookstack`** (Wave `3`, Kustomize):
   - `vault-static-secret.yaml` (`bookstack-password` -> `bookstack-secret`).
   - `pvc.yaml` (`bookstack-uploads-pvc` `500Mi`, `bookstack-storage-uploads-pvc` `1Gi`, both with `storageClassName: longhorn` and `Prune=false`).
   - `mysql-external.yaml` (`Service/bookstack-mysql` and `EndpointSlice/bookstack-mysql` targeting `192.168.1.6:3306`).
   - `deployment.yaml` (`bookstack-web`, `solidnerd/bookstack:26.5.1`, `Recreate`, OIDC auth against `https://authentik.teegeedoubleyou.work/application/o/bookstack/`).
   - `service.yaml` (`bookstack-web:8080`) and `ingress.yaml` (`bookstack.teegeedoubleyou.work`, `bookstack-tls-secret`).
4. **`pihole-1` and `pihole-2`** (Wave `3`, Upstream Helm `2.36.0` multi-source):
   - Shared `apps/pihole/values-common.yaml`: replaces the YAML anchor `&pihole-common` from `home/values.yaml` (replicaCount `1`, `Recreate`, `serviceDhcp.enabled: false`, resources `1000m/1Gi` req and `2000m/2Gi` limit, PVC `1Gi` `longhorn` with `annotations: { argocd.argoproj.io/sync-options: Prune=false }`, `admin.existingSecret: pihole-secret`, `FTLCONF_dns_listeningMode: all`, `TZ: Asia/Singapore`, full `FTLCONF_dns_hosts` list, upstream DNS `1.1.1.1`/`1.0.0.1`, adlists, whitelist, capabilities, `podDnsConfig`, `ingressClassName: traefik`, `cert-manager.io/cluster-issuer: letsencrypt-cluster-issuer`).
   - `apps/pihole/pihole-1/values.yaml`: `nameOverride: pihole-1`, LoadBalancer IP `192.168.1.53`, `metallb.io/allow-shared-ip: pihole-svc`, Ingress host `pihole-1.teegeedoubleyou.work`, TLS secret `pihole-1-tls-secret`.
   - `apps/pihole/pihole-2/values.yaml`: `nameOverride: pihole-2`, LoadBalancer IP `192.168.1.54`, `metallb.io/allow-shared-ip: pihole-svc`, Ingress host `pihole-2.teegeedoubleyou.work`, TLS secret `pihole-2-tls-secret`.
   - Both Applications set `helm.releaseName: home` so live PVCs, Deployments, Services, and immutable selectors match in place.
5. **`scrypted`** (Wave `3`, Kustomize):
   - `pvc.yaml` (`home-scrypted`, `10Gi`, `longhorn`, `Prune=false`).
   - `deployment.yaml` (`home-scrypted`, `koush/scrypted:latest`, `Recreate`, `hostNetwork: true`, `dnsPolicy: ClusterFirstWithHostNet`, `nodeSelector: { kubernetes.io/hostname: zack-node-01 }`, resources `2000m/3Gi` req and `4000m/6Gi` limit, matching immutable selector `app.kubernetes.io/name: scrypted`, `app.kubernetes.io/instance: home`).
   - `service.yaml` (`home-scrypted`, ports `11080` and `10443`) and `ingress.yaml` (`scrypted.teegeedoubleyou.work`, `scrypted-tls-secret`).
6. **`uptime-kuma`** (Wave `3`, Kustomize):
   - `pvc.yaml` (`home-uptime-kuma`, `2Gi`, `longhorn`, `Prune=false`).
   - `deployment.yaml` (`home-uptime-kuma`, `louislam/uptime-kuma:2`, `Recreate`, securityContext `runAsNonRoot: true`, `runAsUser: 1000`, `readOnlyRootFilesystem: true`, `fsGroup: 2000`, liveness/readiness probes on `:3001`, resources `700m/1Gi` req and `2000m/2Gi` limit, matching immutable selector `app.kubernetes.io/name: uptime-kuma`, `app.kubernetes.io/instance: home`).
   - `service.yaml` (`home-uptime-kuma`, port `80` -> `3001`) and `ingress.yaml` (`uptime-kuma.teegeedoubleyou.work`, `uptime-kuma-tls-secret`).
7. **`homepage`** (Wave `3`, Kustomize):
   - `serviceaccount.yaml` (`ServiceAccount/homepage` and `Secret/homepage` token), `rbac.yaml` (`ClusterRole/homepage` and `ClusterRoleBinding/homepage`), `configmap.yaml` (preserving the Argo CD dashboard entry and updated Headlamp group), `deployment.yaml` (`ghcr.io/gethomepage/homepage:latest`, `RollingUpdate`, port `3000`, `HOMEPAGE_ALLOWED_HOSTS`), `service.yaml`, and `ingress.yaml` (`homepage.teegeedoubleyou.work`, `homepage-tls-secret`, `gethomepage.dev/*` annotations).

---

## 7. Cutover and safety requirements

Because this homelab has a single live cluster and no test environment, the implementation plan derived from this specification must execute cutover in six non-destructive, gated phases. Every phase must end in a verified state before advancing, and every phase must remain revertible without destroying live workloads.

### Phase 0: Pre-flight audit, backups, and baseline tag

1. Create a Git tag `pre-argocd-migration` on the current clean `main` commit before adding migration manifests.
2. Snapshot all six Longhorn volumes backing the PVCs in Section 5.3 and confirm each backing `PersistentVolume` has `persistentVolumeReclaimPolicy: Retain` (patch to `Retain` temporarily if any PV is set to `Delete`).
3. Back up live Helm release Secrets (`kubectl get secrets -n home -l owner=helm,name=home -o yaml > ~/.local/state/argocd-migration-backup/home-helm-secrets-backup.yaml` outside Git and outside `/tmp`), export user-supplied Helm values (`helm get values <release> -n <ns> -o yaml`) for every release present in `helm list -A`, and export live Vault `StatefulSet` and `ConfigMap` manifests (`kubectl get sts,cm -n vault -o yaml`). Check whether `trust-manager` exists in `cert-manager` and verify k3s HA node quorum (`kubectl get nodes -o wide`).
4. Capture a baseline snapshot of live PV bindings, Pod UIDs, Services, Ingresses, Certificates, and VaultStaticSecrets (`kubectl get pvc,pv,deploy,svc,ing,ingressroute,cert,vaultstaticsecret -A -o wide`).
5. Verify `argocd-cm` in namespace `argocd` uses `annotation` resource tracking (Argo CD v3.4.4 default), check whether `argocd-tls-secret` already exists in `argocd`, confirm `letsencrypt-certificate-secret` usage (`DEF-04`), and inspect live `traefik-dashboard` annotations (`DEF-10`).

### Phase 1: Bootstrap empty control plane (Stage 1A manual sync)

1. Commit only `bootstrap/` (`root-app.yaml`, `AppProject`s, and `ApplicationSet`s) while leaving `home/` untouched in Git and without committing new app directories yet. Configure every `ApplicationSet` with `spec.syncPolicy.preserveResourcesOnDeletion: true`, no `resources-finalizer.argocd.argoproj.io` finalizer, `ServerSideApply=true`, and **no `automated` sync policy** (manual sync only).
2. Validate `bootstrap/` locally with `kubectl kustomize bootstrap/projects` and `kubectl kustomize bootstrap/applicationsets`.
3. Apply `bootstrap/root-app.yaml` (`kubectl apply -f bootstrap/root-app.yaml`). Confirm both `AppProject`s and all `ApplicationSet`s reconcile cleanly without creating or mutating any live workload.

### Per-application adoption loop (Phases 2 and 3)

Roll out all 21 applications **one application per commit** in the sequence below. Because the `ApplicationSet` generators watch Git directories, adding one folder at a time ensures Argo CD registers only that single application while every remaining service stays untouched under `home/`.

Run this exact loop for every application:

1. **Commit one app folder** (`infrastructure/controllers/<app>/`, `infrastructure/configs/<app>/`, or `apps/<app>/`).
2. **Validate locally** (`kubectl kustomize <dir>` and `kubectl apply --server-side --dry-run=server` for plain YAML, or `helm template` for upstream Helm).
3. **Inspect live diff** (`argocd app diff <app>`). Stop and fix Git if any unexpected Pod template, selector, Service IP, or PVC spec change appears.
4. **Sync manually** (`argocd app sync <app>`).
5. **Verify it holds** using the service-specific check in the rollout tables below, and confirm `argocd app get <app>` stays `Synced` and `Healthy` across at least one Argo CD refresh cycle (3 minutes) before starting the next application.
6. **Revert immediately if it does not hold.** Revert Git first so the running `ApplicationSet` cannot recreate the app (`git pull --ff-only && git revert <step-sha> && git push`), then confirm non-cascading removal (`argocd app delete <app> --cascade=false || true`). Live workloads remain untouched under Helm.

### Phase 2: Service-by-service infrastructure rollout (Steps 1 through 12)

Adopt the five existing infrastructure controllers and seven companion config apps one at a time, moving from lowest blast radius to highest.

| Step | Application | Type | Prerequisites and diff expectations | Verification check ("holds") |
| :---: | :--- | :--- | :--- | :--- |
| 1 | `traefik-config` | Kustomize (`kube-system`) | Dashboard `Service` and `Ingress` only; does not touch Traefik core proxy. Confirm `DEF-10` annotation cleanup causes no Service recreate. | TLS + HTTP status check (`200`, `301`, `302`, `401`, or `403`) on `https://traefik.teegeedoubleyou.work` succeeds. |
| 2 | `longhorn-config` | Kustomize (`longhorn-system`) | `Ingress/longhorn-ingress` only (`DEF-01` drops duplicate `Service/longhorn-frontend`). | TLS + HTTP status check on `https://longhorn.teegeedoubleyou.work` succeeds and `Service/longhorn-frontend` stays untouched. |
| 3 | `argocd-config` | Kustomize (`argocd`) | Adds `Certificate/argocd-tls-cert` (`DEF-03`) alongside `IngressRoute/argocd-ingressroute`. | `kubectl get cert argocd-tls-cert -n argocd` reports `READY=True` and `https://argocd.teegeedoubleyou.work` serves valid TLS. |
| 4 | `metallb-config` | Kustomize (`metallb-system`) | `IPAddressPool/production` and `L2Advertisement/production`. Expect tracking annotation diff only. | `kubectl get ipaddresspool,l2advertisement -n metallb-system` unchanged; `.20`, `.53`, `.54` stay reachable. |
| 5 | `vault-config` | Kustomize (`vault`) | `Ingress/vault-ingress`, `ClusterRole/vault-sa-reviewer`, and binding. Expect tracking annotation diff only. | `https://vault.teegeedoubleyou.work` loads and Vault Kubernetes auth stays healthy. |
| 6 | `cert-manager-config` | Kustomize (`cert-manager`) | Three `ClusterIssuer`s, `home-ca`, and `cert-manager` VSO (`cloudflare-token`). Optional `DEF-04` `letsencrypt-certificate` moves to `apps/home-base/` if retained. | `kubectl get clusterissuer letsencrypt-cluster-issuer` is `Ready=True` and `VaultStaticSecret/cloudflare-token` is valid. |
| 7 | `headlamp-config` | Kustomize (`kube-system`) | `VaultConnection`, `VaultAuth`, and `VaultStaticSecret/headlamp-password`. | `kubectl get vaultstaticsecret headlamp-password -n kube-system` is valid and `Secret/headlamp-secret` stays present. |
| 8 | `metallb` | Helm (`0.15.3`, Wave 0) | Migrate existing `infrastructure/metallb/application.yaml` into `infrastructure/controllers/metallb/` with audited values. | `metallb-system` controller and speaker Pods stay `Running` with zero VIP drops. |
| 9 | `cert-manager` | Helm (`v1.20.2`, Wave 0) | Migrate existing `cert-manager` app; add webhook `caBundle` `ignoreDifferences` if diff shows mutated certs. | `cert-manager` Pods stay `Running` and all `Certificate` objects remain `Ready=True`. |
| 10 | `vault-secrets-operator` | Helm (`1.4.0`, Wave 0) | Migrate and rename `vault-secret-operator` to `vault-secrets-operator` (`DEF-06`). | Controller Pod stays `Running` and all `VaultStaticSecret` objects remain synced. |
| 11 | `longhorn` | Helm (`1.6.1`, Wave 0) | Reconcile audited live Helm values; enforce `prune: false` permanently. | All Longhorn volumes remain `Healthy` and `Attached` with zero engine restarts. |
| 12 | `vault` | Helm (`v0.32.0`, Wave 0) | Reconcile audited live Raft and KMS seal values (`DEF-05`); enforce `prune: false` permanently. | Both `vault-0` and `vault-1` remain `Initialized=true` and `Sealed=false` with zero Pod restarts. |

### Phase 3: Service-by-service application rollout (Steps 13 through 21)

Adopt stateless canaries first to prove both Kustomize and upstream Helm `releaseName: home` patterns on the live cluster, then stateful apps one by one, and finish with the dual Pi-hole pair tested one instance at a time.

| Step | Application | Type and risk | Prerequisites and diff expectations | Verification check ("holds") |
| :---: | :--- | :--- | :--- | :--- |
| 13 | `homepage` | Kustomize (`home`), **stateless canary** | `RollingUpdate`, zero PVC. Fixes `deploment.yaml` typo and keeps Argo CD link (`DEF-09`). Proves Kustomize adoption in `home`. | `https://homepage.teegeedoubleyou.work` loads with Kubernetes widgets and Argo CD tile. |
| 14 | `reverse-proxy` | Kustomize (`home`), **stateless edge CRs** | 25 objects across Plex, Proxmox, Synology, UniFi, and WireGuard. Expect tracking annotation diff only. | All 5 `Certificate`s remain `Ready=True` and all 5 external HTTPS endpoints respond. |
| 15 | `headlamp` | Helm (`0.43.0`, `kube-system`), **stateless Helm canary** | Requires Step 7 (`headlamp-config`). Sets `helm.releaseName: home`. Proves in-place Helm adoption without immutable selector errors before Pi-hole. | `Deployment/home-headlamp` adopts with zero selector error; `https://headlamp.teegeedoubleyou.work` loads. |
| 16 | `home-base` | Kustomize (`home`), **shared VSO base** | `VaultConnection`, `VaultAuth` (fixing `DEF-02`), and `VaultStaticSecret/pihole-password` (`DEF-07`). | `VaultAuth/vault-auth` and `VaultStaticSecret/pihole-password` report valid; `Secret/pihole-secret` unchanged. |
| 17 | `uptime-kuma` | Kustomize (`home`), **first stateful app** | 2Gi Longhorn PVC `home-uptime-kuma` (`Prune=false`, `DEF-08`), immutable selector `app.kubernetes.io/instance: home`. | PV binding matches Phase 0 snapshot, zero Pod restarts, existing monitors load at `https://uptime-kuma.teegeedoubleyou.work`. |
| 18 | `bookstack` | Kustomize (`home`), **stateful + DB + OIDC** | Requires Step 16 (`home-base` VaultAuth). Two PVCs (`Prune=false`), `bookstack-password` VSO, external MariaDB `192.168.1.6:3306`. | Both PV bindings unchanged, OIDC SSO login succeeds, existing shelves and uploads load at `https://bookstack.teegeedoubleyou.work`. |
| 19 | `scrypted` | Kustomize (`home`), **stateful + `hostNetwork`** | 10Gi Longhorn PVC `home-scrypted` (`Prune=false`), `nodeSelector: zack-node-01`, `hostNetwork: true`, immutable selector preserved. | PV binding unchanged, Pod stays on `zack-node-01`, cameras and `https://scrypted.teegeedoubleyou.work` stay live. |
| 20 | **First Pi-hole (`pihole-2`, mandatory first)** | Helm (`2.36.0`, `home`), **DNS canary** | Requires Steps 15 and 16. Commit **only** `apps/pihole/values-common.yaml` and `apps/pihole/pihole-2/` while `pihole-1` (`.53`, primary) stays untouched under Helm. Apply pre-sync container rename JSON patch (`pihole-2` to `pihole`) to prevent SSA 2-container merge. | See the Pi-hole test-then-apply gate below. Expect two brief `Recreate` rollouts (`--timeout=300s`); do not add `pihole-1` until `pihole-2` holds. |
| 21 | **Second Pi-hole (`pihole-1`, primary)** | Helm (`2.36.0`, `home`), **DNS primary** | Requires Step 20 (`pihole-2`) to hold cleanly. Apply pre-sync container rename JSON patch (`pihole-1` to `pihole`), then commit and sync `apps/pihole/pihole-1/`. | Identical DNS, admin UI, MetalLB VIP (`.53`), PVC binding, and post-rollout hold checks pass on `pihole-1`. |

#### Pi-hole pair test-then-apply gate (Steps 20 and 21)

Migrate `pihole-2` (`192.168.1.54`, secondary DNS) completely and confirm it holds under real LAN DNS traffic before committing `pihole-1` (`192.168.1.53`, primary DNS) to Git.

- **Why `pihole-2` must go first.** Because `home/Chart.yaml` aliased `pihole-2.36.0.tgz` as `pihole-1` and `pihole-2`, live Deployments name `containers[0]` as `pihole-1` and `pihole-2`, whereas the standalone chart names `containers[0]` as `pihole` and updates three `checksum.config.*` annotations. Adopting under `ServerSideApply=true` (or client-side apply without `last-applied-configuration`) without a pre-sync container rename causes Kubernetes to merge two containers (`pihole-2` and `pihole`) into one Pod and CrashLoop on port 53/80. Running a surgical pre-sync JSON patch renaming `containers[0].name` to `pihole` followed by `argocd app sync` prevents the dual-container merge and triggers two brief `Recreate` rollouts (wait with `--timeout=300s` for k3s HA Longhorn RWO detach/attach plus Pi-hole's 60-second readiness delay) while `pihole-1` (`.53`) continues serving primary LAN DNS uninterrupted.
- **Required checks before applying to `pihole-1`:**
  1. Dry-run with `helm template ... | kubectl apply --server-side --dry-run=server -n home -o yaml -f -` confirms `Deployment/home-pihole-2` has exactly 1 container (`name: pihole`), zero `spec.selector` conflict, zero MetalLB IP change, and adds `argocd.argoproj.io/sync-options: Prune=false` on `PersistentVolumeClaim/home-pihole-2`.
  2. Internal and external DNS queries succeed directly against `192.168.1.54` (`dig @192.168.1.54 bookstack.teegeedoubleyou.work +short` returns `192.168.1.20` and `dig @192.168.1.54 cloudflare.com +short` returns valid A records).
  3. Admin UI (`https://pihole-2.teegeedoubleyou.work/admin/`) responds over valid TLS and authenticates with `pihole-secret`.
  4. Hold `pihole-2` for at least 15 to 30 minutes of live LAN traffic (or overnight) after its one-time cutover rollout and confirm zero subsequent Pod restarts, zero FTL errors in Pod logs, original Longhorn PV binding intact, and steady `Synced`/`Healthy` status in Argo CD.
- **If `pihole-2` does not hold:** Revert Git first (`git pull --ff-only && git revert <step-20-sha> && git push`) and confirm non-cascading removal (`argocd app delete pihole-2 --cascade=false || true`). Primary DNS (`pihole-1`) was never touched by Argo CD, and `pihole-2` returns immediately to Helm ownership with its PVC intact.

### Phase 4: Stage 1B soak period (non-destructive observation)

1. Enable `automated: { prune: false, selfHeal: false }` on all adopted `ApplicationSet`s while keeping `preserveResourcesOnDeletion: true`, `home/` in Git, and `sh.helm.release.v1.home.*` Secrets in the cluster.
2. Observe the cluster over an explicit soak window (at least 24 to 72 hours, or through at least one cert-manager renewal check and multiple VSO `refreshAfter: 1h` cycles). Confirm zero unexpected `OutOfSync` flips, zero Pod restarts, and clean Argo CD reconciliation.
3. Do not run `helm upgrade` or `helm uninstall` against `home` during the soak window. The legacy Helm Secrets remain inert on disk and preserve an instant rollback path.

### Phase 5: Post-soak retirement and Stage 2 hardening

Proceed only after Phase 4 soak passes with zero regressions.

1. Confirm all six PVCs carry `argocd.argoproj.io/sync-options: Prune=false` in live cluster metadata and that `~/.local/state/argocd-migration-backup/home-helm-secrets-backup.yaml` is intact.
2. **Never run `helm uninstall home -n home`.** Retire only the Helm release storage Secrets so live Kubernetes objects and PVCs remain untouched:
   ```bash
   kubectl get secrets -n home -l owner=helm,name=home
   kubectl delete secrets -n home -l owner=helm,name=home
   ```
3. Verify `helm list -n home` no longer lists `home` while every Argo CD application remains `Synced` and `Healthy`.
4. Enable `automated.selfHeal: true` and `automated.prune: true` on `apps/` and `infrastructure/configs/`, while keeping `automated.prune: false` permanently on Wave 0 controllers (`longhorn`, `vault`, `cert-manager`, `metallb`, `vault-secrets-operator`) and keeping `preserveResourcesOnDeletion: true` on all `ApplicationSet`s.
5. In a separate cleanup commit, remove the legacy `home/` directory, `.github/workflows/deploy.yml` (manual Helm deploy workflow), empty `infrastructure/headlamp/application.yaml`, and superseded `infrastructure/*/application.yaml` files from Git (preserving full history under the `pre-argocd-migration` tag). Confirm `.github/workflows/update-architecture.yml` regenerates `ARCHITECTURE.md` cleanly from `infrastructure/` and `apps/` alone.

### Phase 6: Optional post-cutover naming cleanup (deferred)

If uniform naming without `home-` prefixes is desired after Stage 2 stabilizes, execute it as a separate change with its own rollback plan:
- `scrypted` and `uptime-kuma`: delete only the Deployment (keeping the existing PVC `home-scrypted` / `home-uptime-kuma` via explicit `claimName`), then sync renamed manifests.
- `pihole-1` and `pihole-2`: migrate one instance at a time using `persistentVolumeClaim.existingClaim: home-pihole-<n>` during a brief MetalLB IP handoff while the peer serves DNS.

---

## 8. Acceptance criteria and verification

Migration is complete only when every check below passes.

### Static checks (pre-apply)

- Every Kustomize folder under `bootstrap/`, `infrastructure/configs/*`, and `apps/*` builds cleanly with `kubectl kustomize <dir>`.
- Every upstream Helm chart renders cleanly against its committed `values.yaml` with `helm template`.
- Zero Kubernetes resources appear in more than one Argo CD `Application` (single-owner invariant verified across all 97 non-hook resources).
- Every `PersistentVolumeClaim` manifest and Helm PVC config contains `argocd.argoproj.io/sync-options: Prune=false`.
- Every `ApplicationSet` sets `spec.syncPolicy.preserveResourcesOnDeletion: true`, and zero `Application` or `ApplicationSet` templates include `resources-finalizer.argocd.argoproj.io`.

### Runtime checks (post-cutover)

- `argocd app list` reports every infrastructure and home application as `Synced` and `Healthy` with zero `OutOfSync` drift.
- `helm list -n home` does not contain `home` (verified after Phase 5).
- `kubectl get pvc -n home` shows all 6 PVCs `Bound` to their original Longhorn PersistentVolumes (same PV names and creation timestamps as captured in Phase 0).
- `kubectl get certificate -A` reports `READY=True` for every certificate, including `argocd-tls-cert`.
- `kubectl get vaultstaticsecret -A` reports valid sync for `cloudflare-token`, `headlamp-password`, `pihole-password`, and `bookstack-password`.
- `dig @192.168.1.53 argocd.teegeedoubleyou.work +short` and `dig @192.168.1.54 argocd.teegeedoubleyou.work +short` both return `192.168.1.20`.
- HTTPS requests (`curl -sS -o /dev/null -w '%{http_code} %{ssl_verify_result}\n' https://<host>`) succeed with `ssl_verify_result=0` (valid Let's Encrypt TLS) and expected HTTP status (`200`, `301`, `302`, `401`, or `403`) for all 16 hostnames in Section 5.5.

### Rollback procedures and invariants

Every phase can be reverted cleanly to the pre-migration `home` Helm release without disrupting running workloads.

| Current phase | Non-destructive revert procedure |
| :--- | :--- |
| **Phase 1 to Phase 4 (before Helm Secret deletion)** | 1. Delete `root-app` and all four `ApplicationSet`s without cascade: `kubectl delete -f bootstrap/root-app.yaml && kubectl delete -k bootstrap/applicationsets` (safe because `preserveResourcesOnDeletion: true` and no `resources-finalizer.argocd.argoproj.io` is attached).<br>2. Confirm zero generated `Application` objects remain (or remove any remaining non-cascading with `argocd app delete <app> --cascade=false`).<br>3. Live workloads continue running untouched and `sh.helm.release.v1.home.*` Secrets remain intact, so `helm upgrade home ./home -n home` works immediately from the `pre-argocd-migration` Git tag. |
| **Single bad app sync during Phase 2 or Phase 3** | 1. Revert the offending commit in Git first so the running `ApplicationSet` cannot recreate the app: `git pull --ff-only && git revert <step-sha> && git push`.<br>2. Confirm non-cascading removal (`argocd app delete <app> --cascade=false || true`). Live workload remains untouched under Helm. |
| **Phase 5 (after Helm Secret deletion or Stage 2 enablement)** | 1. First delete `root-app` and `ApplicationSet`s non-cascading (`kubectl delete -f bootstrap/root-app.yaml && kubectl delete -k bootstrap/applicationsets`) or revert them to manual sync.<br>2. Restore the backed-up Helm release Secrets: `kubectl apply -f ~/.local/state/argocd-migration-backup/home-helm-secrets-backup.yaml`.<br>3. Check out tag `pre-argocd-migration` (`git checkout pre-argocd-migration`) and resume Helm management with `helm status home -n home`. |
| **Stateful data recovery (last resort)** | Restore any affected volume from the Phase 0 Longhorn snapshot. Because every PV uses `persistentVolumeReclaimPolicy: Retain` and every PVC carries `Prune=false`, Argo CD cannot destroy underlying volume data. |
