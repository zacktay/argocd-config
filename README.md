# Home Kubernetes cluster configuration

This repository holds the GitOps configuration for a homelab k3s HA cluster. Argo CD reconciles the cluster state from the `main` branch using one root `Application`, two `AppProject` resources, and four `ApplicationSet` generators.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the live service inventory, network topology, Ingress endpoints, PersistentVolumeClaims, and Vault secret mappings. GitHub Actions updates that file on pushes to `main` via [.github/workflows/update-architecture.yml](.github/workflows/update-architecture.yml). You can regenerate it locally with:

```bash
python3 scripts/generate-architecture.py
```

## How deployments work now

Do not run `helm upgrade` for workloads or controllers managed in this repository. Commit and push your changes to `main`, and Argo CD reconciles them to the cluster.

### Bootstrap and ApplicationSet structure

[bootstrap/root-app.yaml](bootstrap/root-app.yaml) points Argo CD at the `bootstrap/` directory. [bootstrap/kustomization.yaml](bootstrap/kustomization.yaml) deploys two `AppProject` resources in sync wave `-2` and four `ApplicationSet` generators in sync wave `-1`. Each `ApplicationSet` scans Git for `config.json` files and generates one Argo CD `Application` per directory (21 applications total).

| ApplicationSet | Source pattern | AppProject | Packaging | Automated sync policy |
| :--- | :--- | :--- | :--- | :--- |
| `infrastructure-controllers` | `infrastructure/controllers/*/config.json` | `infrastructure` | Multi-source Helm (upstream chart plus repo `values.yaml`) | `prune: false`, `selfHeal: true` (`headlamp` opts into `prune: true`) |
| `infrastructure-configs` | `infrastructure/configs/*/config.json` | `infrastructure` | Kustomize | `prune: true`, `selfHeal: true` |
| `home-kustomize-apps` | `apps/*/config.json` (excludes `apps/pihole/*`) | `apps` | Kustomize | `prune: true`, `selfHeal: true` |
| `home-helm-apps` | `apps/pihole/*/config.json` | `apps` | Multi-source Helm (`values-common.yaml` plus instance `values.yaml`) | `prune: true`, `selfHeal: true` |

All four `ApplicationSet` generators share these safety defaults:

- `preserveResourcesOnDeletion: true` and no `resources-finalizer.argocd.argoproj.io` finalizer keep live Kubernetes objects in place if an `Application`, `ApplicationSet`, or `config.json` is deleted.
- `CreateNamespace=true` creates missing destination namespaces automatically when allowed by the target `AppProject` ([bootstrap/projects/apps-project.yaml](bootstrap/projects/apps-project.yaml) whitelists `Namespace/home`).
- `ServerSideApply=true` and `RespectIgnoreDifferences=true` avoid client-side last-applied annotation drift and respect configured `ignoreDifferences` rules.
- Retry backoff retries failed syncs up to 5 times, starting at 10 seconds with a 3-minute cap.
- PersistentVolumeClaims in `home` carry `argocd.argoproj.io/sync-options: Prune=false` so automated pruning never deletes volumes.

`root-app` itself runs with `automated: { prune: false, selfHeal: false }`.

### Day-to-day deployment tasks

#### Deploy changes to a Kustomize app or infrastructure config

1. Edit the Kubernetes manifests under `apps/<app>/` or `infrastructure/configs/<config>/`.
2. Validate the Kustomize build locally with `kubectl kustomize apps/<app> >/dev/null` (or the matching `infrastructure/configs/<config>` path).
3. Commit and push to `main`.
4. Argo CD detects the commit, applies new and modified resources, prunes deleted resources, and reverts manual cluster edits.

#### Update Pi-hole (`pihole-1` and `pihole-2`)

1. Edit shared settings in [apps/pihole/values-common.yaml](apps/pihole/values-common.yaml) or instance settings in `apps/pihole/<instance>/values.yaml`.
2. To upgrade the upstream chart version, update `targetRevision` in `apps/pihole/<instance>/config.json`.
3. Roll out `pihole-2` (secondary DNS at `192.168.1.54`) first, verify DNS and the web UI, and then update `pihole-1` (primary DNS at `192.168.1.53`) in a separate commit.
4. Argo CD reconciles each multi-source Helm release automatically with `prune: true` and `selfHeal: true`.

#### Upgrade an infrastructure controller

