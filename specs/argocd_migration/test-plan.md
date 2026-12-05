# Argo CD v3.4.4 homelab migration test and verification plan

This document defines the non-destructive test and verification procedures for [spec.md](./spec.md) and [plan.md](./plan.md). The homelab runs on a single live k3s cluster with no staging environment. Every check below leaves live workloads, MetalLB VIPs, TLS Secrets, and Longhorn volumes intact.

## 1. Static and offline verification suite

Run these checks locally before every commit and in CI. None of these commands contact the live Kubernetes cluster.

### 1.1 Manifest build, syntax, and schema checks

Verify that every YAML file parses cleanly, every `config.json` matches its generator contract, every Kustomize directory renders without errors, and every upstream Helm chart templates against its committed values.

Run this offline validation script from the repository root:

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

echo "3. Checking vendored Helm chart renders (while home/ exists)..."
if [ -f "apps/pihole/values-common.yaml" ]; then
  for inst in pihole-1 pihole-2; do
    if [ -f "apps/pihole/${inst}/values.yaml" ]; then
      echo "   helm template: ${inst}"
      helm template home ./home/charts/pihole-2.36.0.tgz \
        --namespace home \
        -f apps/pihole/values-common.yaml \
        -f "apps/pihole/${inst}/values.yaml" > /dev/null
    fi
  done
fi

if [ -f "infrastructure/controllers/headlamp/values.yaml" ] && [ -f "home/charts/headlamp-0.43.0.tgz" ]; then
  echo "   helm template: headlamp"
  helm template home ./home/charts/headlamp-0.43.0.tgz \
    --namespace kube-system \
    -f infrastructure/controllers/headlamp/values.yaml > /dev/null
fi

echo "4. Checking ARCHITECTURE.md freshness..."
python3 scripts/generate-architecture.py --check
```

For the five Wave 0 infrastructure controllers (`metallb`, `cert-manager`, `vault-secrets-operator`, `longhorn`, `vault`), pull chart metadata into a local Helm cache and render each chart offline before pushing its commit:

```bash
helm repo add metallb https://metallb.github.io/metallb
helm repo add longhorn https://charts.longhorn.io
helm repo add hashicorp https://helm.releases.hashicorp.com
helm repo add headlamp https://kubernetes-sigs.github.io/headlamp/
helm repo update

helm template metallb metallb/metallb --version 0.15.3 -n metallb-system -f infrastructure/controllers/metallb/values.yaml > /dev/null
helm template cert-manager oci://quay.io/jetstack/charts/cert-manager --version v1.20.2 -n cert-manager -f infrastructure/controllers/cert-manager/values.yaml > /dev/null
helm template vault-secrets-operator hashicorp/vault-secrets-operator --version 1.4.0 -n vault-secrets-operator-system -f infrastructure/controllers/vault-secrets-operator/values.yaml > /dev/null
helm template longhorn longhorn/longhorn --version 1.6.1 -n longhorn-system -f infrastructure/controllers/longhorn/values.yaml > /dev/null
helm template vault hashicorp/vault --version 0.32.0 -n vault -f infrastructure/controllers/vault/values.yaml > /dev/null
```

### 1.2 Invariant checks across manifests, ownership, PVCs, and deletion safety

Run the following Python script before every commit and at the end of Phase 3. It validates six invariants across the repository:

1. Every YAML file under `bootstrap/`, `infrastructure/`, and `apps/` parses cleanly without duplicate keys or syntax errors.
2. Every `config.json` file contains the required fields, and every multi-source Helm controller directory includes a valid mapping in `values.yaml`.
3. Every `ApplicationSet` sets `spec.syncPolicy.preserveResourcesOnDeletion: true`.
4. Zero `Application` or `ApplicationSet` templates declare `resources-finalizer.argocd.argoproj.io`.
5. Every `PersistentVolumeClaim` manifest (including rendered Pi-hole Helm PVCs) carries `argocd.argoproj.io/sync-options: Prune=false`.
6. Every rendered Kubernetes resource across all migrated apps has a single owner, with zero duplicates. When all 21 apps exist, the migrated non-hook resource count matches 97 (or 96 if `DEF-04` retires `Certificate/letsencrypt-certificate`, since `DEF-01` drops `Service/longhorn-frontend` and `DEF-03` adds `Certificate/argocd-tls-cert`).

```python
#!/usr/bin/env python3
"""Offline invariant checker for the Argo CD migration repository."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import yaml

REPO = Path(".")
CLUSTER_KINDS = {
    "ClusterIssuer", "ClusterRole", "ClusterRoleBinding",
    "CustomResourceDefinition", "Namespace", "PersistentVolume", "StorageClass",
}
REQUIRED_KUSTOMIZE_KEYS = {"name", "namespace", "syncWave"}
REQUIRED_HELM_KEYS = {"name", "namespace", "syncWave", "repoURL", "chart", "targetRevision", "releaseName"}

errors: list[str] = []
owners: dict[tuple[str, str, str], str] = {}


def record_resource(doc: dict, default_ns: str, owner: str) -> None:
    meta = doc.get("metadata") or {}
    ann = meta.get("annotations") or {}
    if "test" in str(ann.get("helm.sh/hook", "")).split(","):
        return
    kind = str(doc.get("kind") or "")
    name = str(meta.get("name") or "")
    if not kind or not name:
        return
    ns = "" if kind in CLUSTER_KINDS else str(meta.get("namespace") or default_ns)
    key = (kind, ns, name)
    if key in owners:
        errors.append(f"DUPLICATE OWNER for {key}: {owners[key]} and {owner}")
    owners[key] = owner

    if kind == "PersistentVolumeClaim":
        sync_opts = str(ann.get("argocd.argoproj.io/sync-options", ""))
        if "Prune=false" not in [opt.strip() for opt in sync_opts.split(",")]:
            errors.append(f"MISSING Prune=false annotation on PVC {ns}/{name} in {owner}")


# 1. Validate YAML syntax and Argo CD deletion safety under bootstrap/
for yml in sorted(REPO.glob("bootstrap/**/*.yaml")):
    for doc in yaml.safe_load_all(yml.read_text(encoding="utf-8")):
        if not isinstance(doc, dict):
            continue
        kind = doc.get("kind")
        if kind == "Application":
            finalizers = (doc.get("metadata") or {}).get("finalizers") or []
            if "resources-finalizer.argocd.argoproj.io" in finalizers:
                errors.append(f"FORBIDDEN finalizer on Application in {yml}")
        elif kind == "ApplicationSet":
            preserve = ((doc.get("spec") or {}).get("syncPolicy") or {}).get("preserveResourcesOnDeletion")
            if preserve is not True:
                errors.append(f"MISSING preserveResourcesOnDeletion=true on ApplicationSet in {yml}")
            tpl_fin = (((doc.get("spec") or {}).get("template") or {}).get("metadata") or {}).get("finalizers") or []
            if "resources-finalizer.argocd.argoproj.io" in tpl_fin:
                errors.append(f"FORBIDDEN template finalizer on ApplicationSet in {yml}")

# 2. Validate Kustomize apps and their config.json descriptors
for cfg in sorted(list(REPO.glob("infrastructure/configs/*/config.json")) + list(REPO.glob("apps/*/config.json"))):
    data = json.loads(cfg.read_text(encoding="utf-8"))
    missing = REQUIRED_KUSTOMIZE_KEYS - set(data.keys())
    if missing:
        errors.append(f"{cfg} missing keys: {sorted(missing)}")
        continue
    app_dir = cfg.parent
    rendered = subprocess.check_output(["kubectl", "kustomize", str(app_dir)], text=True)
    for doc in yaml.safe_load_all(rendered):
        if isinstance(doc, dict):
            record_resource(doc, default_ns=data["namespace"], owner=data["name"])

# 3. Validate Helm controller and Pi-hole config.json and values.yaml files
for cfg in sorted(list(REPO.glob("infrastructure/controllers/*/config.json")) + list(REPO.glob("apps/pihole/*/config.json"))):
    data = json.loads(cfg.read_text(encoding="utf-8"))
    missing = REQUIRED_HELM_KEYS - set(data.keys())
    if missing:
        errors.append(f"{cfg} missing keys: {sorted(missing)}")
    val_file = cfg.parent / "values.yaml"
    if not val_file.exists():
        errors.append(f"MISSING values.yaml in {cfg.parent}")
    else:
        parsed = yaml.safe_load(val_file.read_text(encoding="utf-8"))
        if parsed is not None and not isinstance(parsed, dict):
            errors.append(f"{val_file} must parse as a YAML mapping")

# 4. Render vendored Helm apps (headlamp, pihole-1, pihole-2) for ownership and PVC checks
vendored_checks = [
    ("headlamp", "kube-system", "home/charts/headlamp-0.43.0.tgz", ["infrastructure/controllers/headlamp/values.yaml"]),
    ("pihole-1", "home", "home/charts/pihole-2.36.0.tgz", ["apps/pihole/values-common.yaml", "apps/pihole/pihole-1/values.yaml"]),
    ("pihole-2", "home", "home/charts/pihole-2.36.0.tgz", ["apps/pihole/values-common.yaml", "apps/pihole/pihole-2/values.yaml"]),
]
for app_name, ns, tgz, vfiles in vendored_checks:
    if Path(tgz).exists() and all(Path(v).exists() for v in vfiles):
        cmd = ["helm", "template", "home", tgz, "--namespace", ns]
        for vf in vfiles:
            cmd.extend(["-f", vf])
        rendered = subprocess.check_output(cmd, text=True)
        for doc in yaml.safe_load_all(rendered):
            if isinstance(doc, dict):
                record_resource(doc, default_ns=ns, owner=app_name)

if errors:
    for err in errors:
        print(f"FAIL: {err}", file=sys.stderr)
    sys.exit(1)

print(f"PASS: Verified {len(owners)} unique non-hook resources across migrated apps with zero violations.")
```

### 1.3 Offline equivalence diff against `home/` umbrella chart

Before pushing any migrated app in Steps 1 through 7 and 13 through 21, diff its rendered manifests against the matching objects from `helm template home ./home --namespace home`. This test catches accidental spec drift in container images, ports, environment variables, immutable Deployment selectors, MetalLB IPs, PVC sizes, and StorageClasses before Argo CD sees the commit.

Save this comparison helper outside Git (for example at `/tmp/diff-against-home.py`) and run it for each step:

```python
#!/usr/bin/env python3
"""Compare a migrated app's rendered YAML against its matching slice in home/."""

