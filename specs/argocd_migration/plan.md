# Argo CD v3.4.4 homelab migration implementation plan

This implementation plan executes [spec.md](./spec.md) on the single live homelab k3s HA cluster running Argo CD `v3.4.4`. Companion operational documents govern verification and live tracking:
- [test-plan.md](./test-plan.md): offline equivalence checks, live dry-runs, rollback canary drill, and 21-step pass/fail checks.
- [execution-tracker.md](./execution-tracker.md): real-time read-only tracker agent protocol, `.audit/argocd-migration.tsv` ledger, and [track-migration-step.sh](../../scripts/track-migration-step.sh).

> [!IMPORTANT]
> **Mandatory Argo CD and k3s HA SME pre-deployment gate.**
> Do not execute Phase 0 mutations, apply `bootstrap/root-app.yaml`, or sync any application into the live cluster until a dedicated Argo CD and Kubernetes (k3s HA) subject matter expert reviewer has audited and passed this plan, [spec.md](./spec.md), [test-plan.md](./test-plan.md), [execution-tracker.md](./execution-tracker.md), and each manifest batch before cluster apply.

---

## 1. Execution architecture and generator contracts

To support incremental one-application-per-commit rollout across eight namespaces without duplicating `Application` boilerplate, `bootstrap/` uses one root `Application`, two `AppProject`s, and four `ApplicationSet`s backed by Git file generators (`config.json`).

### 1.1 Bootstrap files (`bootstrap/`)

1. **`bootstrap/root-app.yaml`**
   - Kind: `Application` (`name: root-app`, `namespace: argocd`, `project: default`).
   - Source: `git@github.com:zacktay/argocd-config.git`, `path: bootstrap`, `targetRevision: main`.
   - `bootstrap/kustomization.yaml` lists ONLY `projects/` and `applicationsets/` (never `root-app.yaml`, preventing self-recursion).
   - **No `resources-finalizer.argocd.argoproj.io` finalizer.**
   - Stage 1A syncPolicy: manual sync only (`syncPolicy` omits `automated`, includes `syncOptions: [ServerSideApply=true]`).

2. **`bootstrap/projects/infrastructure-project.yaml` and `apps-project.yaml`**
   - Both `AppProject` manifests carry `metadata.annotations["argocd.argoproj.io/sync-wave"]: "-2"` so `root-app` always reconciles `AppProject`s ahead of `ApplicationSet`s (Wave `-1`).
   - `AppProject/infrastructure`:
     - `sourceRepos`: populated directly from Phase 0 `argocd repo list` and `existing-argocd-apps.yaml` (must include `git@github.com:zacktay/argocd-config.git`, `https://metallb.github.io/metallb`, `https://charts.longhorn.io`, `https://helm.releases.hashicorp.com`, `https://kubernetes-sigs.github.io/headlamp/`, and the exact registered OCI registry base for `cert-manager` and optional `trust-manager`, such as `quay.io/jetstack/charts` or `oci://quay.io/jetstack/charts`).
     - `destinations`: `argocd`, `cert-manager`, `kube-system`, `longhorn-system`, `metallb-system`, `vault`, `vault-secrets-operator-system` on `https://kubernetes.default.svc`. Namespace `home` is intentionally excluded.
     - `clusterResourceWhitelist`: `[{ group: "*", kind: "*" }]`.
   - `AppProject/apps`:
     - `sourceRepos`: `git@github.com:zacktay/argocd-config.git`, `https://mojo2600.github.io/pihole-kubernetes`.
     - `destinations`: `home` on `https://kubernetes.default.svc`.
     - `clusterResourceWhitelist`: `[{ group: "rbac.authorization.k8s.io", kind: "ClusterRole" }, { group: "rbac.authorization.k8s.io", kind: "ClusterRoleBinding" }]` (scoped strictly to `homepage`).

3. **Four `ApplicationSet` generators (`bootstrap/applicationsets/`)**

Every `ApplicationSet` carries `argocd.argoproj.io/sync-wave: "-1"`, sets `spec.goTemplate: true`, `spec.goTemplateOptions: ["missingkey=error"]`, `spec.syncPolicy.preserveResourcesOnDeletion: true`, configures `retry` backoff for CRD convergence during disaster recovery, and omits `metadata.finalizers` on generated `Application`s.

Note on Sync Waves: Argo CD enforces `argocd.argoproj.io/sync-wave` on direct children of `root-app` (`AppProject` at `-2`, `ApplicationSet` at `-1`), while `argocd.argoproj.io/sync-wave` on `Application` objects created by an `ApplicationSet` is informational metadata. Live cutover ordering is enforced by the single-app commit loop below, and `retry` backoff handles CRD ordering on cold disaster recovery.

| ApplicationSet file | Generator path pattern | Project | Purpose |
| :--- | :--- | :--- | :--- |
| `infrastructure-configs.yaml` | `infrastructure/configs/*/config.json` | `infrastructure` | Wave 1 plain YAML/Kustomize companion configs across 6 namespaces. |
| `infrastructure-controllers.yaml` | `infrastructure/controllers/*/config.json` | `infrastructure` | Wave 0 and Wave 2 upstream multi-source Helm controllers (`metallb`, `cert-manager`, `longhorn`, `vault`, `vault-secrets-operator`, `headlamp`), with `templatePatch` for per-controller `ignoreDifferences`. |
| `home-kustomize-apps.yaml` | `apps/*/config.json` | `apps` | Waves 1 through 3 Kustomize workloads in `home` (`home-base`, `reverse-proxy`, `homepage`, `uptime-kuma`, `bookstack`, `scrypted`). |
| `home-helm-apps.yaml` | `apps/pihole/*/config.json` | `apps` | Wave 3 dual Pi-hole multi-source Helm releases (`pihole-2`, `pihole-1`) sharing `values-common.yaml`. |

### 1.2 `config.json` schemas

**Kustomize apps (`infrastructure/configs/*/config.json` and `apps/*/config.json`):**

```json
{
  "name": "traefik-config",
  "namespace": "kube-system",
  "syncWave": "1"
}
```

**Multi-source Helm controllers (`infrastructure/controllers/*/config.json`):**

