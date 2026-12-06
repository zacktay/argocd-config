# Package upgrade findings and resolution log

This document records pre-implementation review findings and live execution deviations for [spec.md](./spec.md), [plan.md](./plan.md), and [test-plan.md](./test-plan.md) on the homelab k3s HA cluster.

## 1. Purpose and scope

Live upgrades use two separate records:

| Record | Location | Purpose | Updated when |
| :--- | :--- | :--- | :--- |
| Execution ledger | `.audit/package-upgrade.tsv` | Append-only TSV log of every step checkpoint, snapshot path, anomaly alert, and rollback command. | At every checkpoint of every step (`baseline`, `pre-diff`, `post-sync`, `hold-check`, `anomaly`, `revert`). |
| Findings log | `specs/package_upgrade/findings-log.md` | Durable engineering record of gaps between written docs and live cluster behavior, live resolutions, and permanent back-ports. | Whenever live behavior diverges from written docs, requires an undocumented fix, breaks a check, or triggers a halt or rollback. |

### Numbering, severity, and status

- Number findings sequentially as `PFND-NNN`. Pre-implementation review findings occupy `PFND-001` through `PFND-008`. Live execution findings start at `PFND-009`.
- Severity levels: `Critical`, `High`, `Medium`, `Low`.
- Status states: `Open`, `Resolved (back-port pending)`, `Closed (back-ported)`.
- Secret hygiene: never paste Kubernetes `Secret` data, base64 payloads, Vault tokens, AWS KMS keys, TLS private keys, Cloudflare tokens, OIDC client secrets, or admin passwords. Replace sensitive values with `<REDACTED>`.

## 2. Summary index

| ID | Stage | Phase / Step | App / Component | Severity | Summary | Back-port target | Status |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `PFND-001` | Pre-implementation | Phase 0 and Phase 3 / Steps 10, 11 | `infrastructure-controllers`, `vault-secrets-operator`, `metallb` | `Critical` | Commit `7c7a224` enabled `selfHeal: true` on `infrastructure-controllers` with no per-app sync pause mechanism, breaking both `UPG-01`/`UPG-02` pre-sync patch options. | `bootstrap/applicationsets/infrastructure-controllers.yaml`, `spec.md`, `plan.md` | `Closed (back-ported)` |
| `PFND-002` | Pre-implementation | Phase 4 / Steps 12–18 | `longhorn`, `vault` | `Critical` | `concurrent-automatic-engine-upgrade-per-node-limit: 1` caps concurrency per node, allowing all 3 Vault Raft volumes across `zack-node-01..03` to upgrade simultaneously. | `spec.md`, `plan.md` | `Closed (back-ported)` |
| `PFND-003` | Pre-implementation | Phase 3 / Step 11 | `metallb` | `Critical` | `UPG-02` pre-sync JSON patch on `DaemonSet/metallb-speaker` omitted stripping `speaker`'s own FRR `volumeMounts` and `METALLB_BGP_TYPE` / `FRR_*` env vars while `0.15.3` is running. | `spec.md`, `plan.md` | `Closed (back-ported)` |
| `PFND-004` | Pre-implementation | Phase 0 and Phase 4 / Steps 12–18 | `track-migration-step.sh` | `High` | `--allow-pod-rollout` matches pods via `*"$app"*`, causing false-positive exit `2` on `longhorn-system` (`csi-*`, `engine-image-*`, `instance-manager-*`), and missing `pvc-baseline.txt` silently skipped PVC `Prune=false` checks. | `scripts/track-migration-step.sh`, `spec.md`, `plan.md` | `Closed (back-ported)` |
| `PFND-005` | Pre-implementation | Phase 1 / Steps 2, 6, 7 | `headlamp`, `pihole-2`, `pihole-1` | `High` | Phase 6 completion (`6df9cee`) renamed `Deployment/home-headlamp` to `Deployment/headlamp`, enabled `prune: true` on `headlamp`, and added `extraObjects` PVC templates to both Pi-holes, requiring re-verification of pre-Phase-6 dry-runs. | `spec.md`, `plan.md`, `test-plan.md` | `Closed (back-ported)` |
| `PFND-006` | Pre-implementation | Phase 0 and Phase 4 / Steps 12–18 | `longhorn` | `High` | Hops 2–6 were left unrendered pre-flight, Hop 7 `NetworkPolicy` handling was reactive, and Phase 0 relied solely on in-cluster Longhorn snapshots for small stateful apps. | `spec.md`, `plan.md`, `test-plan.md` | `Closed (back-ported)` |
| `PFND-007` | Pre-implementation | Phase 1 / Steps 3, 4, 5 and Verification | `uptime-kuma`, `bookstack`, `scrypted` | `Medium` | Floating-tag regex `image:.*(:latest|:2")` missed unquoted `louislam/uptime-kuma:2`; `app.kubernetes.io/version` also lived in `service.yaml` and `pvc.yaml`; BookStack `Recreate` timeout was missing. | `spec.md`, `plan.md`, `test-plan.md` | `Closed (back-ported)` |
| `PFND-008` | Pre-implementation | Governance | `specs/package_upgrade/` | `Medium` | Companion `plan.md`, `test-plan.md`, and `findings-log.md` were referenced by `spec.md` but missing, and Application count (`21` vs `22`) was ambiguous. | `spec.md`, `plan.md`, `test-plan.md`, `findings-log.md` | `Closed (back-ported)` |

## 3. Standardized finding entry template

Copy this template into Section 5 for each live finding (`PFND-009` and higher):