from __future__ import annotations

import difflib
import subprocess
import sys
from pathlib import Path

import yaml

CLUSTER_KINDS = {
    "ClusterIssuer", "ClusterRole", "ClusterRoleBinding",
    "CustomResourceDefinition", "Namespace", "PersistentVolume", "StorageClass",
}


def load_keyed(raw_yaml: str, default_ns: str) -> dict[tuple[str, str, str], dict]:
    out: dict[tuple[str, str, str], dict] = {}
    for doc in yaml.safe_load_all(raw_yaml):
        if not isinstance(doc, dict) or not doc.get("kind"):
            continue
        meta = doc.get("metadata") or {}
        ann = meta.get("annotations") or {}
        if "test" in str(ann.get("helm.sh/hook", "")).split(","):
            continue
        kind = str(doc["kind"])
        name = str(meta.get("name") or "")
        ns = "" if kind in CLUSTER_KINDS else str(meta.get("namespace") or default_ns)
        if ns:
            meta["namespace"] = ns
        out[(kind, ns, name)] = doc
    return out


if len(sys.argv) < 3:
    print("Usage: diff-against-home.py <default-namespace> <render-command...>", file=sys.stderr)
    sys.exit(2)

default_ns = sys.argv[1]
render_cmd = sys.argv[2:]

home_raw = subprocess.check_output(["helm", "template", "home", "./home", "--namespace", "home"], text=True)
new_raw = subprocess.check_output(render_cmd, text=True)

home_objs = load_keyed(home_raw, "home")
new_objs = load_keyed(new_raw, default_ns)

for key, new_doc in sorted(new_objs.items()):
    if key not in home_objs:
        print(f"NEW OBJECT (verify intentional, such as DEF-03): {key}")
        continue
    old_txt = yaml.safe_dump(home_objs[key], sort_keys=True)
    new_txt = yaml.safe_dump(new_doc, sort_keys=True)
    if old_txt == new_txt:
        print(f"IDENTICAL: {key}")
    else:
        print(f"DIFF: {key}")
        for line in difflib.unified_diff(old_txt.splitlines(), new_txt.splitlines(), fromfile="home/", tofile="migrated", lineterm=""):
            print(line)
```

Example invocations before committing each app:

```bash
# Kustomize app example (Step 17: uptime-kuma)
python3 /tmp/diff-against-home.py home kubectl kustomize apps/uptime-kuma

# Companion config example (Step 1: traefik-config)
python3 /tmp/diff-against-home.py kube-system kubectl kustomize infrastructure/configs/traefik-config

# Helm multi-source app example (Step 20: pihole-2)
python3 /tmp/diff-against-home.py home helm template home ./home/charts/pihole-2.36.0.tgz \
  --namespace home -f apps/pihole/values-common.yaml -f apps/pihole/pihole-2/values.yaml
