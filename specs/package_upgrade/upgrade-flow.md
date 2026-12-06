# Package and k3s HA upgrade flow

Step-by-step multi-wave upgrade flow for [spec.md](./spec.md) and [plan.md](./plan.md). Each node explains what the step upgrades, its version jump, and whether you can park safely after it.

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
        S13["Step 13: Upgrade Longhorn Hop 6\n1.11.3 -> 1.12.2 + serialized V1 engine upgrade (supports K8s 1.34-1.37)\n[OPTIONAL SAFE PARK AT 1.12.2]"]
        S14["Step 14: Upgrade Longhorn Hop 7\n1.12.2 -> 1.13.0 + commit NetworkPolicy values + final V1 engine upgrade\n[SAFE PARK AT 1.13.0]"]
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

## Parking-zone legend

- **`[SAFE PARK]`:** Cluster is in a fully supported, converged state. You can stop here for days or weeks before starting the next wave.
- **Strict non-stop zones (finish in one sitting):**
  1. **Wave 3A and Wave 3B:** Between the pre-sync JSON patch (`UPG-01` or `UPG-02`) and restoring automated sync after `2.0.0` / `0.16.2` is healthy.
  2. **Wave 4A (Steps 8–12):** Longhorn `1.7.3` through `1.10.5` are untested on Kubernetes `1.35.4`; push through to at least **`1.11.3`**.
  3. **Wave 6A and Wave 6B:** Complete all 3 k3s server nodes (`zack-node-03` -> `zack-node-02` -> `zack-node-01`) in one window once `zack-node-03` moves to the target k3s version.