```json
{
  "name": "cert-manager",
  "namespace": "cert-manager",
  "syncWave": "0",
  "repoURL": "quay.io/jetstack/charts",
  "chart": "cert-manager",
  "targetRevision": "v1.20.2",
  "releaseName": "cert-manager",
  "ignoreDifferences": [
    {
      "group": "admissionregistration.k8s.io",
      "kind": "ValidatingWebhookConfiguration",
      "jqPathExpressions": [".webhooks[].clientConfig.caBundle"]
    }
  ]
}
```

Use the exact OCI registry base (`quay.io/jetstack/charts` or `oci://quay.io/jetstack/charts`, never repeating `/cert-manager` when `chart: cert-manager` is set) confirmed in Phase 0. Every controller `config.json` sets `ignoreDifferences` to either `[]` or its required list so `missingkey=error` stays safe, and every controller with no Helm overrides commits `{}` in `values.yaml` so Argo CD never reads an empty file.

**Pi-hole instances (`apps/pihole/pihole-*/config.json`):**

```json
{
  "name": "pihole-2",
  "namespace": "home",
  "syncWave": "3",
  "repoURL": "https://mojo2600.github.io/pihole-kubernetes",
  "chart": "pihole",
  "targetRevision": "2.36.0",
  "releaseName": "home"
}
```

### 1.3 `ApplicationSet` template patterns (Stage 1A manual sync)

**Kustomize `ApplicationSet` (`infrastructure-configs.yaml` and `home-kustomize-apps.yaml`):**

```yaml
apiVersion: argoproj.io/v1alpha1
kind: ApplicationSet
metadata:
  name: infrastructure-configs
  namespace: argocd
  annotations:
    argocd.argoproj.io/sync-wave: "-1"
spec:
  goTemplate: true
  goTemplateOptions: ["missingkey=error"]
  syncPolicy:
    preserveResourcesOnDeletion: true
  generators:
    - git:
        repoURL: git@github.com:zacktay/argocd-config.git
        revision: main
        files:
          - path: infrastructure/configs/*/config.json
  template:
    metadata:
      name: "{{.name}}"
      annotations:
        argocd.argoproj.io/sync-wave: "{{.syncWave}}"
    spec:
      project: infrastructure
      source:
        repoURL: git@github.com:zacktay/argocd-config.git
        targetRevision: main
        path: "{{.path.path}}"
      destination:
        server: https://kubernetes.default.svc
        namespace: "{{.namespace}}"
      syncPolicy:
        syncOptions:
          - CreateNamespace=false
          - ServerSideApply=true
          - RespectIgnoreDifferences=true
        retry:
          limit: 5
          backoff:
            duration: 10s
            factor: 2
            maxDuration: 3m
```

**Multi-source Helm controller `ApplicationSet` (`infrastructure-controllers.yaml`, with `templatePatch` for `ignoreDifferences`):**

```yaml
apiVersion: argoproj.io/v1alpha1
kind: ApplicationSet
metadata:
  name: infrastructure-controllers
  namespace: argocd
  annotations:
    argocd.argoproj.io/sync-wave: "-1"
spec:
  goTemplate: true
  goTemplateOptions: ["missingkey=error"]
  syncPolicy:
    preserveResourcesOnDeletion: true
  generators:
    - git:
        repoURL: git@github.com:zacktay/argocd-config.git
        revision: main
        files:
          - path: infrastructure/controllers/*/config.json
  template:
    metadata:
      name: "{{.name}}"
      annotations:
        argocd.argoproj.io/sync-wave: "{{.syncWave}}"
    spec:
      project: infrastructure
      sources:
        - repoURL: "{{.repoURL}}"
          chart: "{{.chart}}"
          targetRevision: "{{.targetRevision}}"
          helm:
            releaseName: "{{.releaseName}}"
            valueFiles:
              - $values/{{.path.path}}/values.yaml
        - repoURL: git@github.com:zacktay/argocd-config.git
          targetRevision: main
          ref: values
      destination:
        server: https://kubernetes.default.svc
        namespace: "{{.namespace}}"
      syncPolicy:
        syncOptions:
          - CreateNamespace=false
          - ServerSideApply=true
          - RespectIgnoreDifferences=true
        retry:
          limit: 5
          backoff:
            duration: 10s
            factor: 2
            maxDuration: 3m
  templatePatch: |
    {{- if and (hasKey . "ignoreDifferences") (gt (len .ignoreDifferences) 0) }}
    spec:
      ignoreDifferences:
        {{- toYaml .ignoreDifferences | nindent 4 }}
    {{- end }}
```

**Pi-hole multi-source Helm `ApplicationSet` (`home-helm-apps.yaml`):**
Uses `apps/pihole/*/config.json`, `project: apps`, `valueFiles: [$values/apps/pihole/values-common.yaml, $values/{{.path.path}}/values.yaml]`, `releaseName: "{{.releaseName}}"`, `preserveResourcesOnDeletion: true`, and `syncOptions: [CreateNamespace=false, ServerSideApply=true, RespectIgnoreDifferences=true]`.

---

## 2. Phase 0: Pre-flight audit, k3s HA baseline, and persistent backups

Execute every command below before modifying the cluster. Save all audit exports outside Git in a persistent local directory (`~/.local/state/argocd-migration-backup/`, `chmod 700`) so backups survive workstation reboots across the 24 to 72 hour soak window.

1. **Prepare Git working tree and tag baseline:**
   ```bash
   BACKUP_DIR="${HOME}/.local/state/argocd-migration-backup"
   mkdir -p "${BACKUP_DIR}/steps"
   chmod 700 "${BACKUP_DIR}"
   git status --short
   ```
   - Decide whether to commit `specs/`, `scripts/`, `ARCHITECTURE.md`, and `.github/workflows/update-architecture.yml` on `main` before tagging, leave empty `infrastructure/headlamp/` untracked, and preserve the `home/charts/homepage/templates/configmap.yaml` Argo CD edit for Step 13.
   - Create and push the baseline tag:
     ```bash
     git tag -a pre-argocd-migration -m "Pre Argo CD migration baseline"
     git push origin pre-argocd-migration
     ```