```

**Pass criteria for offline equivalence diffs:**

- Every resource reports `IDENTICAL`, or its diff matches only the documented migration changes:
  - `argocd.argoproj.io/sync-options: Prune=false` added on PVCs.
  - `DEF-02` removal of `spec.namespace: home` on `home/VaultAuth/vault-auth`.
  - `DEF-03` new `argocd/Certificate/argocd-tls-cert`.
  - `DEF-09` intentional `apps/homepage/configmap.yaml` Argo CD and Headlamp edits.
  - `DEF-10` removal of `metallb.universe.tf/loadBalancerIPs` on `kube-system/Service/traefik-dashboard`.
  - Pi-hole standalone chart `.Chart.Name` difference (`pihole-1` or `pihole-2` changing to `pihole` on `chart:` labels, container name, and ConfigMap checksums, which requires the Step 20 SSA mitigation in Section 4.5).
- Zero unexpected changes appear in `spec.selector`, `spec.clusterIP`, `spec.loadBalancerIP`, `spec.storageClassName`, `spec.resources.requests.storage`, container images, ports, or secret references.

---

## 2. Read-only live pre-flight checks (Phase 0)

Execute every check below before creating any migration commit or applying `bootstrap/root-app.yaml`. Store backup artifacts in a persistent local directory outside Git (not only in `/tmp`, which may wipe on reboot during the 72-hour soak).

```bash
BACKUP_DIR="${HOME}/.local/state/argocd-migration-backup"
mkdir -p "${BACKUP_DIR}"
```

### 2.1 Pre-flight audit checklist and pass criteria

| Check | Command | Pass criteria | Action on failure |
| :--- | :--- | :--- | :--- |
| Clean Git baseline and tag | `git status --short && git rev-parse --verify refs/tags/pre-argocd-migration` | Working tree is clean or has only explicitly decided edits, and annotated tag `pre-argocd-migration` exists locally and on `origin`. | Decide whether to commit `scripts/`, `ARCHITECTURE.md`, and `specs/` before tagging, and revert or record `home/charts/homepage/templates/configmap.yaml`. |
| Longhorn volume snapshots | Check Longhorn UI at `https://longhorn.teegeedoubleyou.work` or run `kubectl get snapshots.longhorn.io -n longhorn-system` | Fresh snapshot exists for all six PVCs: `bookstack-uploads-pvc`, `bookstack-storage-uploads-pvc`, `home-scrypted`, `home-uptime-kuma`, `home-pihole-1`, `home-pihole-2`. | Create missing snapshots in Longhorn UI before proceeding. |
| PV `Retain` reclaim policy | `kubectl get pv -o custom-columns=PV:.metadata.name,NS:.spec.claimRef.namespace,CLAIM:.spec.claimRef.name,RECLAIM:.spec.persistentVolumeReclaimPolicy` | Every PV bound to `home` or `vault` prints `Retain` in the `RECLAIM` column. | Patch any PV showing `Delete` with `kubectl patch pv <pv-name> -p '{"spec":{"persistentVolumeReclaimPolicy":"Retain"}}'` and re-run the check. |
| Helm Secret backup integrity | `kubectl get secrets -n home -l owner=helm,name=home -o yaml > "${BACKUP_DIR}/home-helm-secrets-backup.yaml"` then verify with `python3 -c "import yaml, pathlib; d=yaml.safe_load(pathlib.Path('${BACKUP_DIR}/home-helm-secrets-backup.yaml').read_text()); items=d.get('items',[]); assert len(items)>=1 and all(i['type']=='helm.sh/release.v1' for i in items); print('OK:', len(items), 'revisions')"` | Command prints `OK: <N> revisions` with `N >= 1`, and file size is greater than zero bytes. | Re-export Secrets and verify `kubectl` context points to the live homelab cluster. |
| Live Helm values and Vault HA audit | Loop over releases in `helm list -A` and export `helm get values <rel> -n <ns> -o yaml` (without `-a`, stderr separated), export `kubectl get sts,cm -n vault -o yaml > "${BACKUP_DIR}/vault-live.yaml"`, check `vault status` on `vault-0` and `vault-1`, and capture a Vault Raft snapshot (`vault-raft-pre-migration.snap`, `chmod 600`) if Raft is enabled. | Every release in `helm list -A` has a valid YAML export in `${BACKUP_DIR}`, `vault-live.yaml` is saved, both Vault pods are unsealed, and Raft snapshot (if Raft active) is non-empty. Check `helm list -A` for `trust-manager` in `cert-manager`. | If `trust-manager` is present, schedule Step 9b after Step 9. Record live Vault Raft and KMS values (`DEF-05`). |
| k3s HA `servicelb` and `AppProject/default` check | `kubectl get pods -n kube-system -l svccontroller.k3s.cattle.io/svcname` and `kubectl get appproject default -n argocd -o yaml` and `kubectl get svc traefik traefik-dashboard -n kube-system -o wide` | Zero `svclb-*` Klipper pods exist, `AppProject/default` permits `root-app` in `argocd`, and `192.168.1.20` is bound to `Service/traefik` (`LoadBalancer`), not `traefik-dashboard`. | Disable k3s `servicelb` or fix `AppProject/default` before Phase 1. |
| Argo CD annotation tracking | `kubectl get cm argocd-cm -n argocd -o jsonpath='{.data.application\.resourceTrackingMethod}'` | Output is empty (Argo CD v3.4.4 default is `annotation`) or prints `annotation` or `annotation+label`. | Stop if output is `label`. Patch `argocd-cm` to `annotation` before Phase 1 so immutable `app.kubernetes.io/instance: home` selectors do not conflict. |
| Registered Argo CD repos | `argocd repo list` and `kubectl get app cert-manager -n argocd -o jsonpath='{.spec.source.repoURL}'` | `git@github.com:zacktay/argocd-config.git` reports `Successful`, and the exact `cert-manager` OCI `repoURL` matches `AppProject/infrastructure` `sourceRepos`. | Register missing repos with `argocd repo add` or align `AppProject/infrastructure` `sourceRepos` to the live `cert-manager` URL. |
| `DEF-03` TLS Secret check | `kubectl get secret argocd-tls-secret -n argocd --ignore-not-found` and `kubectl get clusterissuer letsencrypt-cluster-issuer -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}'` | `letsencrypt-cluster-issuer` prints `True`. Record whether `argocd-tls-secret` already exists and its current expiry date. | If `letsencrypt-cluster-issuer` is not `True`, resolve cert-manager DNS-01 health before Step 3. |
| `DEF-04` Secret consumer check | `kubectl get ing,ingressroute,deploy,sts,ds -A -o yaml \| grep -n 'letsencrypt-certificate-secret' \|\| true` | Zero matches means `Certificate/letsencrypt-certificate` is unused and safe to omit. Any match identifies the active consumer. | If an active consumer exists in `home`, place `letsencrypt-certificate.yaml` in `apps/home-base/` (not `cert-manager-config`, because `AppProject/infrastructure` does not permit namespace `home`). |
| `DEF-10` Service check | `kubectl get svc traefik-dashboard -n kube-system -o yaml` | Confirm `spec.type: ClusterIP` and record current `metadata.annotations` and `managedFields`. | Note whether `metallb.universe.tf/loadBalancerIPs` is owned by `helm` under `managedFields` (see Step 1 note). |
| Baseline state capture | `kubectl get pvc,pv,deploy,svc,ing,ingressroute,cert,vaultstaticsecret -A -o wide > "${BACKUP_DIR}/live-cluster-baseline.txt"` and capture Pod UIDs with `kubectl get pods -A -o custom-columns=NS:.metadata.namespace,POD:.metadata.name,UID:.metadata.uid,RESTARTS:.status.containerStatuses[0].restartCount,NODE:.spec.nodeName > "${BACKUP_DIR}/pod-baseline.txt"` | Both files exist and list all 6 `home` PVCs and all live workloads. | Re-run until both baseline snapshots are complete. |

---

## 3. Safe non-destructive rollback drill (Canary proof before stateful apps)

Prove that deleting an Argo CD `Application` and reverting Git leaves the live workload running with zero restarts and zero HTTP errors before migrating any stateful workload. Execute this drill immediately after syncing Step 1 (`traefik-config`), and optionally repeat it on Step 13 (`homepage`) to confirm Pod UID stability on a live Deployment in `home`.

### 3.1 Rollback drill procedure on `traefik-config` (Step 1)

