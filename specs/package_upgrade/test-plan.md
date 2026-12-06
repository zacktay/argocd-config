# Argo CD stack package upgrade test and verification plan

This plan defines the offline, pre-sync, and post-sync verification procedures for [spec.md](./spec.md) and [plan.md](./plan.md). Every command below is read-only unless explicitly marked as a dry-run.

## 1. Static and offline verification suite

Run this suite locally before Phase 0 and before every step commit.

### 1.1 Repository manifest and floating-tag checks

```bash
#!/usr/bin/env bash
set -euo pipefail

echo "1. Checking Kustomize builds..."
kubectl kustomize bootstrap/projects > /dev/null
kubectl kustomize bootstrap/applicationsets > /dev/null
kubectl kustomize bootstrap > /dev/null

for dir in infrastructure/configs/* apps/*; do
  if [ -f "${dir}/kustomization.yaml" ]; then
    echo "   kustomize: ${dir}"
    kubectl kustomize "${dir}" > /dev/null
  fi
done

echo "2. Checking bootstrap non-recursion..."
if kubectl kustomize bootstrap | grep -Eq '^  name: root-app$'; then
  echo "FAIL: bootstrap/kustomization.yaml must not render Application/root-app." >&2
  exit 1
fi

echo "3. Checking ARCHITECTURE.md freshness..."
python3 scripts/generate-architecture.py --check

echo "4. Checking track-migration-step.sh syntax..."
bash -n scripts/track-migration-step.sh
```

After Phase 1 completes (Steps 1 through 5), run the fixed floating-tag gate (must return empty):

```bash
grep -rnE 'image:.*(:latest|:2(["[:space:]]|$))' apps/
```

### 1.2 Offline Helm pre-render (post-Phase-6 targets and all 7 Longhorn hops)

Run this before starting Phase 1 to verify post-Phase-6 `headlamp`, `pihole-2`, and `pihole-1` templates and all 7 Longhorn hops before committing to Hop 1:

```bash
helm repo add headlamp https://kubernetes-sigs.github.io/headlamp/
helm repo add pihole https://mojo2600.github.io/pihole-kubernetes
helm repo add metallb https://metallb.github.io/metallb
helm repo add hashicorp https://helm.releases.hashicorp.com
helm repo add longhorn https://charts.longhorn.io
helm repo update

# Post-Phase-6 Headlamp and Pi-hole verification
helm template headlamp headlamp/headlamp --version 0.46.0 -n kube-system \
  -f infrastructure/controllers/headlamp/values.yaml > /dev/null

for inst in pihole-2 pihole-1; do
  helm template "${inst}" pihole/pihole --version 2.39.0 -n home \
    -f apps/pihole/values-common.yaml \
    -f "apps/pihole/${inst}/values.yaml" > "/tmp/${inst}-2.39.0.yaml"
  grep -q "name: home-${inst}" "/tmp/${inst}-2.39.0.yaml"
done

# TLS and SSA-guarded controllers
helm template cert-manager oci://quay.io/jetstack/charts/cert-manager --version v1.21.3 -n cert-manager \
  -f infrastructure/controllers/cert-manager/values.yaml > /dev/null
helm template trust-manager oci://quay.io/jetstack/charts/trust-manager --version v0.26.0 -n cert-manager \
  -f infrastructure/controllers/trust-manager/values.yaml > /dev/null
helm template vault-secrets-operator hashicorp/vault-secrets-operator --version 2.0.0 -n vault-secrets-operator-system \
  -f infrastructure/controllers/vault-secrets-operator/values.yaml > /dev/null
helm template metallb metallb/metallb --version 0.16.2 -n metallb-system \
  --set frrk8s.enabled=false --set speaker.frr.enabled=false > /dev/null

# All 7 Longhorn hops offline render and NetworkPolicy inspection
for ver in 1.7.3 1.8.2 1.9.2 1.10.5 1.11.3 1.12.2 1.13.0; do
  echo "Rendering longhorn ${ver}..."
  helm template longhorn longhorn/longhorn --version "${ver}" -n longhorn-system \
    --set preUpgradeChecker.jobEnabled=false \
    --set preUpgradeChecker.upgradeVersionCheck=true > "/tmp/longhorn-${ver}.yaml"
done
```

Inspect rendered container lists across all 7 Longhorn hops and inspect all `NetworkPolicy` objects in `/tmp/longhorn-1.13.0.yaml` before starting Hop 1:

```bash
python3 - <<'PY'
import glob, yaml

for path in sorted(glob.glob("/tmp/longhorn-*.yaml")):
    docs = [d for d in yaml.safe_load_all(open(path)) if isinstance(d, dict)]
    netpols = [d["metadata"]["name"] for d in docs if d.get("kind") == "NetworkPolicy"]
    workloads = {}
    for d in docs:
        if d.get("kind") in ("Deployment", "DaemonSet", "StatefulSet"):
            cnames = [c["name"] for c in d["spec"]["template"]["spec"].get("containers", [])]
            workloads[f'{d["kind"]}/{d["metadata"]["name"]}'] = cnames
    print(f"=== {path} (NetworkPolicies: {netpols}) ===")
    for k, v in sorted(workloads.items()):
        print(f"  {k}: {v}")
PY
```

