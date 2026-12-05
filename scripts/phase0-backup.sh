#!/usr/bin/env bash
# Strictly read-only Phase 0 backup and pre-flight audit for the homelab k3s HA cluster.
# Saves all backups outside Git under ~/.local/state/argocd-migration-backup/ (chmod 700).
set -euo pipefail

BACKUP_DIR="${1:-${HOME}/.local/state/argocd-migration-backup}"
mkdir -p "${BACKUP_DIR}/steps"
chmod 700 "${BACKUP_DIR}"

echo "=== 1. k3s HA nodes and system pods ==="
kubectl get nodes -o wide > "${BACKUP_DIR}/k3s-nodes.txt"
kubectl get pods -n kube-system -o wide > "${BACKUP_DIR}/kube-system-pods.txt"
kubectl get pods -n kube-system -l svccontroller.k3s.cattle.io/svcname > "${BACKUP_DIR}/k3s-servicelb-check.txt" 2>&1 || true
kubectl get svc traefik traefik-dashboard -n kube-system -o wide > "${BACKUP_DIR}/traefik-services.txt" 2>&1 || true
kubectl get svc traefik-dashboard -n kube-system -o yaml > "${BACKUP_DIR}/traefik-dashboard-svc.yaml" 2>&1 || true
kubectl get pods -n metallb-system -o wide > "${BACKUP_DIR}/metallb-pods.txt" 2>&1 || true
kubectl get pods -n longhorn-system -o wide > "${BACKUP_DIR}/longhorn-pods.txt" 2>&1 || true

echo "=== 2. PVCs, PVs, and Longhorn volumes/snapshots ==="
kubectl get pvc -n home -o custom-columns=PVC:.metadata.name,PV:.spec.volumeName,SIZE:.spec.resources.requests.storage > "${BACKUP_DIR}/pvc-baseline.txt"
kubectl get pvc -A -o wide > "${BACKUP_DIR}/pvc-all.txt"
kubectl get pv -o custom-columns=PV:.metadata.name,NS:.spec.claimRef.namespace,CLAIM:.spec.claimRef.name,RECLAIM:.spec.persistentVolumeReclaimPolicy,STATUS:.status.phase > "${BACKUP_DIR}/pv-reclaim.txt"
kubectl get volumes.longhorn.io -n longhorn-system -o custom-columns=VOL:.metadata.name,PVC:.status.kubernetesStatus.pvcName,NS:.status.kubernetesStatus.namespace,STATE:.status.state,ROBUSTNESS:.status.robustness,NODE:.status.currentNodeID > "${BACKUP_DIR}/longhorn-volumes.txt" 2>&1 || true
kubectl get snapshots.longhorn.io -n longhorn-system -o wide > "${BACKUP_DIR}/longhorn-snapshots.txt" 2>&1 || true

echo "=== 3. Legacy Helm Secrets, manifests, and user-supplied values ==="
kubectl get secrets -n home -l owner=helm,name=home -o yaml > "${BACKUP_DIR}/home-helm-secrets-backup.yaml"
chmod 600 "${BACKUP_DIR}/home-helm-secrets-backup.yaml"
helm get manifest home -n home > "${BACKUP_DIR}/home-helm-manifest.yaml" 2>&1 || true
helm list -A -o yaml > "${BACKUP_DIR}/helm-releases.yaml"
helm list -A > "${BACKUP_DIR}/helm-releases.txt"

while read -r rel ns _; do
  [ -z "${rel}" ] && continue
  [ "${rel}" = "NAME" ] && continue
  helm get values "${rel}" -n "${ns}" -o yaml > "${BACKUP_DIR}/values-${rel}.yaml" 2> "${BACKUP_DIR}/values-${rel}.err" || true
done < "${BACKUP_DIR}/helm-releases.txt"

echo "=== 4. Full non-Secret cluster resource export (all namespaces) ==="
kubectl get deploy,sts,ds,svc,ing,pvc,cm,sa,endpointslice -A -o yaml > "${BACKUP_DIR}/cluster-core-resources.yaml" 2>&1 || true
kubectl get ingressroute,serverstransport,certificate,clusterissuer,ipaddresspool,l2advertisement,vaultconnection,vaultauth,vaultstaticsecret -A -o yaml > "${BACKUP_DIR}/cluster-crd-resources.yaml" 2>&1 || true
kubectl get pvc,pv,deploy,sts,svc,ing,ingressroute,cert,vaultstaticsecret -A -o wide > "${BACKUP_DIR}/live-cluster-baseline.txt" 2>&1 || true
kubectl get pods -A -o custom-columns=NS:.metadata.namespace,POD:.metadata.name,UID:.metadata.uid,STATUS:.status.phase,RESTARTS:.status.containerStatuses[0].restartCount,NODE:.spec.nodeName > "${BACKUP_DIR}/pod-baseline.txt" 2>&1 || true

echo "=== 5. Vault HA state and live StatefulSet/ConfigMap ==="
kubectl get sts,cm,pods -n vault -o yaml > "${BACKUP_DIR}/vault-live.yaml" 2>&1 || true
kubectl exec -n vault vault-0 -- vault status > "${BACKUP_DIR}/vault-0-status.txt" 2>&1 || true
kubectl exec -n vault vault-1 -- vault status > "${BACKUP_DIR}/vault-1-status.txt" 2>&1 || true

echo "=== 6. Argo CD v3.4.4 control plane, repos, and defect preconditions ==="
kubectl get cm argocd-cm -n argocd -o yaml > "${BACKUP_DIR}/argocd-cm.yaml" 2>&1 || true
kubectl get appproject -n argocd -o yaml > "${BACKUP_DIR}/argocd-projects.yaml" 2>&1 || true
kubectl get applications,applicationsets -n argocd -o yaml > "${BACKUP_DIR}/existing-argocd-apps.yaml" 2>&1 || true
kubectl get app cert-manager -n argocd -o jsonpath='{.spec.source}{"\n"}' > "${BACKUP_DIR}/cert-manager-source.txt" 2>&1 || true
argocd repo list > "${BACKUP_DIR}/argocd-repos.txt" 2>&1 || true
argocd app list > "${BACKUP_DIR}/argocd-app-list.txt" 2>&1 || true
kubectl get cert -n argocd -o yaml > "${BACKUP_DIR}/argocd-certs.yaml" 2>&1 || true
kubectl get secret argocd-tls-secret -n argocd -o custom-columns=NAME:.metadata.name,TYPE:.type,CREATED:.metadata.creationTimestamp > "${BACKUP_DIR}/argocd-tls-secret-meta.txt" 2>&1 || true
kubectl get cert -n home -o yaml > "${BACKUP_DIR}/home-certs.yaml" 2>&1 || true
(kubectl get ing,ingressroute,deploy,sts,ds -A -o yaml | grep -n 'letsencrypt-certificate-secret' || echo "NO_CONSUMERS") > "${BACKUP_DIR}/def04-consumers.txt" 2>&1 || true
kubectl get clusterissuer -o wide > "${BACKUP_DIR}/clusterissuers.txt" 2>&1 || true
kubectl get events -A --field-selector type!=Normal --sort-by=.lastTimestamp > "${BACKUP_DIR}/pre-migration-warning-events.txt" 2>&1 || true

echo "=== Backup complete: ${BACKUP_DIR} ==="
ls -lh "${BACKUP_DIR}"