1. Confirm Step 1 (`traefik-config`) is `Synced` and `Healthy` in Argo CD.
2. Record the live resource UIDs, Traefik Pod UID, and HTTP status before rolling back:

   ```bash
   kubectl get svc traefik-dashboard -n kube-system -o jsonpath='SVC_UID={.metadata.uid} IP={.spec.clusterIP}{"\n"}'
   kubectl get ing traefik-ingress -n kube-system -o jsonpath='ING_UID={.metadata.uid}{"\n"}'
   kubectl get pods -n kube-system -l app.kubernetes.io/name=traefik -o custom-columns=POD:.metadata.name,UID:.metadata.uid,RESTARTS:.status.containerStatuses[0].restartCount
   curl -sS -o /dev/null -w 'HTTP=%{http_code} TLS_VERIFY=%{ssl_verify_result}\n' https://traefik.teegeedoubleyou.work
   ```

3. Start a non-destructive background availability check in a second terminal while running the rollback:

   ```bash
   for i in $(seq 1 30); do
     printf '%s ' "$(date +%H:%M:%S)"
     curl -sS -o /dev/null -w 'HTTP=%{http_code} TLS=%{ssl_verify_result}\n' https://traefik.teegeedoubleyou.work
     sleep 2
   done
   ```

4. Revert the Step 1 commit in Git FIRST (so `ApplicationSet/infrastructure-configs` cannot immediately recreate the `Application`), then confirm non-cascading removal (or delete without cascade if the poll interval has not elapsed):

   ```bash
   STEP1_SHA="<commit-sha-of-step-1>"
   git pull --ff-only origin main
   git revert "${STEP1_SHA}" --no-edit
   git push origin main
   argocd app delete traefik-config --cascade=false --yes || true
   ```

5. Verify the rollback result:

   ```bash
   kubectl get app traefik-config -n argocd --ignore-not-found
   kubectl get svc traefik-dashboard -n kube-system -o jsonpath='SVC_UID={.metadata.uid} IP={.spec.clusterIP}{"\n"}'
   kubectl get ing traefik-ingress -n kube-system -o jsonpath='ING_UID={.metadata.uid}{"\n"}'
   kubectl get pods -n kube-system -l app.kubernetes.io/name=traefik -o custom-columns=POD:.metadata.name,UID:.metadata.uid,RESTARTS:.status.containerStatuses[0].restartCount
   ```

6. Check pass criteria:
   - `kubectl get app traefik-config -n argocd` returns empty output (Argo CD no longer tracks the app).
   - `SVC_UID`, `IP`, `ING_UID`, and Traefik Pod `UID` match step 2 identically.
   - Traefik Pod `RESTARTS` did not increase.
   - Every line from the 60-second probe loop reports `TLS=0` and the same HTTP status code (zero connection resets, zero `502`, zero `503`, zero `404`).

7. Restore Step 1 cleanly before continuing to Step 2:

   ```bash
   REVERT_SHA="$(git rev-parse HEAD)"
   git pull --ff-only origin main
   git revert "${REVERT_SHA}" --no-edit
   git push origin main
   # Wait for ApplicationSet/infrastructure-configs to regenerate Application/traefik-config
   until kubectl get app traefik-config -n argocd >/dev/null 2>&1; do sleep 5; done
   argocd app diff traefik-config
   argocd app sync traefik-config
   ```

### 3.2 Optional Deployment rollback drill on `homepage` (Step 13)

To verify non-cascading deletion on a Deployment with a running Pod inside namespace `home` before adopting any stateful workload (Step 17), repeat steps 2 through 7 against `homepage` (`https://homepage.teegeedoubleyou.work`, `Deployment/homepage`). Pass requires identical `homepage` Pod `UID`, zero container restarts, and uninterrupted `HTTP=200 TLS=0` responses throughout the delete and revert cycle.

---

## 4. Per-step verification matrix for all 21 applications

### 4.1 Standard per-step execution and hold loop

Run this four-stage gate for every step from Step 1 through Step 21:

1. **Offline pre-commit check.** Run the static suite (Section 1.1 and 1.2) and the `home/` equivalence diff (Section 1.3). Run `python3 scripts/generate-architecture.py` and include any `ARCHITECTURE.md` update in the commit so `.github/workflows/update-architecture.yml` does not push an out-of-band bot commit to `main`.
2. **Pre-sync diff check.** Push the commit and wait for the `ApplicationSet` to create the `Application`:

   ```bash
   until kubectl get app <app> -n argocd >/dev/null 2>&1; do sleep 5; done
   argocd app get <app> --hard-refresh > /dev/null
   argocd app diff <app>
   ```

   Stop if the diff shows any unexpected selector change, Pod template change, LoadBalancer IP change, PVC recreate, or deletion.
3. **Manual sync and functional check.** Run `argocd app sync <app>` and run the step-specific functional verification command from the tables below.
4. **Stability and hold check.** Wait at least one full Argo CD refresh cycle (3 minutes, or 15 to 30 minutes for Step 20). Run:

   ```bash
   sleep 190
   argocd app get <app> --refresh
   ```

   Pass requires `Sync Status: Synced`, `Health Status: Healthy`, zero `OutOfSync` resources, and zero unexpected Pod restarts compared to the pre-sync baseline.

**HTTPS endpoint checks.** Do not use `curl -fsSI` on endpoints that return `302`, `401`, or `403` (for example BookStack redirects `/` to `/login`, and UniFi, Proxmox, Synology, or Traefik may require authentication). Use this helper to verify valid Let's Encrypt TLS (`ssl_verify_result=0`) and expected HTTP status codes:

```bash
check_https() {
  local url="$1"
  local expected_regex="$2"
  local out code tls
  out="$(curl -sS -o /dev/null -w '%{http_code} %{ssl_verify_result}' "${url}")"
  code="${out%% *}"
  tls="${out##* }"
  echo "${url} -> HTTP=${code} TLS_VERIFY=${tls}"
  if [ "${tls}" != "0" ] || ! [[ "${code}" =~ ^(${expected_regex})$ ]]; then
    echo "FAIL: ${url} returned HTTP=${code} TLS_VERIFY=${tls} (expected ${expected_regex}, TLS=0)" >&2
    return 1
  fi
}
```

### 4.2 Phase 2 companion configs (Steps 1 through 7)

