# Argo CD stack and k3s HA package upgrade test and verification plan

This plan defines the offline, pre-sync, and post-sync verification procedures for [spec.md](./spec.md) and [plan.md](./plan.md). Every command below is read-only unless explicitly marked as a dry-run.

## 1. Static and offline verification suite

Run this suite locally in Wave 0 and before every step commit.

### 1.1 Repository manifest, ApplicationSet, and floating-tag checks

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

Verify [infrastructure-controllers.yaml](../../bootstrap/applicationsets/infrastructure-controllers.yaml) renders `spec.syncPolicy.automated` accurately (and omits it when `"automated": false`) before Wave 3A (`C-3`):

```bash
argocd appset generate bootstrap/applicationsets/infrastructure-controllers.yaml -o yaml \
  | grep -E 'name:|automated:|prune:|selfHeal:'
```

After Step 1 (`homepage` `v2.9.1`), run the fixed floating-tag gate (must return empty; `uptime-kuma` and `scrypted` are already pinned at `b567a0b`):

```bash
grep -rnE 'image:.*(:latest|:2(["[:space:]]|$))' apps/
```

### 1.2 Offline Helm pre-render (remaining controllers and all 7 Longhorn hops)

Run this in Wave 0 before starting Wave 1 to verify post-Phase-6 `headlamp` (`0.46.0`), TLS/SSA controllers, and all 7 Longhorn hops before committing to Wave 4A:

```bash
helm repo add headlamp https://kubernetes-sigs.github.io/headlamp/
helm repo add metallb https://metallb.github.io/metallb
helm repo add hashicorp https://helm.releases.hashicorp.com
helm repo add longhorn https://charts.longhorn.io
helm repo update

# Post-Phase-6 Headlamp verification (releaseName: headlamp)
helm template headlamp headlamp/headlamp --version 0.46.0 -n kube-system \
  -f infrastructure/controllers/headlamp/values.yaml > /dev/null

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

Inspect rendered container lists across all 7 Longhorn hops and inspect all `NetworkPolicy` objects in `/tmp/longhorn-1.13.0.yaml` before starting Wave 4A:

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

- **Step 6 (`vault-secrets-operator` `2.0.0`, post-patch):** `Deployment/vault-secrets-operator-controller-manager: containers=['manager']` with zero duplicate `https` port warnings.
- **Step 7 (`metallb` `0.16.2`, post-patch):** `DaemonSet/metallb-speaker: containers=['speaker']` and zero `DaemonSet/metallb-frr-k8s` objects.
- **Steps 8–14 (`longhorn`):** Zero unexpected duplicate sidecar containers and zero CRD or webhook dry-run errors.

## 3. Post-step runtime verification probes

### 3.1 Argo CD, cluster health, and PVC bindings (`home` + `vault`)

```bash
argocd app list
kubectl get nodes -o wide
kubectl get pods -A | grep -Ev 'Running|Completed' || true
kubectl get cert -A -o wide
kubectl get vaultstaticsecret -A -o wide
kubectl get volumes.longhorn.io -n longhorn-system -o custom-columns=NAME:.metadata.name,STATE:.status.state,ROBUSTNESS:.status.robustness,REPLICAS:.spec.numberOfReplicas,ENGINE:.status.currentImage
kubectl get engineimage -n longhorn-system -o custom-columns=NAME:.metadata.name,IMAGE:.spec.image,STATE:.status.state,INCOMPATIBLE:.status.incompatible,CLI_API:.status.cliAPIVersion,CLI_MIN:.status.cliAPIMinVersion
kubectl get pvc -n vault -o custom-columns=PVC:.metadata.name,PV:.spec.volumeName,SIZE:.spec.resources.requests.storage
```

Pass criteria:

- All **3 of 3** k3s nodes report `Ready`.
- All **22 of 22** Argo CD `Application`s (`root-app` plus 21 `ApplicationSet` applications) report `Synced`, `Healthy`, and `<none>` conditions.
- All `Certificate` resources report `READY=True`; all 4 `VaultStaticSecret` resources report `HEALTHY=True` and `READY=True`.
- All 9 Longhorn volumes report `attached`, `healthy`, and `REPLICAS >= 2`; zero `EngineImage` objects in active use are `incompatible: true`.
- All 3 `vault` PVCs (`data-vault-0..2`) match Wave 0 `${BACKUP_DIR}/pvc-baseline-vault.txt`.

### 3.2 `trust-manager` webhook CA check (Step 5) and Argo CD Helm 4 check (Steps 15–16)

```bash
# Step 5: trust-manager v0.25+ TLS Secret CA bundle injection
kubectl get validatingwebhookconfiguration trust-manager \
  -o jsonpath='{range .webhooks[*]}{.name}: caBundle_len={.clientConfig.caBundle}{"\n"}{end}' | awk '{ print $1, "populated=" (length($2) > 20) }'