2. **Verify k3s HA cluster health, node quorum, and k3s AddOn posture:**
   ```bash
   kubectl get nodes -o wide | tee "${BACKUP_DIR}/k3s-nodes.txt"
   kubectl get pods -n kube-system -o wide | tee "${BACKUP_DIR}/kube-system-pods.txt"
   kubectl get pods -n kube-system -l svccontroller.k3s.cattle.io/svcname | tee "${BACKUP_DIR}/k3s-servicelb-check.txt"
   kubectl get svc traefik traefik-dashboard -n kube-system -o wide | tee "${BACKUP_DIR}/traefik-services.txt"
   kubectl get pods -n metallb-system -o wide | tee "${BACKUP_DIR}/metallb-pods.txt"
   kubectl get pods -n longhorn-system -o wide | tee "${BACKUP_DIR}/longhorn-pods.txt"
   ```
   Confirm all k3s HA server and agent nodes are `Ready`, `zack-node-01` (required by `scrypted` `nodeSelector`) is `Ready`, k3s `servicelb` (Klipper) has zero `svclb-*` pods competing with MetalLB, `192.168.1.20` is bound to `Service/traefik` (`LoadBalancer`) rather than `traefik-dashboard`, MetalLB speakers run across nodes, and Traefik is healthy.

3. **Snapshot all six Longhorn volumes and enforce `Retain` reclaim policy:**
   - Create Longhorn snapshots in the Longhorn UI (`https://longhorn.teegeedoubleyou.work`) for the six volumes backing `bookstack-uploads-pvc`, `bookstack-storage-uploads-pvc`, `home-scrypted`, `home-uptime-kuma`, `home-pihole-1`, and `home-pihole-2`. Confirm healthy multi-node replica counts in Longhorn before proceeding.
   - Verify and, if needed, patch backing PVs in `home` and `vault` to `Retain`:
     ```bash
     kubectl get pvc -n home -o custom-columns=PVC:.metadata.name,PV:.spec.volumeName,SIZE:.spec.resources.requests.storage | tee "${BACKUP_DIR}/pvc-baseline.txt"
     kubectl get pv -o custom-columns=PV:.metadata.name,CLAIM:.spec.claimRef.name,NS:.spec.claimRef.namespace,RECLAIM:.spec.persistentVolumeReclaimPolicy | tee "${BACKUP_DIR}/pv-reclaim.txt"
     # For any home or vault PV showing Delete:
     # kubectl patch pv <pv-name> -p '{"spec":{"persistentVolumeReclaimPolicy":"Retain"}}'
     ```

4. **Back up legacy Helm Secrets and export live user-supplied Helm values:**
   ```bash
   kubectl get secrets -n home -l owner=helm,name=home -o yaml > "${BACKUP_DIR}/home-helm-secrets-backup.yaml"
   chmod 600 "${BACKUP_DIR}/home-helm-secrets-backup.yaml"
   helm get manifest home -n home > "${BACKUP_DIR}/home-helm-manifest.yaml"
   helm list -A -o yaml > "${BACKUP_DIR}/helm-releases.yaml"
   helm list -A | tee "${BACKUP_DIR}/helm-releases.txt"

   # Export user-supplied values ONLY for releases that actually exist in helm list -A (no -a, stderr separated)
   while read -r rel ns _; do
     [ "$rel" = "NAME" ] && continue
     helm get values "$rel" -n "$ns" -o yaml > "${BACKUP_DIR}/values-${rel}.yaml" 2> "${BACKUP_DIR}/values-${rel}.err"
   done < "${BACKUP_DIR}/helm-releases.txt"
   ```
   Also audit Vault HA state, storage backend, seal type, and Raft peers (`DEF-05`), and capture a Vault Raft snapshot before cutover (because 2-node Raft has zero fault tolerance):
   ```bash
   kubectl get sts,cm -n vault -o yaml > "${BACKUP_DIR}/vault-live.yaml"
   kubectl exec -n vault vault-0 -- vault status | tee "${BACKUP_DIR}/vault-0-status.txt"
   kubectl exec -n vault vault-1 -- vault status | tee "${BACKUP_DIR}/vault-1-status.txt"
   # If Raft integrated storage is active, record peers and take an authenticated Raft snapshot:
   # kubectl exec -n vault vault-0 -- vault operator raft list-peers > "${BACKUP_DIR}/vault-raft-peers.txt"
   # kubectl exec -n vault vault-0 -- vault operator raft snapshot save /tmp/pre-migration.snap
   # kubectl cp vault/vault-0:/tmp/pre-migration.snap "${BACKUP_DIR}/vault-raft-pre-migration.snap" && chmod 600 "${BACKUP_DIR}/vault-raft-pre-migration.snap"
   # kubectl exec -n vault vault-0 -- rm -f /tmp/pre-migration.snap
   ```
   Check `helm-releases.txt` for `trust-manager` in `cert-manager` (if installed, schedule Step 9b).

5. **Audit Argo CD `v3.4.4`, registered repos, `default` project, and defect preconditions:**
   ```bash
   kubectl get cm argocd-cm -n argocd -o yaml > "${BACKUP_DIR}/argocd-cm.yaml"
   kubectl get appproject default -n argocd -o yaml > "${BACKUP_DIR}/argocd-default-project.yaml"
   argocd repo list | tee "${BACKUP_DIR}/argocd-repos.txt"
   kubectl get applications -n argocd -o yaml > "${BACKUP_DIR}/existing-argocd-apps.yaml"
   kubectl get app cert-manager -n argocd -o jsonpath='{.spec.source}{"\n"}' | tee "${BACKUP_DIR}/cert-manager-source.txt"
   kubectl get cert -n argocd -o yaml > "${BACKUP_DIR}/argocd-certs.yaml"
   kubectl get cert -n home -o yaml > "${BACKUP_DIR}/home-certs.yaml"
   kubectl get svc traefik-dashboard -n kube-system -o yaml > "${BACKUP_DIR}/traefik-dashboard-svc.yaml"
   kubectl get pvc,pv,deploy,svc,ing,ingressroute,cert,vaultstaticsecret -A -o wide > "${BACKUP_DIR}/live-cluster-baseline.txt"
   ```
   Verify all six items before Phase 1:
   - `argocd-cm` uses `annotation` resource tracking (default in `v3.4.4`).
   - `AppProject/default` permits `root-app` to reconcile `AppProject` and `ApplicationSet` in namespace `argocd`.
   - Exact `repoURL` for every Helm/OCI repo (especially `cert-manager` OCI registry base vs full URI and optional `trust-manager`) matches what `AppProject/infrastructure` will whitelist.
   - Check `argocd-certs.yaml` for any existing `Certificate` already targeting `secretName: argocd-tls-secret` (`DEF-03`); reuse its exact name if present to avoid duplicate Let's Encrypt issuance.
   - Check whether any workload consumes `Secret/letsencrypt-certificate-secret` in `home` (`DEF-04`).
   - Log the Phase 0 baseline in `.audit/argocd-migration.tsv` via `scripts/track-migration-step.sh log` and start the read-only execution tracker agent per [execution-tracker.md](./execution-tracker.md).