## 2. Live SSA dry-run gate and container-list check (`FND-017`)

Before pushing any Helm chart bump, run a live Server-Side Apply dry-run and unwrap `kind: List` output (`FND-017`) so silent container-merge collisions fail the check before touching `main`:

```bash
helm template <release> <chart> --version <target> -n <namespace> -f <values> \
  | kubectl apply --server-side --force-conflicts --dry-run=server -f - -o yaml \
  | python3 - <<'PY'
import sys, yaml

raw = yaml.safe_load(sys.stdin)
items = raw.get("items", [raw]) if isinstance(raw, dict) and raw.get("kind") == "List" else [raw]
for doc in items:
    if not isinstance(doc, dict):
        continue
    kind = doc.get("kind")
    if kind in ("Deployment", "DaemonSet", "StatefulSet"):
        name = doc["metadata"]["name"]
        containers = [c["name"] for c in doc["spec"]["template"]["spec"].get("containers", [])]
        print(f"{kind}/{name}: containers={containers}")
PY
```

Required container-list assertions:

- **Step 10 (`vault-secrets-operator` `2.0.0`, post-patch):** `Deployment/vault-secrets-operator-controller-manager: containers=['manager']` with zero duplicate `https` port warnings.
- **Step 11 (`metallb` `0.16.2`, post-patch):** `DaemonSet/metallb-speaker: containers=['speaker']` and zero `DaemonSet/metallb-frr-k8s` objects.
- **Steps 12–18 (`longhorn`):** Zero unexpected duplicate sidecar containers and zero CRD or webhook dry-run errors.

## 3. Post-step runtime verification probes

### 3.1 Argo CD and cluster health check

```bash
argocd app list
kubectl get pods -A | grep -Ev 'Running|Completed' || true
kubectl get cert -A -o wide
kubectl get vaultstaticsecret -A -o wide
kubectl get volumes.longhorn.io -n longhorn-system -o wide
```

Pass criteria:

- All **22 of 22** Argo CD `Application`s (`root-app` plus 21 `ApplicationSet` applications) report `Synced`, `Healthy`, and `<none>` conditions.
- All `Certificate` resources report `READY=True`.
- All 4 `VaultStaticSecret` resources report `HEALTHY=True` and `READY=True`.
- All 9 Longhorn volumes report `attached` and `healthy`.

### 3.2 Dual Pi-hole DNS probes (Steps 6, 7, 11, and final verification)

```bash
for vip in 192.168.1.54 192.168.1.53; do
  echo "=== DNS probe ${vip} ==="
  dig +short "@${vip}" argocd.teegeedoubleyou.work | grep -qx "192.168.1.20"
  dig +tcp +short "@${vip}" argocd.teegeedoubleyou.work | grep -qx "192.168.1.20"
  dig +short "@${vip}" cloudflare.com | grep -Eq '^[0-9]+\.'
  dig +tcp +short "@${vip}" cloudflare.com | grep -Eq '^[0-9]+\.'
done
```

### 3.3 All 16 HTTPS endpoint probes

```bash
for host in \
  argocd longhorn vault traefik headlamp bookstack homepage \
  pihole-1 pihole-2 scrypted uptime-kuma plex proxmox synology unifi wireguard
do
  path="/"
  if [ "${host}" = "pihole-1" ] || [ "${host}" = "pihole-2" ]; then
    path="/admin/login"
  fi
  code="$(curl -sk -o /dev/null -w '%{http_code}' "https://${host}.teegeedoubleyou.work${path}")"
  printf '%-40s HTTP %s\n' "${host}.teegeedoubleyou.work${path}" "${code}"
  if ! printf '%s' "${code}" | grep -Eq '^(200|301|302|307|308|401)$'; then
    echo "FAIL: unexpected HTTP status ${code} for ${host}" >&2
    exit 1
  fi
done
```

### 3.4 Vault HA quorum probe (Steps 10, 12 through 18)

```bash
for pod in vault-0 vault-1 vault-2; do
  echo "=== ${pod} ==="
  kubectl exec -n vault "${pod}" -- vault status | grep -E 'Initialized|Sealed|HA Mode'
done
kubectl exec -n vault vault-0 -- vault operator raft list-peers
```

## 4. Findings log secret-hygiene scan

Run before committing any edits to [findings-log.md](./findings-log.md) (must return zero matches):

```bash
grep -rnE '(BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY|hvs\.[A-Za-z0-9_-]{10,}|AKIA[0-9A-Z]{16}|[A-Za-z0-9+/]{40,}={1,2})' \
  specs/package_upgrade/findings-log.md || echo "OK: secret hygiene scan clean"
```