```markdown
### PFND-NNN Short imperative summary of the gap

| Field | Value |
| :--- | :--- |
| Stage | Live implementation |
| Phase / Step | Phase X / Step Y |
| App / Component | `<app>` |
| Severity | `Critical` \| `High` \| `Medium` \| `Low` |
| Status | `Open` \| `Resolved (back-port pending)` \| `Closed (back-ported)` |

**What differed from written docs.** Concise summary of the discrepancy.

**Observed evidence.** Sanitized command output or forensic file path (never include secrets).

**Live resolution.** Exact change applied to recover or proceed safely.

**Permanent back-port.** File(s) updated in Git to prevent recurrence.
```

## 4. Pre-implementation review findings (`PFND-001` through `PFND-008`)

### PFND-001 Controller `selfHeal: true` blocks `UPG-01` and `UPG-02` pre-sync patches

- **Root cause:** Commit `7c7a224` enabled `selfHeal: true` on `bootstrap/applicationsets/infrastructure-controllers.yaml` without `ignoreApplicationDifferences` or a per-app sync opt-out. Any live `kubectl patch` before commit is reverted by `selfHeal: true`, while any manual UI/CLI sync pause is overwritten by the `ApplicationSet` controller.
- **Resolution:** Extended `templatePatch` in `bootstrap/applicationsets/infrastructure-controllers.yaml` to support `"automated": false` (setting `spec.syncPolicy.automated: null`) and `"selfHeal": false` in `config.json`, guarded by `hasKey` for `missingkey=error` safety. Updated `spec.md` and `plan.md` to pause via Git before Steps 10 and 11 and restore automated sync after verification.

### PFND-002 Longhorn per-node engine upgrade limit conflicts with Vault Raft quorum

- **Root cause:** `concurrent-automatic-engine-upgrade-per-node-limit: 1` applies per node. Because `vault-0`, `vault-1`, and `vault-2` run across `zack-node-01..03`, a limit of `1` allows Longhorn to upgrade all 3 Vault Raft volumes at once.
- **Resolution:** Locked `concurrent-automatic-engine-upgrade-per-node-limit: 0` in `spec.md` and `plan.md` and mandated serialized single-volume engine upgrades for the 3 Vault volumes with Raft quorum verification between each volume.

### PFND-003 MetalLB pre-sync patch omitted `speaker` container FRR mounts and env vars

- **Root cause:** Under MetalLB `0.15.3`, the `speaker` container mounts FRR volumes (`reloader`) and uses `METALLB_BGP_TYPE=frr` / `FRR_*` env vars. Removing FRR `volumes` alone fails API validation or crashes `speaker` across all 3 nodes.
- **Resolution:** Updated `spec.md` and `plan.md` to inspect live `DaemonSet/metallb-speaker`, strip `speaker`'s FRR `volumeMounts` and env vars in the same atomic JSON patch, and validate the patch with `--dry-run=server` before applying live.

### PFND-004 `track-migration-step.sh` failed on `longhorn-system` rollouts and skipped PVC checks when baseline was absent

- **Root cause:** `check_pod_rollout_health` used `*"$app"*` substring matching (excluding `csi-*`, `engine-image-*`, and `instance-manager-*` in `longhorn-system`), and `check_pvc_baseline` returned early when `${backup_dir}/pvc-baseline.txt` did not exist.
- **Resolution:** Added `--allow-namespace-rollout` to `scripts/track-migration-step.sh`, made the `Prune=false` PVC annotation check run unconditionally, and added explicit `pvc-baseline.txt` generation to Phase 0 in `spec.md` and `plan.md`.

### PFND-005 Phase 6 renames invalidated earlier `headlamp` and Pi-hole dry-runs

- **Root cause:** Commits `2f9e9b5` through `6df9cee` switched `releaseName` on `pihole-2`, `pihole-1`, and `headlamp`, added `extraObjects` PVCs with `tpl` chart labels to both Pi-holes, and enabled `"prune": true` on `headlamp`.
- **Resolution:** Updated Step 2 to target `Deployment/headlamp`, documented `headlamp`'s `prune: true` opt-in, and required post-Phase-6 `helm template` and live SSA dry-runs for `headlamp`, `pihole-2`, and `pihole-1` in `spec.md`, `plan.md`, and `test-plan.md`.

### PFND-006 Longhorn pre-flight coverage, Hop 7 `NetworkPolicy`, and off-cluster backups

- **Root cause:** Hops 2–6 were deferred to execution time, Hop 7 `NetworkPolicy` settings were reactive, and in-cluster Longhorn snapshots alone do not survive Longhorn metadata corruption.
- **Resolution:** Added a 7-hop offline render plus container/CRD/`NetworkPolicy` inspection script in `test-plan.md`, required committing `networkPolicies` values with Hop 7, and added off-cluster exports for Uptime Kuma, Pi-hole, and Scrypted in Phase 0.

### PFND-007 Static floating-tag regex miss, incomplete version labels, and BookStack timeout

- **Root cause:** `grep -rnE 'image:.*(:latest|:2")' apps/` missed unquoted `louislam/uptime-kuma:2`; `uptime-kuma` and `scrypted` also set `app.kubernetes.io/version` in `service.yaml` and `pvc.yaml`; BookStack `Recreate` timeout was omitted.
- **Resolution:** Fixed the regex to `grep -rnE 'image:.*(:latest|:2(["[:space:]]|$))' apps/`, listed all 3 files per app for label updates, and added `--timeout=180s` plus `Recreate` note to Step 4.

### PFND-008 Missing companion governance documents and Application count wording

- **Root cause:** Only `spec.md` existed under `specs/package_upgrade/`, and `22` vs `21` Application counts were not reconciled against `ARCHITECTURE.md`.
- **Resolution:** Authored `plan.md`, `test-plan.md`, and `findings-log.md`, and clarified `22 (root-app plus 21 ApplicationSet applications)` across all docs.

## 5. Live implementation findings (`PFND-009` and higher)

No live execution findings recorded yet.