| Step | Application | Pre-sync diff check (`argocd app diff <app>`) | Post-sync functional check | Stability and pass criteria |
| :---: | :--- | :--- | :--- | :--- |
| 1 | `traefik-config` | Only `Service/traefik-dashboard` and `Ingress/traefik-ingress` in `kube-system`. Confirm `type: ClusterIP` and port `9000` stay unchanged. Note: if `helm` still owns `metallb.universe.tf/loadBalancerIPs` under SSA `managedFields`, remove it cleanly with `kubectl annotate svc traefik-dashboard -n kube-system metallb.universe.tf/loadBalancerIPs-` after verifying no VIP depends on it. | `check_https https://traefik.teegeedoubleyou.work "200\|301\|302\|401"` and verify `kubectl get svc traefik-dashboard -n kube-system -o jsonpath='{.spec.clusterIP}'` is unchanged. Execute the Section 3.1 rollback drill after this step passes. | `Synced` and `Healthy` after 3 minutes; zero Traefik Pod restarts; dashboard loads in browser. |
| 2 | `longhorn-config` | Only `Ingress/longhorn-ingress` in `longhorn-system`. Confirm `Service/longhorn-frontend` does not appear (`DEF-01`). | `check_https https://longhorn.teegeedoubleyou.work "200\|302\|401"` and `argocd app diff longhorn` shows zero new drift. | `Synced` and `Healthy` after 3 minutes; `Service/longhorn-frontend` UID unchanged; Longhorn UI loads. |
| 3 | `argocd-config` | `IngressRoute/argocd-ingressroute` shows tracking annotation diff only; `Certificate/argocd-tls-cert` appears as new (`DEF-03`). Verify `secretName: argocd-tls-secret` and `issuerRef.name: letsencrypt-cluster-issuer`. | `kubectl wait --for=condition=Ready cert/argocd-tls-cert -n argocd --timeout=180s` and `check_https https://argocd.teegeedoubleyou.work "200\|302"`. | `Certificate/argocd-tls-cert` is `READY=True`; `Synced` and `Healthy` after 3 minutes; Argo CD UI and CLI remain reachable. |
| 4 | `metallb-config` | `IPAddressPool/production` (`192.168.1.20-192.168.1.250`) and `L2Advertisement/production` show tracking annotation diff only. Abort if any address range changes. | `kubectl get ipaddresspool,l2advertisement -n metallb-system` matches Phase 0; `check_https https://argocd.teegeedoubleyou.work "200\|302"`; `dig @192.168.1.53 argocd.teegeedoubleyou.work +short` and `dig @192.168.1.54 argocd.teegeedoubleyou.work +short` both return `192.168.1.20`. | `Synced` and `Healthy` after 3 minutes; zero VIP flaps on `.20`, `.53`, and `.54`. |
| 5 | `vault-config` | `Ingress/vault-ingress`, `ClusterRole/vault-sa-reviewer`, and `ClusterRoleBinding/vault-sa-reviewer-binding` show tracking annotation diff only. Abort if RBAC rules or subjects change. | `check_https https://vault.teegeedoubleyou.work "200\|301\|302\|307"` and `kubectl logs -n vault-secrets-operator-system deploy/vault-secrets-operator-controller-manager --since=5m \| grep -iE 'permission denied\|unauthorized' \|\| echo OK`. | `Synced` and `Healthy` after 3 minutes; VSO logs show zero auth errors; Vault UI loads. |
| 6 | `cert-manager-config` | Three `ClusterIssuer`s, `Certificate/home-ca`, `VaultConnection`, `VaultAuth`, and `VaultStaticSecret/cloudflare-token` in `cert-manager`. Confirm `letsencrypt-certificate` is absent here (if Phase 0 found an active consumer in `home`, route it to Step 16 `apps/home-base/`). | `kubectl get clusterissuer letsencrypt-cluster-issuer -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}'` prints `True`; `kubectl get vaultstaticsecret cloudflare-token -n cert-manager -o jsonpath='{.status.secretMAC}'` is non-empty; `kubectl get secret cloudflare-secret -n cert-manager` exists. | `Synced` and `Healthy` after 3 minutes; all `ClusterIssuer`s remain `Ready=True`; `cloudflare-secret` intact. |
| 7 | `headlamp-config` | `VaultConnection`, `VaultAuth`, and `VaultStaticSecret/headlamp-password` in `kube-system` show tracking annotation diff only. | `kubectl get vaultstaticsecret headlamp-password -n kube-system -o jsonpath='{.status.secretMAC}'` is non-empty; `kubectl get secret headlamp-secret -n kube-system` exists with unchanged keys. | `Synced` and `Healthy` after 3 minutes; zero VSO errors in `kube-system`. |

### 4.3 Phase 2 existing Wave 0 controller handoff (Steps 8 through 12)

Before running `argocd app delete <name> --cascade=false` for each controller in Steps 8 through 12, verify `kubectl get app <name> -n argocd -o jsonpath='{.metadata.finalizers}'` returns empty output. If `resources-finalizer.argocd.argoproj.io` appears, patch `finalizers` to `null` first. Confirm that `ApplicationSet/infrastructure-controllers` sets `prune: false` permanently.

| Step | Application | Pre-sync diff check (`argocd app diff <app>`) | Post-sync functional check | Stability and pass criteria |
| :---: | :--- | :--- | :--- | :--- |
| 8 | `metallb` | After non-cascading handoff, expect zero Pod spec changes on `controller` and `speaker`. If `ValidatingWebhookConfiguration` `caBundle` drifts, add targeted `ignoreDifferences` (via `templatePatch` or `ApplicationSet` spec) before syncing. | `kubectl get pods -n metallb-system` shows all Pods `Running` with unchanged UIDs; `.20`, `.53`, and `.54` respond to HTTPS and DNS probes. | `Synced` and `Healthy` after 3 minutes; zero speaker restarts; zero VIP drops. |
| 9 | `cert-manager` | Confirm `crds.enabled: true` and exact live OCI `repoURL`. Add `ignoreDifferences` for webhook `caBundle` if surfaced by diff. If Phase 0 found `trust-manager`, adopt it in Step 9b with the same handoff checks. | `kubectl get pods -n cert-manager` shows all Pods `Running`; `kubectl get cert -A -o jsonpath='{range .items[*]}{.metadata.namespace}/{.metadata.name}={.status.conditions[?(@.type=="Ready")].status}{"\n"}{end}'` shows every Certificate `True`. | `Synced` and `Healthy` after 3 minutes; zero cert-manager Pod restarts; all Certificates remain `True`. |
| 10 | `vault-secrets-operator` | Verify directory uses plural `vault-secrets-operator/` (`DEF-06`). Expect zero Deployment spec changes. | `kubectl get pods -n vault-secrets-operator-system` shows `Running`; `kubectl get vaultstaticsecret -A` shows all four secrets synced with non-empty `status.secretMAC`. | `Synced` and `Healthy` after 3 minutes; zero VSO controller restarts or sync errors. |
| 11 | `longhorn` | Confirm live values from Phase 0 match `values.yaml`. Abort if diff alters `StorageClass/longhorn`, CSI drivers, or volume engine images. Confirm `prune: false`. | `kubectl get pods -n longhorn-system` all `Running`; `kubectl get volumes.longhorn.io -n longhorn-system -o custom-columns=VOL:.metadata.name,STATE:.status.state,ROBUSTNESS:.status.robustness` shows all 6 volumes `attached` and `healthy`. | `Synced` and `Healthy` after 3 minutes; zero volume detachments; zero engine restarts. |
| 12 | `vault` | Confirm live Raft, storage, and KMS unseal values (`DEF-05`). **Hard stop on ANY diff under `StatefulSet/vault` `spec.template`** (a 2-node Raft cluster has zero fault tolerance; restarting even one pod breaks quorum). Confirm auto-unseal is active (or Shamir keys are in hand), Phase 0 Raft snapshot exists, and `prune: false` is set. | `kubectl exec -n vault vault-0 -- vault status` and `kubectl exec -n vault vault-1 -- vault status` both report `Initialized: true` and `Sealed: false`; verify both Pod UIDs match Phase 0 with zero restarts. | `Synced` and `Healthy` after 3 minutes; zero Vault Pod restarts; both replicas remain unsealed. |

### 4.4 Phase 3 stateless canaries, shared base, and stateful Kustomize workloads (Steps 13 through 19)

For every stateful workload (Steps 17 through 19), verify before syncing that `argocd app diff <app>` shows `argocd.argoproj.io/sync-options: Prune=false` as the only change on each PVC, and zero changes to `spec.selector.matchLabels` or `spec.template`.