---

## 3. Phase 1: Bootstrap empty control plane (Commit 0)

**Files created:**
- `bootstrap/root-app.yaml`
- `bootstrap/kustomization.yaml` (references ONLY `projects/` and `applicationsets/`)
- `bootstrap/projects/kustomization.yaml`, `infrastructure-project.yaml` (Wave `-2`), `apps-project.yaml` (Wave `-2`)
- `bootstrap/applicationsets/kustomization.yaml`, `infrastructure-configs.yaml`, `infrastructure-controllers.yaml`, `home-kustomize-apps.yaml`, `home-helm-apps.yaml` (all Wave `-1`)

**Local validation, apply, and verify:**
```bash
kubectl kustomize bootstrap/projects > /dev/null
kubectl kustomize bootstrap/applicationsets > /dev/null
kubectl kustomize bootstrap | grep -q "name: root-app" && echo "ERROR: bootstrap recurses on root-app" && exit 1 || echo "OK: no recursion"
kubectl apply --server-side --dry-run=server -k bootstrap/projects
kubectl apply --server-side --dry-run=server -k bootstrap/applicationsets
python3 scripts/generate-architecture.py
git add bootstrap/ ARCHITECTURE.md
git commit -m "feat(argocd): bootstrap AppProjects and manual-sync ApplicationSets"
git push origin main

kubectl apply -f bootstrap/root-app.yaml
argocd app diff root-app
argocd app sync root-app
kubectl get appproject,applicationset -n argocd
```
**Exit gate:** Both `AppProject`s and all four `ApplicationSet`s exist in `argocd`. Zero new `Application`s are generated yet, and zero live workloads changed.

---

## 4. Standard single-application commit loop (Phases 2 and 3)

Run this exact loop for every step in Phases 2 and 3. Always regenerate and stage `ARCHITECTURE.md` inside every step commit so `.github/workflows/update-architecture.yml` never pushes an extra bot commit on `main`.

1. **Create only that step's directory.** Every extracted Kustomize manifest under `apps/*` and `infrastructure/configs/*` MUST include explicit `metadata.namespace` (matching its live namespace) and preserve exact `containers[].name` and `volumes[].name` to avoid SSA list merges.
2. **Validate offline and dry-run against the live API server:**
   - Kustomize apps: `kubectl kustomize <dir> > /dev/null` and `kubectl apply --server-side --dry-run=server -k <dir>`
   - Helm apps: `helm template ...` (plus equivalence diff script in [test-plan.md](./test-plan.md))
   - Regenerate diagram: `python3 scripts/generate-architecture.py && python3 scripts/generate-architecture.py --check`
3. **Commit and push** (`git add <dir> ARCHITECTURE.md && git commit && git push origin main`). Record the exact commit SHA (`STEP_SHA=$(git rev-parse --short HEAD)`).
4. **Wait for the `ApplicationSet` to materialize the `Application`** (up to the 3-minute Git poll interval unless webhook-triggered):
   ```bash
   until kubectl get app <app> -n argocd >/dev/null 2>&1; do sleep 5; done
   ```
5. **Capture pre-sync tracker snapshot and inspect live diff:**
   ```bash
   ./scripts/track-migration-step.sh snapshot --pre <step> <app> <namespace>
   argocd app diff <app>
   ```
   Stop and fix Git if any unexpected Pod template, selector, Service IP, or PVC spec change appears.
6. **Sync manually, run functional checks, and capture post-sync tracker snapshot:**
   ```bash
   argocd app sync <app>
   ./scripts/track-migration-step.sh snapshot <step> <app> <namespace>
   ```
   For HTTPS checks, use a TLS-verifying status check (`curl -sS -o /dev/null -w '%{http_code}\n' https://<host>`) expecting `200`, `301`, `302`, `401`, or `403` rather than `curl -fsSI` (which false-fails on auth-gated `401`/`403` dashboards).
7. **Hold across at least one 3-minute Argo CD refresh cycle** (`argocd app get <app> --refresh`), log the `hold-check` row in `.audit/argocd-migration.tsv`, and only then advance.
8. **If anything fails to hold (revert-first order):**
   ```bash
   git pull --ff-only origin main
   git revert <step-sha> --no-edit
   git push origin main
   argocd app delete <app> --cascade=false --yes || true
   ```

---

## 5. Phase 2: Service-by-service infrastructure rollout (Steps 1 through 12)

### 5.1 Companion configs (Steps 1 through 7)