Infrastructure controllers (`cert-manager`, `headlamp`, `longhorn`, `metallb`, `trust-manager`, `vault-secrets-operator`) auto-apply new and changed resources and revert manual cluster edits (`selfHeal: true`). By default they keep `prune: false` so upgrades do not auto-delete CRDs or services; a stateless UI controller can opt into pruning by setting `"prune": true` in its `config.json` (used by `headlamp`).

1. Update `targetRevision` in `infrastructure/controllers/<controller>/config.json` or adjust `infrastructure/controllers/<controller>/values.yaml`.
2. Commit and push to `main`.
3. Check the application status in the Argo CD UI (`argocd.teegeedoubleyou.work`) or CLI. For controllers on `prune: false`, prune orphaned resources manually if the chart upgrade removed objects and you confirmed they are safe to delete.

#### Add a new application or controller

1. Verify that the target `AppProject` ([bootstrap/projects/apps-project.yaml](bootstrap/projects/apps-project.yaml) or [bootstrap/projects/infrastructure-project.yaml](bootstrap/projects/infrastructure-project.yaml)) allows the source repository, destination namespace, and any cluster-scoped resource kinds. With `CreateNamespace=true`, Argo CD creates missing namespaces that the `AppProject` permits.
2. Add a directory under the matching generator path with a `config.json` file and either a `kustomization.yaml` (for Kustomize apps and configs) or a `values.yaml` (for Helm controllers).
   - For infrastructure controllers, include `"ignoreDifferences": []` in `config.json` (required by `missingkey=error`) and commit `{}` in `values.yaml` when there are no overrides. Set `"prune": true` only if the controller should auto-prune deleted objects.
   - For PersistentVolumeClaims, include the `argocd.argoproj.io/sync-options: Prune=false` annotation.
   - For non-Pi-hole Helm apps in `home`, add a new `ApplicationSet` or generalize [bootstrap/applicationsets/home-helm-apps.yaml](bootstrap/applicationsets/home-helm-apps.yaml), which currently scopes to `apps/pihole/*/config.json`.
3. Commit and push to `main`. The `ApplicationSet` generates the new `Application` automatically.

#### Roll back a deployment

Revert the change in Git and push to `main`:

```bash
git pull --ff-only origin main
git revert <commit-sha>
git push origin main
```

Do not delete an `Application` object to roll back a change, because its `ApplicationSet` recreates it from `main`. Longhorn does not support minor-version downgrades.

#### Trigger an immediate refresh or inspect drift

Argo CD polls `main` on its default 3-minute interval. To inspect or sync immediately from the CLI:

```bash
argocd app list
argocd app diff <app-name>
argocd app sync <app-name>
```

## Repository structure

- `bootstrap/`: Root `Application` (`root-app.yaml`), `AppProject` definitions (`projects/`), and the four `ApplicationSet` generators (`applicationsets/`).
- `infrastructure/controllers/`: Six upstream Helm controller definitions (`cert-manager`, `headlamp`, `longhorn`, `metallb`, `trust-manager`, `vault-secrets-operator`). Each folder holds a `config.json` and a `values.yaml`.
- `infrastructure/configs/`: Seven Kustomize companion configs (`argocd-config`, `cert-manager-config`, `headlamp-config`, `longhorn-config`, `metallb-config`, `traefik-config`, `vault-config`) for Ingresses, Issuers, MetalLB pools, RBAC, and Vault Secrets Operator bindings.
- `apps/`: Workloads deployed to the `home` namespace.
  - Kustomize apps (6): `bookstack`, `home-base`, `homepage`, `reverse-proxy`, `scrypted`, `uptime-kuma`.
  - Helm apps (2): `pihole/pihole-1` and `pihole/pihole-2`, sharing `pihole/values-common.yaml`.
- `scripts/`: Architecture doc generator (`generate-architecture.py`) and migration helper scripts.
- `.github/workflows/`: CI workflow (`update-architecture.yml`) that validates and updates [ARCHITECTURE.md](ARCHITECTURE.md).

## Components managed outside Argo CD

Four layers stay outside Argo CD management:

1. **Argo CD itself (`argocd` namespace):** Installed out-of-band. Bootstrap this repository onto a fresh Argo CD instance with `kubectl apply -f bootstrap/root-app.yaml`. Argo CD only manages its own IngressRoute and TLS certificate through [infrastructure/configs/argocd-config](infrastructure/configs/argocd-config).
2. **Traefik controller (`kube-system` namespace):** Bundled with k3s. Argo CD only manages the dashboard Service and Ingress through [infrastructure/configs/traefik-config](infrastructure/configs/traefik-config).
3. **Cloudflare Gateway (`cloudflare-gateway` namespace):** Installed and upgraded out-of-band.
4. **HashiCorp Vault (`vault` namespace):** Kept out-of-band on purpose so inline AWS KMS auto-unseal credentials never enter Git. Argo CD only manages Vault Ingress and RBAC through [infrastructure/configs/vault-config](infrastructure/configs/vault-config).

### Manual Vault bootstrap and recovery

Install or upgrade Vault directly with Helm using a local, uncommitted `vault-values.yaml`:

```bash
kubectl create namespace vault
helm repo add hashicorp https://helm.releases.hashicorp.com
helm upgrade --install vault hashicorp/vault --namespace vault -f vault-values.yaml
```

Initialize and unseal the first Vault node:

```bash
kubectl exec -ti vault-0 -n vault -- vault operator init
kubectl exec -ti vault-0 -n vault -- vault operator unseal
```

Join and unseal additional Raft nodes:

```bash
kubectl -n vault exec -it vault-1 -- vault operator raft join https://vault-0.vault-internal.vault.svc.cluster.local:8200
kubectl -n vault exec -it vault-1 -- vault operator unseal
```

Example AWS KMS auto-unseal stanza kept in the local `vault-values.yaml` (see the [HashiCorp AWS KMS seal documentation](https://developer.hashicorp.com/vault/docs/configuration/seal/awskms#awskms-example)):

```hcl
seal "awskms" {
  region     = "ap-southeast-1"
  access_key = "YOUR_ACCESS_KEY"
  secret_key = "YOUR_SECRET_KEY"
  kms_key_id = "YOUR_KMS_KEY_ID"
}
```

Enable Kubernetes auth in Vault so Vault Secrets Operator can read secrets:

```bash
vault write auth/kubernetes/config \
  token_reviewer_jwt="$(cat /var/run/secrets/kubernetes.io/serviceaccount/token)" \
  kubernetes_host="https://$KUBERNETES_PORT_443_TCP_ADDR:443" \
  kubernetes_ca_cert=@/var/run/secrets/kubernetes.io/serviceaccount/ca.crt
```

Create the read policy for Vault Secrets Operator:

```bash
kubectl exec -it vault-0 -n vault -- /bin/sh
vault policy write vso-reader - <<EOF
path "secret/data/*" {
  capabilities = ["read"]
}
EOF
```

## Legacy deployment workflow (old behavior)

Before the Argo CD migration (removed in commit `a4b194d`), this repository used an umbrella Helm chart and manual controller installs instead of `ApplicationSet` GitOps.

### Umbrella `home/` Helm chart

All application manifests and companion configs lived under a single `home/` chart (`home/Chart.yaml`, `home/values.yaml`, and sub-charts under `home/charts/`). Deployments ran either manually from a workstation or through a manual `workflow_dispatch` GitHub Actions workflow (`.github/workflows/deploy.yml`) on a self-hosted runner:

```bash
helm upgrade --install "home" "./home" --namespace "home" --create-namespace
```

Updating any single app required re-running `helm upgrade` for the entire `home` release.

### Manual controller installs

Core controllers that are now managed by `infrastructure-controllers` were previously installed and upgraded by hand with one-off Helm commands:

```bash
# MetalLB
helm repo add metallb https://metallb.github.io/metallb
helm install metallb metallb/metallb --namespace metallb-system --create-namespace

# cert-manager and trust-manager
helm install cert-manager oci://quay.io/jetstack/charts/cert-manager --version v1.20.2 --namespace cert-manager --create-namespace --set crds.enabled=true
helm upgrade trust-manager oci://quay.io/jetstack/charts/trust-manager --install --namespace cert-manager --wait

# Vault Secrets Operator
helm install vault-secrets-operator hashicorp/vault-secrets-operator --namespace vault-secrets-operator-system --create-namespace --version 1.4.0
```

Those controllers are now declared under `infrastructure/controllers/` and reconciled by Argo CD. Do not run the legacy `helm install` or `helm upgrade` commands above on a cluster already managed by `root-app`.