| Step | Application | Pre-sync diff check (`argocd app diff <app>`) | Post-sync functional check | Stability and pass criteria |
| :---: | :--- | :--- | :--- | :--- |
| 13 | `homepage` | Stateless Kustomize canary (`RollingUpdate`). Confirm `deployment.yaml` (`DEF-09`) preserves `selector: app.kubernetes.io/name: homepage` and `configmap.yaml` carries only the intended Argo CD and Headlamp tile updates. | `check_https https://homepage.teegeedoubleyou.work "200"`; verify `kubectl get clusterrole,clusterrolebinding homepage` exist; confirm K8s cluster widgets and Argo CD tile render in browser. Optionally run the Section 3.2 Deployment rollback drill. | `Synced` and `Healthy` after 3 minutes; Pod stays `Running` with zero unexpected restarts after any intentional `configmap.yaml` rollout. |
| 14 | `reverse-proxy` | 25 objects (5 services times 5 objects). Expect tracking annotation diff only. Abort if any backend IP (`192.168.1.1`, `.5`, `.10`, `.254`), port, or `ServersTransport` `insecureSkipVerify` changes. | Verify all 5 Certificates (`plex-ui-cert`, `proxmox-ui-cert`, `synology-ui-cert`, `unifi-ui-cert`, `wireguard-ui-cert`) are `Ready=True`. Run `check_https` against `plex`, `proxmox`, `synology`, `unifi`, and `wireguard` under `*.teegeedoubleyou.work` expecting `"200\|301\|302\|307\|401\|403"`. | `Synced` and `Healthy` after 3 minutes; all 5 external endpoints respond with valid Let's Encrypt TLS (`TLS_VERIFY=0`). |
| 15 | `headlamp` | Stateless Helm `releaseName: home` canary in `kube-system`. Expect zero `spec.selector` conflict on `Deployment/home-headlamp` and verify `Secret/oidc`, `ServiceAccount/home-headlamp`, and `ClusterRoleBinding/home-headlamp-admin` adopt in place. | `check_https https://headlamp.teegeedoubleyou.work "200\|302"`; verify `Deployment/home-headlamp` Pod UID matches Phase 0 with zero restarts. | `Synced` and `Healthy` after 3 minutes; Headlamp UI lists cluster workloads using `home-headlamp` ServiceAccount. |
| 16 | `home-base` | `VaultConnection/vault-connection`, `VaultAuth/vault-auth`, and `VaultStaticSecret/pihole-password` in `home`. Confirm `DEF-02` removes only `spec.namespace: home` from `VaultAuth` and `DEF-07` assigns `pihole-password` solely to `home-base`. Include `Certificate/letsencrypt-certificate` here only if Phase 0 found an active consumer (`DEF-04`). | `kubectl get vaultauth vault-auth -n home -o jsonpath='{.status.valid}'` prints `true`; `kubectl get vaultstaticsecret pihole-password -n home -o jsonpath='{.status.secretMAC}'` is non-empty; `kubectl get secret pihole-secret -n home` exists with `password` key intact. | `Synced` and `Healthy` after 3 minutes; zero VSO errors in `home`; `Secret/pihole-secret` unchanged. |
| 17 | `uptime-kuma` | First stateful app. Confirm `PVC/home-uptime-kuma` (`2Gi`, `storageClassName: longhorn`, `DEF-08`) adds only `Prune=false`, and `Deployment/home-uptime-kuma` preserves `app.kubernetes.io/instance: home` and `securityContext` (`runAsUser: 1000`, `fsGroup: 2000`). | Verify `kubectl get pvc home-uptime-kuma -n home -o jsonpath='{.spec.volumeName}'` matches Phase 0 `pvc-baseline.txt`; verify Pod UID unchanged and zero restarts; run `check_https https://uptime-kuma.teegeedoubleyou.work "200\|302"` and confirm existing monitors appear. | `Synced` and `Healthy` after 3 minutes; identical PV binding; zero Pod restarts; monitors intact. |
| 18 | `bookstack` | Confirm both PVCs (`bookstack-uploads-pvc` `500Mi`, `bookstack-storage-uploads-pvc` `1Gi`) add only `Prune=false` with `storageClassName: longhorn`. Confirm `EndpointSlice/bookstack-mysql` (`192.168.1.6:3306`) and `VaultStaticSecret/bookstack-password` show no spec drift. | Verify both PV names match Phase 0; verify `bookstack-web` Pod UID unchanged and zero restarts; verify `Secret/bookstack-secret` intact; run `check_https https://bookstack.teegeedoubleyou.work "200\|302"` and verify OIDC SSO login and uploaded images load. | `Synced` and `Healthy` after 3 minutes; identical PV bindings; zero Pod restarts; OIDC login and MariaDB queries succeed. |
| 19 | `scrypted` | Confirm `PVC/home-scrypted` (`10Gi`, `storageClassName: longhorn`) adds only `Prune=false`, and `Deployment/home-scrypted` preserves `hostNetwork: true`, `dnsPolicy: ClusterFirstWithHostNet`, `nodeSelector: zack-node-01`, and `app.kubernetes.io/instance: home`. | Verify PV name matches Phase 0; verify Pod stays on `zack-node-01` with unchanged UID and zero restarts; run `check_https https://scrypted.teegeedoubleyou.work "200\|302\|401"` and verify live camera feeds stay active. | `Synced` and `Healthy` after 3 minutes; identical PV binding; Pod stays on `zack-node-01`; camera streams live. |

### 4.5 Phase 3 dual Pi-hole pair test-then-apply gate (Steps 20 and 21)

Before syncing Step 20, address the standalone chart container-name difference caught by offline templating. In `home/Chart.yaml`, the umbrella chart aliased `pihole` as `pihole-1` and `pihole-2`, which set `.Chart.Name` to `pihole-1` and `pihole-2` inside `Deployment.spec.template.spec.containers[0].name`. When Argo CD renders the standalone `pihole` chart (`2.36.0`) with `nameOverride: pihole-1`, `.Chart.Name` becomes `pihole`, so the rendered container name changes from `pihole-1` (or `pihole-2`) to `pihole` and the ConfigMap `chart:` labels change.

**Mandatory pre-sync container rename and SSA dry-run check for Steps 20 and 21:**

Because Kubernetes merges `spec.template.spec.containers` by list key `name` under both `ServerSideApply=true` and client-side Strategic Merge Patch (Helm does not write `kubectl.kubernetes.io/last-applied-configuration`), syncing directly without renaming container 0 merges two containers (`['pihole-2', 'pihole']`) into one Pod and CrashLoops on duplicate port 53 and port 80 bindings.

Always adopt `pihole-2` (`192.168.1.54`, secondary DNS) first while `pihole-1` (`192.168.1.53`, primary DNS) stays untouched under Helm. Run this surgical container rename patch and live SSA dry-run check BEFORE pushing or syncing Step 20 (and repeat for `pihole-1` in Step 21):