| Step | Directory | Files to create | Defect fixed / SSA remediation | Verification check |
| :---: | :--- | :--- | :--- | :--- |
| 1 | `infrastructure/configs/traefik-config/` | `config.json` (`kube-system`, Wave `1`), `kustomization.yaml`, `service.yaml`, `ingress.yaml` | `DEF-10`: omit `metallb.universe.tf/loadBalancerIPs` from `service.yaml`. Because SSA does not delete Helm-owned keys, run one-time removal right before or after sync: `kubectl annotate svc traefik-dashboard -n kube-system metallb.universe.tf/loadBalancerIPs-`. **Run canary rollback drill from [test-plan.md](./test-plan.md) after Step 1 holds.** | TLS + HTTP check on `https://traefik.teegeedoubleyou.work` passes; annotation removed cleanly. |
| 2 | `infrastructure/configs/longhorn-config/` | `config.json` (`longhorn-system`, Wave `1`), `kustomization.yaml`, `ingress.yaml` | `DEF-01`: omit `Service/longhorn-frontend` (owned by `longhorn` controller). | TLS + HTTP check on `https://longhorn.teegeedoubleyou.work`; `argocd app diff longhorn` stays clean. |
| 3 | `infrastructure/configs/argocd-config/` | `config.json` (`argocd`, Wave `1`), `kustomization.yaml`, `certificate.yaml`, `ingressroute.yaml` | `DEF-03`: add `Certificate/argocd-tls-cert` (or reuse the existing Certificate name found in Phase 0 `argocd-certs.yaml`). | `kubectl get cert -n argocd` shows `READY=True`; `https://argocd.teegeedoubleyou.work` serves valid TLS. |
| 4 | `infrastructure/configs/metallb-config/` | `config.json` (`metallb-system`, Wave `1`), `kustomization.yaml`, `ip-pool.yaml`, `l2-advertisement.yaml` | Exact copy of `IPAddressPool/production` (`192.168.1.20-192.168.1.250`) and `L2Advertisement/production`. | `kubectl get ipaddresspool,l2advertisement -n metallb-system`; `.20`, `.53`, `.54` stay reachable. |
| 5 | `infrastructure/configs/vault-config/` | `config.json` (`vault`, Wave `1`), `kustomization.yaml`, `ingress.yaml`, `rbac.yaml` | `Ingress/vault-ingress` (`tls-vault-cert`) + `ClusterRole/vault-sa-reviewer` + `ClusterRoleBinding`. | TLS + HTTP check on `https://vault.teegeedoubleyou.work`; VSO logs show zero auth errors. |
| 6 | `infrastructure/configs/cert-manager-config/` | `config.json` (`cert-manager`, Wave `1`), `kustomization.yaml`, `selfsigned-issuer.yaml`, `home-ca-certificate.yaml`, `home-ca-issuer.yaml`, `letsencrypt-issuer.yaml`, `vault-connection.yaml`, `vault-auth.yaml`, `vault-static-secret.yaml` | `DEF-04`: do **not** put `letsencrypt-certificate.yaml` (`home` namespace) here because `AppProject/infrastructure` excludes `home`. If Phase 0 proved active usage, place it in Step 16 (`apps/home-base/`). | `kubectl get clusterissuer letsencrypt-cluster-issuer` `Ready=True`; `VaultStaticSecret/cloudflare-token` valid. |
| 7 | `infrastructure/configs/headlamp-config/` | `config.json` (`kube-system`, Wave `1`), `kustomization.yaml`, `vault-connection.yaml`, `vault-auth.yaml`, `vault-static-secret.yaml` | Moves `kube-system` VSO resources (`headlamp-password` -> `headlamp-secret`) out of `home/charts/vault`. | `kubectl get vaultstaticsecret headlamp-password -n kube-system` valid; `Secret/headlamp-secret` intact. |

### 5.2 Existing Wave 0 infrastructure controllers handoff (Steps 8 through 12)

> [!IMPORTANT]
> **Delete unowned standalone `Application` BEFORE pushing `config.json`.**
> The five pre-existing `Application` objects (`metallb`, `cert-manager`, `vault-secrets-operator`, `longhorn`, `vault`) have no `ownerReference` to `ApplicationSet/infrastructure-controllers`. Pushing `config.json` before deleting the old standalone `Application` causes an ownership-collision stall.

For **each** of Steps 8 through 12, execute this exact non-destructive handoff sequence one controller at a time:
1. Prepare `infrastructure/controllers/<name>/config.json` (including `ignoreDifferences: [...]`) and `values.yaml` locally from Phase 0 exports (`existing-argocd-apps.yaml`, `values-<name>.yaml`, `vault-live.yaml`). Validate locally with `helm template`.
2. Verify the existing standalone `Application` has **no** cascade finalizer:
   ```bash
   kubectl get app <name> -n argocd -o jsonpath='{.metadata.finalizers}'
   # If non-empty:
   # kubectl patch app <name> -n argocd --type=merge -p '{"metadata":{"finalizers":null}}'
   ```
3. Delete ONLY the old standalone `Application` non-cascading **before** pushing:
   ```bash
   argocd app delete <name> --cascade=false --yes
   ```
   Live controller pods, CRDs, and Longhorn/Vault storage remain untouched.
4. Regenerate `ARCHITECTURE.md`, commit and push `infrastructure/controllers/<name>/`, and wait for `ApplicationSet/infrastructure-controllers` to create the new `Application/<name>` with proper `ownerReferences`.
5. Run `./scripts/track-migration-step.sh snapshot --pre <step> <name> <ns>` and `argocd app diff <name>`. If webhooks or mutated fields drift, update `ignoreDifferences` in `config.json` before syncing.
6. Run `argocd app sync <name>`, capture post-sync snapshot, and verify the controller holds across at least one refresh cycle.