kubectl get bundles.trust.cert-manager.io -A || true

# Steps 15-16: Argo CD server.insecure, FND-016 override, and Helm 4 diffs
kubectl get cm argocd-cmd-params-cm -n argocd -o jsonpath='server.insecure={.data.server\.insecure}{"\n"}'
kubectl get cm argocd-cm -n argocd -o yaml | grep -A 5 'resource.exclusions'
for app in pihole-1 pihole-2 headlamp cert-manager trust-manager vault-secrets-operator metallb longhorn; do
  echo "=== argocd app diff ${app} ==="
  argocd app diff "${app}" || true
done
```

### 3.3 Dual Pi-hole DNS probes (Steps 7, 14, 17–22, and final verification)

```bash
for vip in 192.168.1.54 192.168.1.53; do
  echo "=== DNS probe ${vip} ==="
  dig +short "@${vip}" argocd.teegeedoubleyou.work | grep -qx "192.168.1.20"
  dig +tcp +short "@${vip}" argocd.teegeedoubleyou.work | grep -qx "192.168.1.20"
  dig +short "@${vip}" cloudflare.com | grep -Eq '^[0-9]+\.'
  dig +tcp +short "@${vip}" cloudflare.com | grep -Eq '^[0-9]+\.'
done
```

### 3.4 All 16 HTTPS endpoint probes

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

### 3.5 Vault HA quorum, `cloudflare-kubernetes-gateway`, and k3s / Traefik `v40.x` probes (Wave 6A and Wave 6B)

Run after each node uncordon and after Steps 19 and 22:

```bash
# 1. Verify node version, Ready state, and Pi-hole distribution
kubectl get nodes -o custom-columns=NAME:.metadata.name,STATUS:.status.conditions[-1].type,VERSION:.status.nodeInfo.kubeletVersion,RUNTIME:.status.nodeInfo.containerRuntimeVersion
kubectl get pods -n home -l 'app in (pihole-1,pihole-2)' -o wide

# 2. Verify Klipper servicelb stayed disabled (must return empty)
if kubectl get pods -n kube-system | grep -E 'svclb|klipper'; then
  echo "FAIL: Klipper servicelb pods detected; --disable=servicelb was lost!" >&2
  exit 1
fi

# 3. Verify bundled Traefik HelmChart, VIP 192.168.1.20, and image
kubectl get helmchart,helmchartconfig -n kube-system
kubectl get svc traefik -n kube-system -o wide
kubectl get pods -n kube-system -l app.kubernetes.io/name=traefik \
  -o jsonpath='{range .items[*]}{.metadata.name}: {.status.phase} ({.spec.containers[0].image}){"\n"}{end}'

# 4. Verify Vault HA quorum and out-of-band cloudflare-kubernetes-gateway
for pod in vault-0 vault-1 vault-2; do
  echo "=== ${pod} ==="
  kubectl exec -n vault "${pod}" -- vault status | grep -E 'Initialized|Sealed|HA Mode'
done
kubectl exec -n vault vault-0 -- vault operator raft list-peers
kubectl get pods -n cloudflare-gateway -o wide

# 5. Verify scrypted rescheduled cleanly on zack-node-01 (Steps 19 and 22)
kubectl get pods -n home -l app.kubernetes.io/name=scrypted -o wide
```

## 4. Findings log secret-hygiene scan

Run before committing any edits to [findings-log.md](./findings-log.md) (must return zero matches):

```bash
grep -rnE '(BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY|hvs\.[A-Za-z0-9_-]{10,}|AKIA[0-9A-Z]{16}|[A-Za-z0-9+/]{40,}={1,2})' \
  specs/package_upgrade/findings-log.md || echo "OK: secret hygiene scan clean"
```