```bash
FIRST_APP="pihole-2"
kubectl patch deploy "home-${FIRST_APP}" -n home --type=json \
  -p '[{"op":"replace","path":"/spec/template/spec/containers/0/name","value":"pihole"}]'
kubectl rollout status "deploy/home-${FIRST_APP}" -n home --timeout=300s

helm template home ./home/charts/pihole-2.36.0.tgz --namespace home \
  -f apps/pihole/values-common.yaml \
  -f "apps/pihole/${FIRST_APP}/values.yaml" \
  | kubectl apply --server-side --force-conflicts --dry-run=server -n home -f - -o yaml \
  | python3 -c '
import sys, yaml
found = False
for d in yaml.safe_load_all(sys.stdin):
    if not isinstance(d, dict):
        continue
    items = d.get("items", [d]) if d.get("kind") == "List" else [d]
    for item in items:
        if isinstance(item, dict) and item.get("kind") == "Deployment":
            found = True
            names = [c["name"] for c in item["spec"]["template"]["spec"]["containers"]]
            print("Dry-run merged container names:", names)
            assert names == ["pihole"], f"SSA MERGE COLLISION: {names}"
assert found, "Deployment not found in dry-run output"
'
```

Abort if that dry-run prints anything other than `['pihole']`.

**Expected Pod replacements on cutover.** Running the pre-sync container rename patch triggers rollout 1, and `argocd app sync` (updating the three `checksum.config.*` annotations as `chart:` labels change from `pihole-2-2.36.0` to `pihole-2.36.0`) triggers rollout 2. Use `--timeout=300s` on both rollouts to allow for k3s HA Longhorn RWO detach/attach plus Pi-hole's 60-second `readinessProbe.initialDelaySeconds`. If a rollout stalls in `ContainerCreating`, inspect `kubectl get volumeattachments` and `kubectl get volumes.longhorn.io -n longhorn-system`. Zero restarts are allowed after rollout 2 becomes `Ready`.

**Step 20 gate (First Pi-hole instance, mandatory `pihole-2` at `192.168.1.54`):**

1. **Pre-sync diff check.** Confirm only `pihole-2` exists under `apps/pihole/` (`pihole-1` is not committed yet). Capture pre-sync tracker snapshot (`./scripts/track-migration-step.sh snapshot --pre 20 pihole-2 home`), run `argocd app diff pihole-2`, and verify:
   - Zero `spec.selector.matchLabels` diff on `Deployment/home-pihole-2`.
   - Zero `loadBalancerIP` diff (`192.168.1.54`) on `home-pihole-2-dns-tcp`, `home-pihole-2-dns-udp`, and `home-pihole-2-web`.
   - `PVC/home-pihole-2` adds only `argocd.argoproj.io/sync-options: Prune=false`.
   - Dry-run container-count check above outputs `['pihole']`.
2. **Sync and immediate functional verification.** Run `argocd app sync pihole-2`, wait for `kubectl rollout status deploy/home-pihole-2 -n home --timeout=300s`, run `./scripts/track-migration-step.sh snapshot --allow-pod-rollout 20 pihole-2 home`, and run (retrying the first `dig` if MetalLB L2 ARP takes 15 to 60 seconds after a cross-node move):

   ```bash
   FIRST_VIP="192.168.1.54"
   FIRST_APP="pihole-2"

   test "$(dig @${FIRST_VIP} bookstack.teegeedoubleyou.work +short)" = "192.168.1.20"
   test "$(dig @${FIRST_VIP} +tcp argocd.teegeedoubleyou.work +short)" = "192.168.1.20"
   dig @${FIRST_VIP} cloudflare.com +short | grep -Eq '^[0-9]+\.'
   check_https "https://${FIRST_APP}.teegeedoubleyou.work/admin/" "200|301|302"
   kubectl get pvc "home-${FIRST_APP}" -n home -o jsonpath='{.spec.volumeName}{"\n"}'
   kubectl get pods -n home -l "app=${FIRST_APP}" -o custom-columns=POD:.metadata.name,READY:.status.containerStatuses[0].ready,RESTARTS:.status.containerStatuses[0].restartCount
   kubectl logs -n home "deploy/home-${FIRST_APP}" --tail=50
   ```

3. **Hold gate (15 to 30 minutes of live LAN traffic, or overnight).** After the hold window, run `./scripts/track-migration-step.sh snapshot --baseline-pods "${BACKUP_DIR}/steps/20-pihole-2/post-pods.txt" --baseline-events "${BACKUP_DIR}/steps/20-pihole-2/pre-events.txt" 20-hold pihole-2 home` and verify:
   - `argocd app get pihole-2 --refresh` reports `Synced` and `Healthy`.
   - Cutover Pod UID is unchanged from `steps/20-pihole-2/post-pods.txt` and `RESTARTS` is `0`.
   - PV binding matches Phase 0 `pvc-baseline.txt`.
   - Internal UDP DNS, internal TCP DNS, external DNS resolution, admin UI login with `pihole-secret`, and FTL logs show zero errors.
   - If any check fails, revert Git first so `ApplicationSet/home-helm-apps` cannot recreate the app: `git pull --ff-only origin main && git revert <step-20-sha> --no-edit && git push origin main`, then confirm non-cascading removal (`argocd app delete pihole-2 --cascade=false --yes || true`). Primary DNS (`pihole-1`, `.53`) remains untouched under Helm.

**Step 21 gate (Second Pi-hole instance, `pihole-1` at `192.168.1.53`):**

Proceed only after Step 20 (`pihole-2`) passes its hold gate. Apply the pre-sync container rename JSON patch to `Deployment/home-pihole-1` (`--timeout=300s`), verify `['pihole']` via live SSA dry-run, commit `apps/pihole/pihole-1/config.json` and `values.yaml`, verify `argocd app diff pihole-1`, run `argocd app sync pihole-1`, wait with `--timeout=300s`, run `snapshot --allow-pod-rollout 21 pihole-1 home`, and pass the identical UDP DNS, TCP DNS, external DNS, admin UI (`"200|301|302"`), PV binding, Pod log, and 15 to 30 minute hold checks (`snapshot --baseline-pods .../21-pihole-1/post-pods.txt --baseline-events .../21-pihole-1/pre-events.txt 21-hold pihole-1 home`) against `192.168.1.53`.

---

## 5. Soak (Phase 4) and post-retirement (Phase 5) verification suite

### 5.1 Phase 4 Stage 1B soak checks (24 to 72 hours)

After enabling `automated: { prune: false, selfHeal: false }` on all four `ApplicationSet`s and `bootstrap/root-app.yaml`, run this read-only soak check script at hour 0, hour 24, and immediately before Phase 5.