| Step | Directory | Chart and revision | Key values / guardrails | Verification command |
| :---: | :--- | :--- | :--- | :--- |
| 8 | `infrastructure/controllers/metallb/` | `metallb` `0.15.3` (`metallb-system`) | Values reconciled from Phase 0. Add webhook `caBundle` `ignoreDifferences` in `config.json` if diff shows it. | `kubectl get pods -n metallb-system` all `Running` across k3s HA nodes; `.20`, `.53`, `.54` healthy. |
| 9 | `infrastructure/controllers/cert-manager/` | `cert-manager` `v1.20.2` (`cert-manager`) | Exact registered OCI `repoURL` from Phase 0; `crds.enabled: true`; webhook `caBundle` `ignoreDifferences` in `config.json`. Add Step 9b (`trust-manager`) if found in Phase 0. | `kubectl get pods -n cert-manager` all `Running`; `kubectl get cert -A` all `READY=True`. |
| 10 | `infrastructure/controllers/vault-secrets-operator/` | `vault-secrets-operator` `1.4.0` (`vault-secrets-operator-system`) | Fixes `DEF-06` folder naming (`vault-secret-operator` -> `vault-secrets-operator`). | `kubectl get pods -n vault-secrets-operator-system`; `kubectl get vaultstaticsecret -A` all valid. |
| 11 | `infrastructure/controllers/longhorn/` | `longhorn` `1.6.1` (`longhorn-system`) | Reconcile audited live values; **keep `prune: false` permanently**. | `kubectl get pods -n longhorn-system`; Longhorn UI shows all 6 volumes `Healthy` and `Attached` across HA nodes. |
| 12 | `infrastructure/controllers/vault/` | `vault` `v0.32.0` (`vault`) | Reconcile audited live Raft/storage/AWS KMS seal values from `vault-live.yaml` (`DEF-05`); **keep `prune: false` permanently**. **Hard stop on ANY diff under `StatefulSet/vault` `spec.template`** (a 2-node Raft cluster has zero fault tolerance; restarting even `vault-1` breaks quorum). Confirm auto-unseal is active (or Shamir unseal keys are in hand) and Raft snapshot exists in `${BACKUP_DIR}` before syncing. | `kubectl exec -n vault vault-0 -- vault status` and `vault-1` both `Initialized: true`, `Sealed: false`, unchanged Pod UIDs, and zero restarts. |

---

## 6. Phase 3: Service-by-service application rollout (Steps 13 through 21)

### 6.1 Stateless canaries (Steps 13 through 15)