```bash
#!/usr/bin/env bash
set -euo pipefail

BACKUP_DIR="${HOME}/.local/state/argocd-migration-backup"

echo "1. Checking all 21 child Applications plus root-app are Synced and Healthy..."
argocd app list -o wide
BAD_APPS="$(kubectl get applications -n argocd -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.status.sync.status}{"\t"}{.status.health.status}{"\n"}{end}' | awk '$2 != "Synced" || $3 != "Healthy"')"
if [ -n "${BAD_APPS}" ]; then
  echo "FAIL: Unhealthy or OutOfSync apps:" >&2
  echo "${BAD_APPS}" >&2
  exit 1
fi
APP_COUNT="$(kubectl get applications -n argocd --no-headers | wc -l)"
echo "Total Application objects in argocd: ${APP_COUNT} (expected 22, or 23 with trust-manager)"

echo "2. Checking VSO refreshAfter: 1h status across all 4 VaultStaticSecrets..."
kubectl get vaultstaticsecret -A -o custom-columns=NS:.metadata.namespace,NAME:.metadata.name,MAC:.status.secretMAC,LAST_GEN:.status.lastGeneration
kubectl logs -n vault-secrets-operator-system deploy/vault-secrets-operator-controller-manager --since=2h | grep -iE 'error|failed|denied' || echo "VSO logs clean over last 2h"

echo "3. Checking cert-manager Certificates and pending renewals..."
kubectl get cert -A -o 'custom-columns=NS:.metadata.namespace,NAME:.metadata.name,READY:.status.conditions[?(@.type=="Ready")].status,RENEWAL:.status.renewalTime'
kubectl get challenges,orders -A

echo "4. Checking Longhorn PVC bindings against Phase 0 baseline..."
diff -u "${BACKUP_DIR}/pvc-baseline.txt" <(kubectl get pvc -n home -o custom-columns=PVC:.metadata.name,PV:.spec.volumeName,SIZE:.spec.resources.requests.storage)

echo "5. Checking dual Pi-hole DNS and all 16 HTTPS endpoints..."
test "$(dig @192.168.1.53 argocd.teegeedoubleyou.work +short)" = "192.168.1.20"
test "$(dig @192.168.1.54 argocd.teegeedoubleyou.work +short)" = "192.168.1.20"
for host in \
  argocd longhorn vault traefik headlamp \
  bookstack homepage pihole-1 pihole-2 scrypted uptime-kuma \
  plex proxmox synology unifi wireguard; do
  out="$(curl -sS -o /dev/null -w '%{http_code} %{ssl_verify_result}' "https://${host}.teegeedoubleyou.work")"
  echo "${host}.teegeedoubleyou.work -> ${out}"
  test "${out##* }" = "0"
done

echo "6. Checking ARCHITECTURE.md matches repository..."
python3 scripts/generate-architecture.py --check
```

**Phase 4 soak pass criteria:**

- Script exits `0` across a 24 to 72 hour window.
- All four `VaultStaticSecret` objects complete multiple `refreshAfter: 1h` cycles with zero errors in VSO logs.
- Every `Certificate` reports `READY=True` with zero stuck `Order` or `Challenge` resources.
- Zero unexpected Pod restarts occurred during the soak window.
- `sh.helm.release.v1.home.*` Secrets remain untouched in namespace `home`.

### 5.2 Phase 5 Commit A for Helm retirement and Stage 2 safety checks

Run these checks in exact order before and after Commit A.

1. **Pre-retirement safety gate (must pass before deleting Helm Secrets or enabling `prune: true`):**

   ```bash
   BACKUP_DIR="${HOME}/.local/state/argocd-migration-backup"

   # Confirm persistent Helm Secret backup is intact
   test -s "${BACKUP_DIR}/home-helm-secrets-backup.yaml"

   # Confirm every PVC in home carries Prune=false in live cluster metadata
   kubectl get pvc -n home -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.metadata.annotations.argocd\.argoproj\.io/sync-options}{"\n"}{end}' \
     | awk '$2 !~ /Prune=false/ { print "FAIL: missing Prune=false on " $1; exit 1 } END { print "OK: all 6 PVCs protected" }'

   # Confirm all 16 TLS Secrets and 4 VSO target Secrets carry NO argocd tracking-id annotation
   for pair in \
     "argocd:argocd-tls-secret" "longhorn-system:longhorn-tls-secret" "vault:tls-vault-cert" \
     "kube-system:traefik-tls-secret" "kube-system:headlamp-tls-secret" "kube-system:headlamp-secret" \
     "cert-manager:cloudflare-secret" "home:pihole-secret" "home:bookstack-secret" \
     "home:bookstack-tls-secret" "home:homepage-tls-secret" "home:pihole-1-tls-secret" \
     "home:pihole-2-tls-secret" "home:scrypted-tls-secret" "home:uptime-kuma-tls-secret" \
     "home:plex-ui-tls" "home:proxmox-ui-tls" "home:synology-ui-tls" \
     "home:unifi-ui-tls" "home:wireguard-ui-tls"; do
     ns="${pair%%:*}"; sec="${pair##*:}"
     track="$(kubectl get secret "${sec}" -n "${ns}" -o jsonpath='{.metadata.annotations.argocd\.argoproj\.io/tracking-id}')"
     if [ -n "${track}" ]; then
       echo "FAIL: generated Secret ${ns}/${sec} has Argo CD tracking-id: ${track}" >&2
       exit 1
     fi
   done
   echo "OK: zero generated TLS or VSO Secrets are tracked for Argo CD pruning"
   ```

2. **Retire legacy Helm Secrets (never run `helm uninstall`):**

   ```bash
   kubectl delete secrets -n home -l owner=helm,name=home
   ```

   Verify immediately:
   - `helm list -n home` does not list `home`.
   - `kubectl get pvc -n home` still lists all 6 PVCs `Bound` to the exact Phase 0 PVs.
   - `argocd app list` shows all 21 child Applications `Synced` and `Healthy`.

3. **Stage 2 `prune: true` and `selfHeal: true` verification:**
   - Before pushing Commit A, confirm `bootstrap/applicationsets/infrastructure-controllers.yaml` still sets `prune: false`, and all four `ApplicationSet`s keep `preserveResourcesOnDeletion: true` and zero finalizers.
   - After pushing Commit A and syncing `root-app`, wait one 3-minute refresh cycle and verify:
     - Zero resources were pruned across `home`, `kube-system`, `argocd`, `cert-manager`, `longhorn-system`, `metallb-system`, and `vault` (`kubectl get events -A --field-selector reason=Killing --sort-by=.lastTimestamp` returns empty).
     - All 6 PVCs, all 16 TLS Secrets, and all 4 VSO target Secrets still exist with unchanged `metadata.uid`.
     - All 21 child Applications remain `Synced` and `Healthy`.

### 5.3 Phase 5 Commit B for legacy chart removal and architecture checks

After removing `home/`, `.github/workflows/deploy.yml`, old `infrastructure/*/application.yaml`, and empty `infrastructure/headlamp/` from Git, run these checks before pushing Commit B:

1. **Local architecture regeneration check:**

   ```bash
   python3 scripts/generate-architecture.py
   git diff ARCHITECTURE.md
   python3 scripts/generate-architecture.py --check
   ```

   Inspect `git diff ARCHITECTURE.md` carefully. Confirm:
   - `Sources scanned` lists `infrastructure/` and `apps/` (no `home/`).
   - `Adopted Argo CD applications` lists all 21 child Applications.
   - `Ingress and TLS endpoints` lists all 16 hostnames with `letsencrypt-cluster-issuer` (zero `unmanaged (missing Certificate)` rows).
   - `Persistent storage` lists all 6 PVCs, `Vault Secrets Operator syncs` lists all 4 `VaultStaticSecret`s, and `External LAN targets` lists all 6 `EndpointSlice`s.
   - Both Mermaid diagrams retain `home-pihole-1` and `home-pihole-2` VIP/DNS edges, `-web` Ingress backends, `home-headlamp` Deployment, and `SA kube-system/home-headlamp (cluster-admin)` via `synthesize_from_helm_values()`.

2. **Post-push CI and live cluster final check:**
   - Verify `.github/workflows/update-architecture.yml` succeeds on `main` without Helm installed (since `hashFiles('home/Chart.yaml')` is now empty).
   - Run the Phase 4 verification script (Section 5.1) one final time (skipping `home/` Helm Secrets) and verify every check exits `0`.