| Step | Directory | Files to create | Defect fixed / key detail | Verification check |
| :---: | :--- | :--- | :--- | :--- |
| 13 | `apps/homepage/` | `config.json` (`home`, Wave `3`), `kustomization.yaml`, `serviceaccount.yaml`, `rbac.yaml`, `configmap.yaml`, `deployment.yaml`, `service.yaml`, `ingress.yaml` | **Stateless Kustomize canary.** Explicit `metadata.namespace: home` on all namespaced objects. Fixes `deploment.yaml` typo and carries forward Argo CD tile (`DEF-09`). Optional Deployment rollback drill here per [test-plan.md](./test-plan.md). | TLS + HTTP check on `https://homepage.teegeedoubleyou.work`; K8s cluster widgets and Argo CD tile load. |
| 14 | `apps/reverse-proxy/` | `config.json` (`home`, Wave `2`), `kustomization.yaml`, `plex.yaml`, `proxmox.yaml`, `synology.yaml`, `unifi.yaml`, `wireguard.yaml` | 25 objects (`Certificate`, `ServersTransport`, headless `Service`, `EndpointSlice`, `IngressRoute`). | All 5 certs `Ready=True`; TLS + HTTP check passes on all 5 external hostnames. |
| 15 | `infrastructure/controllers/headlamp/` | `config.json` (`kube-system`, Wave `2`, `releaseName: home`, `ignoreDifferences: []`), `values.yaml` | **Stateless Helm `releaseName: home` canary.** Extract `headlamp:` block from `home/values.yaml`. Note: proves non-aliased `releaseName: home` adoption (does not cover Pi-hole's `.Chart.Name` container rename, which Step 20 handles explicitly). | `argocd app diff headlamp` shows zero selector error; `Deployment/home-headlamp` adopts in place; `https://headlamp.teegeedoubleyou.work` loads. |

### 6.2 Shared Vault base and stateful Kustomize workloads (Steps 16 through 19)

Every manifest under `apps/{home-base,uptime-kuma,bookstack,scrypted}/` MUST set explicit `metadata.namespace: home` and preserve exact `containers[].name` and `volumes[].name`.

| Step | Directory | Files to create | Defect fixed / SSA remediation | Verification check |
| :---: | :--- | :--- | :--- | :--- |
| 16 | `apps/home-base/` | `config.json` (`home`, Wave `1`), `kustomization.yaml`, `vault-connection.yaml`, `vault-auth.yaml`, `pihole-secret.yaml`, optional `letsencrypt-certificate.yaml` (`DEF-04`) | `DEF-02`: move `namespace: home` into `metadata`. Because SSA does not remove Helm-owned `spec.namespace`, run one-time removal: `kubectl patch vaultauth vault-auth -n home --type=json -p '[{"op":"remove","path":"/spec/namespace"}]'`. `DEF-07`: single owner for `pihole-password`. `DEF-04`: include `letsencrypt-certificate.yaml` here (not Step 6) only if Phase 0 proved active usage. | `kubectl get vaultconnection,vaultauth,vaultstaticsecret -n home` all valid; `Secret/pihole-secret` intact. |
| 17 | `apps/uptime-kuma/` | `config.json` (`home`, Wave `3`), `kustomization.yaml`, `pvc.yaml`, `deployment.yaml`, `service.yaml`, `ingress.yaml` | **First stateful app.** `pvc.yaml` sets `storageClassName: longhorn` (`DEF-08`) and `argocd.argoproj.io/sync-options: Prune=false`. Preserve `name: home-uptime-kuma`, `containers[0].name: uptime-kuma`, and immutable selector `app.kubernetes.io/instance: home`. | PV name matches Phase 0; zero Pod restarts; monitors intact at `https://uptime-kuma.teegeedoubleyou.work`. |
| 18 | `apps/bookstack/` | `config.json` (`home`, Wave `3`), `kustomization.yaml`, `vault-static-secret.yaml`, `pvc.yaml`, `mysql-external.yaml`, `deployment.yaml`, `service.yaml`, `ingress.yaml` | Both PVCs (`bookstack-uploads-pvc`, `bookstack-storage-uploads-pvc`) carry `storageClassName: longhorn` and `Prune=false`. External MariaDB `EndpointSlice` `192.168.1.6:3306`. | Both PV bindings match Phase 0; zero Pod restarts; OIDC SSO login and shelves work at `https://bookstack.teegeedoubleyou.work`. |
| 19 | `apps/scrypted/` | `config.json` (`home`, Wave `3`), `kustomization.yaml`, `pvc.yaml`, `deployment.yaml`, `service.yaml`, `ingress.yaml` | 10Gi PVC `home-scrypted` (`storageClassName: longhorn`, `Prune=false`), `hostNetwork: true`, `nodeSelector: zack-node-01`, `containers[0].name: scrypted`, `volumes[0].name: home-scrypted`, immutable selector `app.kubernetes.io/instance: home`. | PV binding matches Phase 0; Pod remains on `zack-node-01`; camera streams and `https://scrypted.teegeedoubleyou.work` stay live. |

### 6.3 Dual Pi-hole pair: mandatory `pihole-2` first, container rename guard, hold, then `pihole-1` (Steps 20 and 21)

> [!CAUTION]
> **Mandatory pre-sync container rename to prevent SSA dual-container CrashLoopBackOff.**
> Because `home/Chart.yaml` aliased `pihole-2.36.0.tgz` as `pihole-1` and `pihole-2`, live Deployments name `containers[0]` as `pihole-1` and `pihole-2`, whereas the standalone chart names `containers[0]` as `pihole` and updates three `checksum.config.*` annotations. Syncing directly under `ServerSideApply=true` (or client-side apply without `last-applied-configuration`) merges two containers (`[pihole-2, pihole]`) into one Pod and CrashLoops on port 53/80. Always adopt `pihole-2` (`.54`, secondary) first while `pihole-1` (`.53`, primary) remains untouched under Helm. Applying the surgical container rename patch followed by `argocd app sync` triggers **two** brief `Recreate` rollouts per instance (rollout 1 from the container rename patch, rollout 2 from the `checksum.config.*` annotation updates); use `--timeout=300s` to accommodate k3s HA Longhorn RWO detach/attach plus Pi-hole's 60s `readinessProbe.initialDelaySeconds`.

**Step 20 — First Pi-hole (`pihole-2`, `192.168.1.54`, secondary DNS):**
1. Create `apps/pihole/values-common.yaml` (translating `&pihole-common`, `&pihole-service-common`, `&pihole-ingress-common` from `home/values.yaml` and adding `persistentVolumeClaim.annotations: { argocd.argoproj.io/sync-options: Prune=false }`).
2. Create **only** `apps/pihole/pihole-2/config.json` (`releaseName: "home"`) and `apps/pihole/pihole-2/values.yaml` (`nameOverride: pihole-2`, LoadBalancer IP `192.168.1.54`, `pihole-2.teegeedoubleyou.work`, `pihole-2-tls-secret`). Do **not** create `pihole-1` yet.
3. Run the pre-sync surgical container rename on `Deployment/home-pihole-2` (rollout #1) and prove via live SSA dry-run that only 1 container (`name: pihole`) results:
   ```bash
   kubectl patch deploy home-pihole-2 -n home --type=json \
     -p '[{"op":"replace","path":"/spec/template/spec/containers/0/name","value":"pihole"}]'
   kubectl rollout status deploy/home-pihole-2 -n home --timeout=300s

   helm template home ./home/charts/pihole-2.36.0.tgz --namespace home \
     -f apps/pihole/values-common.yaml \
     -f apps/pihole/pihole-2/values.yaml \
     | kubectl apply --server-side --force-conflicts --dry-run=server -n home -o yaml -f - \
     | python3 -c '
   import sys, yaml
   found = False
   for d in yaml.safe_load_all(sys.stdin):
       if not d:
           continue
       items = d.get("items", [d]) if d.get("kind") == "List" else [d]
       for item in items:
           if item and item.get("kind") == "Deployment" and item["metadata"]["name"] == "home-pihole-2":
               found = True
               names = [c["name"] for c in item["spec"]["template"]["spec"]["containers"]]
               print("Dry-run containers:", names)
               assert names == ["pihole"], f"Expected [pihole], got {names}"
   assert found, "Deployment/home-pihole-2 not found in dry-run output"
   '
   ```
   If a `Recreate` rollout stalls in `ContainerCreating` on k3s HA, inspect Longhorn RWO volume handoff before retrying: `kubectl get volumeattachments` and `kubectl get volumes.longhorn.io -n longhorn-system`.
4. Regenerate `ARCHITECTURE.md`, commit and push `apps/pihole/values-common.yaml`, `apps/pihole/pihole-2/`, and `ARCHITECTURE.md`.
5. Wait for `Application/pihole-2`, capture pre-sync snapshot (`./scripts/track-migration-step.sh snapshot --pre 20 pihole-2 home`), and verify `argocd app diff pihole-2` shows zero `spec.selector` conflict, zero `loadBalancerIP` change, only `Prune=false` added on `PersistentVolumeClaim/home-pihole-2`, and the expected three `checksum.config.*` annotation updates.
6. Run `argocd app sync pihole-2`, wait for rollout #2 (`kubectl rollout status deploy/home-pihole-2 -n home --timeout=300s`), and capture the post-rollout baseline with `--allow-pod-rollout`:
   ```bash
   ./scripts/track-migration-step.sh snapshot --allow-pod-rollout 20 pihole-2 home
   ```
7. **Hold gate (minimum 15 to 30 minutes of live LAN traffic, or overnight):**
   Note: if `home-pihole-2` moved to another k3s HA node during `Recreate`, MetalLB L2 (`externalTrafficPolicy: Local`) sends gratuitous ARP after readiness passes; LAN ARP caches may take 15 to 60 seconds to converge, so retry the first `dig` if it times out immediately after rollout.
   ```bash
   dig @192.168.1.54 bookstack.teegeedoubleyou.work +short        # must return 192.168.1.20
   dig +tcp @192.168.1.54 bookstack.teegeedoubleyou.work +short   # must return 192.168.1.20
   dig @192.168.1.54 cloudflare.com +short                        # must return valid A records
   curl -sS -o /dev/null -w '%{http_code}\n' https://pihole-2.teegeedoubleyou.work/admin/
   kubectl get pvc home-pihole-2 -n home -o wide                  # PV name matches Phase 0
   kubectl logs -n home deploy/home-pihole-2 --tail=50            # zero FTL errors
   ./scripts/track-migration-step.sh snapshot \
     --baseline-pods "${HOME}/.local/state/argocd-migration-backup/steps/20-pihole-2/post-pods.txt" \
     --baseline-events "${HOME}/.local/state/argocd-migration-backup/steps/20-pihole-2/pre-events.txt" \
     20-hold pihole-2 home
   ```
   Confirm zero restarts and unchanged Pod UID after rollout #2, plus steady `Synced`/`Healthy` status. If anything fails to hold, revert Git first (`git pull --ff-only && git revert <step-20-sha> --no-edit && git push`) then run `argocd app delete pihole-2 --cascade=false --yes || true`. Primary DNS (`pihole-1`, `.53`) was never touched.

**Step 21 — Second Pi-hole (`pihole-1`, `192.168.1.53`, primary DNS):**
Only after Step 20 (`pihole-2`) passes its hold gate, repeat the exact same procedure for `pihole-1`:
1. Patch `Deployment/home-pihole-1` container 0 name from `pihole-1` to `pihole` (`--timeout=300s`) and verify 1 container via live SSA dry-run.
2. Create `apps/pihole/pihole-1/config.json` and `values.yaml` (`nameOverride: pihole-1`, `192.168.1.53`, `pihole-1.teegeedoubleyou.work`, `pihole-1-tls-secret`), regenerate `ARCHITECTURE.md`, commit, push, diff, sync (`--timeout=300s`), run `snapshot --allow-pod-rollout 21 pihole-1 home`, and pass the identical UDP/TCP/external DNS, admin UI, PV binding, log, and 15 to 30 minute hold checks (`snapshot --baseline-pods .../21-pihole-1/post-pods.txt --baseline-events .../21-pihole-1/pre-events.txt 21-hold pihole-1 home`) against `192.168.1.53`.

---

## 7. Phase 4: Stage 1B soak period (24 to 72 hours)

1. Update the four `ApplicationSet`s in `bootstrap/applicationsets/` (and `bootstrap/root-app.yaml`) to add:
   ```yaml
   automated:
     prune: false
     selfHeal: false
   ```
   Keep `preserveResourcesOnDeletion: true`, keep `home/` in Git, and keep `sh.helm.release.v1.home.*` Secrets in the cluster.
2. Observe for 24 to 72 hours across multiple VSO `refreshAfter: 1h` cycles and cert-manager renewal checks.
3. **Soak exit criteria:** All 22 Applications (`root-app` plus 21 child apps, or 23 if `trust-manager` was added) report `Synced` and `Healthy`, zero unexpected Pod restarts, zero `OutOfSync` flapping, and `python3 scripts/generate-architecture.py --check` passes cleanly.

---

## 8. Phase 5: Post-soak retirement and Stage 2 hardening

Execute in two separate commits after Phase 4 soak passes:

**Commit A — Retire Helm metadata and enable Stage 2 sync policies:**
1. Verify all 6 PVCs carry `argocd.argoproj.io/sync-options: Prune=false`, verify zero TLS/VSO-generated Secrets carry `argocd.argoproj.io/tracking-id` (see [test-plan.md](./test-plan.md) Section 5.2), and confirm `~/.local/state/argocd-migration-backup/home-helm-secrets-backup.yaml` is readable and non-empty.
2. Delete ONLY the legacy Helm release Secrets (never `helm uninstall`):
   ```bash
   kubectl delete secrets -n home -l owner=helm,name=home
   helm list -n home   # must no longer show "home"
   ```
3. Update `bootstrap/applicationsets/{infrastructure-configs,home-kustomize-apps,home-helm-apps}.yaml` to `automated: { prune: true, selfHeal: true }` (keeping `preserveResourcesOnDeletion: true`).
4. Keep `infrastructure-controllers.yaml` permanently on `prune: false` (optionally setting `selfHeal: true` only after confirming zero controller drift).
5. Regenerate `ARCHITECTURE.md`, commit and push.

**Commit B — Git cleanup:**
1. Remove `home/`, `.github/workflows/deploy.yml`, old `infrastructure/*/application.yaml`, and empty `infrastructure/headlamp/` from Git.
2. Run `python3 scripts/generate-architecture.py` and verify `ARCHITECTURE.md` regenerates cleanly from `infrastructure/` and `apps/` alone (confirming all 16 HTTPS routes, Pi-hole `.53`/`.54` VIP and DNS edges, `-web` backends, 6 PVCs, and Headlamp RBAC remain intact).
3. Commit and push. Verify `.github/workflows/update-architecture.yml` passes in GitHub Actions.

---

## 9. Master rollback reference

| Failure point | Instant non-destructive rollback |
| :--- | :--- |
| Any single step in Steps 1 through 21 | Revert Git **first** so the running `ApplicationSet` cannot recreate the app: `git pull --ff-only origin main && git revert <step-sha> --no-edit && git push origin main`, then confirm non-cascading removal (`argocd app delete <app> --cascade=false --yes || true`). Live workload stays untouched under Helm. |
| Bootstrap or `ApplicationSet` issue (Phases 1 through 4) | Delete BOTH `root-app` and all four `ApplicationSet`s without cascade: `kubectl delete -f bootstrap/root-app.yaml && kubectl delete -k bootstrap/applicationsets` (safe because `preserveResourcesOnDeletion: true` and no finalizers). Confirm zero generated `Application`s remain (`argocd app delete <app> --cascade=false --yes` for any leftover). Resume Helm from `git checkout pre-argocd-migration`, and re-apply `infrastructure/{cert-manager,longhorn,metallb,vault,vault-secret-operator}/application.yaml` from `pre-argocd-migration` if restoring standalone Argo CD tracking of those five controllers. |
| Post-Phase 5 (after Helm Secret deletion) | First delete `root-app` and `ApplicationSet`s non-cascading (`kubectl delete -f bootstrap/root-app.yaml && kubectl delete -k bootstrap/applicationsets`), restore backed-up Helm release Secrets (`kubectl apply -f ~/.local/state/argocd-migration-backup/home-helm-secrets-backup.yaml`), check out tag `pre-argocd-migration`, re-apply `infrastructure/*/application.yaml` for the five Wave 0 controllers if desired, and verify `helm status home -n home`. |
| Volume corruption (last resort) | Restore affected volume from Phase 0 Longhorn snapshot (all backing PVs use `reclaimPolicy: Retain`). |
