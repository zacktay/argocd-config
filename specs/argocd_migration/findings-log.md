# Live implementation findings and resolution log

This document defines the findings scribe agent protocol, the standardized finding entry template, the pre-implementation baseline findings, and the live findings log for executing [spec.md](./spec.md), [plan.md](./plan.md), and [test-plan.md](./test-plan.md) on the homelab k3s HA cluster.

---

## 1. Purpose and scope

Live cutover uses two separate records so operational telemetry stays separate from engineering lessons.

| Record | Location | Purpose | Updated when |
| :--- | :--- | :--- | :--- |
| Execution ledger | `.audit/argocd-migration.tsv` | Append-only, machine-readable log of every step checkpoint, snapshot path, anomaly alert, and rollback command (defined in [execution-tracker.md](./execution-tracker.md#2-canonical-append-only-execution-ledger)). | At every checkpoint of every step (`baseline`, `pre-diff`, `post-sync`, `hold-check`, `anomaly`, `revert`). |
| Findings log | `specs/argocd_migration/findings-log.md` | Durable, human-reviewable engineering record of gaps between written `.md` docs and live cluster behavior, the resolution executed, and the permanent back-port to docs or scripts. | Whenever live behavior diverges from written docs, requires an undocumented fix, breaks a check, or triggers a halt or rollback. |

Normal steps whose pre-sync diff, sync, and hold window match [plan.md](./plan.md) and [test-plan.md](./test-plan.md) belong only in `.audit/argocd-migration.tsv`. Any divergence, undocumented prerequisite, broken verification check, `HALT` alert, or rollback belongs in both `.audit/argocd-migration.tsv` and this file.

---

## 2. Findings scribe agent protocol

The findings scribe agent runs alongside the executor agent and the read-only execution tracker agent during Phases 0 through 5 of [plan.md](./plan.md).

### Role and hard boundaries

The findings scribe holds a strictly documentation-only role during live execution.

**Allowed operations.** The scribe may perform only the reads and documentation updates listed below.

- Read repository specifications, plans, test scripts, and [generate-architecture.py](../../scripts/generate-architecture.py).
- Read `.audit/argocd-migration.tsv` and per-step forensic bundles under `~/.local/state/argocd-migration-backup/steps/`.
- Review executor status reports, sanitized diffs, and error messages shared during cutover.
- Append findings and update status fields in `specs/argocd_migration/findings-log.md`.
- Draft or apply permanent back-ports to `specs/argocd_migration/*.md` or `scripts/` only after the operator or executor assigns that back-port explicitly.

**Forbidden operations.** The scribe must never mutate the cluster, alter workload manifests during active cutover, or leak secrets.

- Never run mutating Kubernetes commands (`kubectl apply`, `kubectl delete`, `kubectl patch`, `kubectl edit`, `kubectl scale`, `kubectl rollout`, or `kubectl exec`).
- Never run mutating Helm commands (`helm install`, `helm upgrade`, `helm uninstall`, or `helm rollback`).
- Never run mutating Argo CD commands (`argocd app sync`, `argocd app delete`, `argocd app rollback`, `argocd app set`, or `argocd app patch`).
- Never edit live workload manifests in `bootstrap/`, `infrastructure/`, `apps/`, or `home/`.
- Never run `git push` or `git revert` on `main` without explicit operator approval.

### Inputs watched during execution

Monitor three sources continuously throughout Phases 0 through 5.

1. Executor step reports, command output, and manual patches applied during each step.
2. New `anomaly` and `revert` rows appended to `.audit/argocd-migration.tsv`.
3. Per-step forensic bundles under `~/.local/state/argocd-migration-backup/steps/<step>-<app>/`, especially `pre-diff.txt`, `post-diff.txt`, `post-events.txt`, and `anomaly-report.txt`.

### Mandatory trigger conditions

Open a new `FND-NNN` entry in Section 6 and add a matching row to Section 3 whenever any of these four conditions occurs.

1. A live command output or `argocd app diff` diverges from what [spec.md](./spec.md), [plan.md](./plan.md), or [test-plan.md](./test-plan.md) predicted.
2. A step requires an undocumented prerequisite, manual patch, RBAC rule, k3s HA quirk, or `ignoreDifferences` entry.
3. A verification check gives a false positive, gives a false negative, or requires an unexpected workaround.
4. A step triggers an execution tracker `HALT` alert (`anomaly` row) or a rollback (`revert` row).

### Entry numbering, severity, and status

Number findings sequentially as `FND-NNN`. Pre-implementation baseline findings (plan gap review plus Argo CD and k3s HA SME pre-deployment review) occupy `FND-001` through `FND-010`. Live implementation findings start at `FND-011`.

Assign one severity level to each entry.

- **`Critical`.** Risks Longhorn data loss, primary DNS outage, Pod `CrashLoopBackOff`, or a blocked migration phase.
- **`High`.** Breaks Argo CD sync, blocks rollback, violates `AppProject` boundaries, or breaks controller reconciliation.
- **`Medium`.** Requires a manual one-time patch, an undocumented `ignoreDifferences` rule, or a verification script workaround.
- **`Low`.** Causes cosmetic diff noise, documentation drift, or a non-blocking diagram omission.

Track each entry through three status states.

- **`Open`.** Gap recorded during execution while resolution is still active.
- **`Resolved (back-port pending)`.** Live cluster issue resolved, and permanent doc or script update has not landed yet.
- **`Closed (back-ported)`.** Live cluster issue resolved, and the permanent doc or script fix is verified in the repository.

### Secret hygiene

Enforce strict secret hygiene on every edit to `findings-log.md`.

- Never paste Kubernetes `Secret` data values, base64 payloads, Vault tokens, TLS private keys, Cloudflare API tokens, OIDC client secrets, or admin passwords.
- Replace sensitive strings with `<REDACTED>` before quoting command output or logs.
- Never copy files from `~/.local/state/argocd-migration-backup/` into Git. Reference the local file path instead.

---

## 3. Summary index

Update this table every time you add or change a finding in Section 5 or Section 6. Live cutover findings start at `FND-011`.

| ID | Stage | Phase / Step | App | Severity | Summary | Back-port target | Status |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `FND-001` | Pre-implementation | Phase 3 / Steps 20, 21 | `pihole-2`, `pihole-1` | `Critical` | Standalone Pi-hole `.Chart.Name` changes container name and triggers SSA dual-container merge. | `plan.md`, `spec.md`, `test-plan.md` | `Closed (back-ported)` |
| `FND-002` | Pre-implementation | Phase 2 / Step 6 and Phase 3 / Step 16 | `cert-manager-config`, `home-base` | `High` | `DEF-04` `Certificate/letsencrypt-certificate` lands in `home`, which `AppProject/infrastructure` rejects. | `spec.md`, `plan.md`, `test-plan.md` | `Closed (back-ported)` |
| `FND-003` | Pre-implementation | Phase 1 / Commit 0 | `bootstrap` | `High` | Per-controller `ignoreDifferences` needs `templatePatch`, and `AppProject` needs Wave `-2` ahead of `ApplicationSet`. | `plan.md` | `Closed (back-ported)` |
| `FND-004` | Pre-implementation | Phases 2 and 3 / Steps 1 through 21 | All apps | `High` | Deleting an `Application` before reverting Git causes recreation, and CI bot commits race with `git revert`. | `plan.md`, `spec.md`, `test-plan.md`, `execution-tracker.md` | `Closed (back-ported)` |
| `FND-005` | Pre-implementation | Phase 5 / Commit B | `pihole-1`, `pihole-2`, `headlamp` | `Medium` | Deleting `home/` drops Helm workload Deployments, `-web` backends, and Headlamp RBAC from `ARCHITECTURE.md`. | `scripts/generate-architecture.py`, `plan.md`, `test-plan.md` | `Closed (back-ported)` |
| `FND-006` | Pre-implementation (SME) | Phase 2 / Step 9 | `cert-manager` | `High` | Combining `oci://quay.io/jetstack/charts/cert-manager` with `chart: cert-manager` doubles the OCI path in Argo CD v3.4.4. | `plan.md`, `spec.md` | `Closed (back-ported)` |
| `FND-007` | Pre-implementation (SME) | Phase 3 / Steps 20, 21 | `pihole-2`, `pihole-1` | `Critical` | Client-side apply fallback still merges two containers, patch plus sync causes two `Recreate` rollouts, and `120s` timeout is too short for k3s HA Longhorn RWO plus 60s readiness delay. | `plan.md`, `test-plan.md`, `spec.md` | `Closed (back-ported)` |
| `FND-008` | Pre-implementation (SME) | Phases 2 and 3 / Tracker | `track-migration-step.sh` | `High` | Tracker script false-HALTed on planned Pi-hole rollouts and aged Warning events, and silently skipped hold-window Pod checks. | `scripts/track-migration-step.sh`, `plan.md`, `test-plan.md`, `execution-tracker.md` | `Closed (back-ported)` |
| `FND-009` | Pre-implementation (SME) | Phase 2 / Step 12 | `vault` | `Critical` | Two-node Vault Raft has zero fault tolerance; any `StatefulSet/vault` `spec.template` diff breaks Raft quorum on restart. | `plan.md`, `test-plan.md`, `spec.md` | `Closed (back-ported)` |
| `FND-010` | Pre-implementation (SME) | Phase 0 and Verification | `test-plan.md`, `spec.md` | `Medium` | Bash ERE `200\|301\|302` failed HTTP 200, `test-plan.md` Phase 0 still ran `helm get values -a`, and `spec.md` retained `curl -fsSI`. | `test-plan.md`, `spec.md` | `Closed (back-ported)` |
| `FND-011` | Live implementation | Phase 0 / Audit | `zack-node-03`, `longhorn`, `vault` | `Critical` | `zack-node-03` (`192.168.1.13`) was `NotReady`; restarted node, rebuilt all 9 Longhorn volumes to `healthy`, and patched all 9 PVs to `Retain`. | Live cluster remediation | `Closed (back-ported)` |
| `FND-012` | Live implementation | Phase 0 / Audit | `vault` | `Critical` | `Application/vault` had overwritten `ConfigMap/vault-config` with Consul defaults; deleted broken `Application/vault`, restored Raft + `awskms` ConfigMap from Helm, and restarted `vault-0` cleanly to 3/3 Raft quorum. Operator decided to keep `vault` Helm controller out-of-band so inline AWS KMS keys stay out of Git. | `spec.md`, `plan.md` | `Closed (back-ported)` |
| `FND-013` | Live implementation | Phase 0 / Audit | `cert-manager`, `trust-manager`, `argocd` | `Medium` | Live `trust-manager` `v0.22.1` confirmed (included as Step 9b); live `Application/cert-manager` is `Synced`/`Healthy` using `oci://quay.io/jetstack/charts/cert-manager` + `chart: cert-manager`; `DEF-04` has `NO_CONSUMERS`; `argocd-tls-secret` has no `Certificate` CR. | `bootstrap/projects/infrastructure-project.yaml` | `Closed (back-ported)` |
| `FND-014` | Live implementation | Phase 0 / Audit | `argocd` | `High` | No SSH repository Secret is registered in `argocd`, while `https://github.com/zacktay/argocd-config.git` is publicly readable; `argocd --core` requires a kubeconfig context targeting namespace `argocd`. | `bootstrap/` (`https://`), local `argocd-kubeconfig` | `Closed (back-ported)` |
| `FND-015` | Live implementation | Phase 2 / Step 1 | `track-migration-step.sh` | `Low` | VSO `1.4.0` `kubectl get vaultstaticsecret -A -o wide` prints `SYNCED=False` (stale pre-recovery timestamp) alongside `HEALTHY=True READY=True`, tripping the tracker's naive `False` regex. | `scripts/track-migration-step.sh` | `Closed (back-ported)` |
| `FND-016` | Live implementation | Phase 3 / Steps 14, 18 | `reverse-proxy`, `bookstack`, `argocd` | `Medium` | Argo CD `v3.4.4` default `argocd-cm` excluded `discovery.k8s.io/EndpointSlice` globally, causing `ExcludedResourceWarning` on `bookstack` (1) and `reverse-proxy` (5); after enabling `EndpointSlice`, Kubernetes API server defaulted `endpoints[].conditions: {}`. | `argocd-cm`, `apps/bookstack/mysql-external.yaml`, `apps/reverse-proxy/*.yaml` | `Closed (back-ported)` |
| `FND-017` | Live implementation | Phase 3 / Step 20 | `pihole-2`, `track-migration-step.sh` | `Low` | `kubectl apply -o yaml` wraps multi-doc output in `kind: List` (making `plan.md`'s dry-run python snippet silently match nothing), and terminating old `Recreate` Pod emitted a benign `context canceled` readiness probe Warning that tripped `track-migration-step.sh --allow-pod-rollout`. | `plan.md`, `test-plan.md` | `Closed (back-ported)` |
| `FND-018` | Live implementation | Phase 3 / Steps 20, 21 | `home-kustomize-apps`, `root-app` | `High` | Argo CD `v3.4.4` Git files generator glob `apps/*/config.json` matched nested `apps/pihole/pihole-*/config.json`, causing ownership collision with `home-helm-apps` and marking `home-kustomize-apps` and `root-app` `Degraded`. | `bootstrap/applicationsets/home-kustomize-apps.yaml` | `Closed (back-ported)` |

---

## 4. Standardized finding entry template

Copy this template verbatim into Section 6 for every new live finding (`FND-011` and higher). Keep every heading and metadata field intact so post-migration audits can parse every entry uniformly.

```markdown
### FND-NNN Short imperative summary of the gap

| Field | Value |
| :--- | :--- |
| Date UTC | `YYYY-MM-DD` |
| Stage | `Live implementation` |
| Phase / Step / App | Phase `<N>`, Step `<S>` (`<app>`) |
| Severity | `Critical` or `High` or `Medium` or `Low` |
| Related ledger row / Git SHA | `<ts>` in `.audit/argocd-migration.tsv`, commit `<sha>` |

#### Gap against written docs

Cite the exact file and section (for example, `[plan.md](./plan.md#51-companion-configs-steps-1-through-7)`) and state what the doc predicted versus what happened.

#### Observed symptom and evidence

Paste the exact sanitized command output, diff snippet, or error message. Link the local forensic bundle path under `~/.local/state/argocd-migration-backup/steps/<step>-<app>/`.

#### Root cause

State the underlying technical cause in two to four direct sentences.

#### Resolution steps executed

List the exact commands, patches, or Git commits executed to restore health or complete the step.

#### Permanent back-port

Name the exact `.md` file, section, or script updated, its commit SHA (or `pending`), and set status to `Open`, `Resolved (back-port pending)`, or `Closed (back-ported)`.
```

---

## 5. Pre-implementation baseline findings

Pre-deployment reviews caught five high-impact gaps before live execution began. All five are resolved and back-ported into the repository docs and scripts. They establish the baseline format and reserve IDs `FND-001` through `FND-005`.

### FND-001 Pi-hole chart name change triggers SSA dual-container merge

| Field | Value |
| :--- | :--- |
| Date UTC | `2026-12-05` |
| Stage | `Pre-implementation` |
| Phase / Step / App | Phase 3, Steps 20 and 21 (`pihole-2`, `pihole-1`) |
| Severity | `Critical` |
| Related ledger row / Git SHA | Pre-cutover review at `26f2570` |

#### Gap against written docs

Early drafts of [spec.md](./spec.md#phase-3-service-by-service-application-rollout-steps-13-through-21) and [plan.md](./plan.md#63-dual-pi-hole-pair-mandatory-pihole-2-first-container-rename-guard-hold-then-pihole-1-steps-20-and-21) assumed `helm.releaseName: home` plus `nameOverride: pihole-2` adopted `Deployment/home-pihole-2` in place with zero Pod replacement under `ServerSideApply=true`.

#### Observed symptom and evidence

Offline templating of `./home/charts/pihole-2.36.0.tgz` against the umbrella `home/` output showed `spec.template.spec.containers[0].name` changing from `pihole-2` (and `pihole-1`) to `pihole`, along with three `checksum.config.*` Pod annotations changing because ConfigMap `chart:` labels changed from `pihole-2-2.36.0` to `pihole-2.36.0`.

#### Root cause

`home/Chart.yaml` aliased `pihole-2.36.0.tgz` as `pihole-1` and `pihole-2`, which set `.Chart.Name` to the alias in the live cluster. Standalone rendering sets `.Chart.Name` to `pihole`. Under Kubernetes Server-Side Apply, `containers` merges by key `name` across distinct field managers (`helm` and `argocd-controller`), which merges `[pihole-2, pihole]` into one Pod and causes `CrashLoopBackOff` on ports 53 and 80.

#### Resolution steps executed

Added a mandatory pre-sync JSON patch renaming `containers[0].name` to `pihole`, added a live SSA dry-run assertion requiring `names == ["pihole"]`, locked `pihole-2` (`.54`) as the mandatory first instance while `pihole-1` (`.53`) stays untouched under Helm, and documented the single expected `Recreate` rollout.

#### Permanent back-port

Back-ported to [plan.md](./plan.md#63-dual-pi-hole-pair-mandatory-pihole-2-first-container-rename-guard-hold-then-pihole-1-steps-20-and-21), [spec.md](./spec.md#pi-hole-pair-test-then-apply-gate-steps-20-and-21), and [test-plan.md](./test-plan.md#45-phase-3-dual-pi-hole-pair-test-then-apply-gate-steps-20-and-21). Status is `Closed (back-ported)`.

---

### FND-002 DEF-04 certificate violates AppProject infrastructure namespace boundary

| Field | Value |
| :--- | :--- |
| Date UTC | `2026-12-05` |
| Stage | `Pre-implementation` |
| Phase / Step / App | Phase 2, Step 6 (`cert-manager-config`) and Phase 3, Step 16 (`home-base`) |
| Severity | `High` |
| Related ledger row / Git SHA | Pre-cutover review at `26f2570` |

#### Gap against written docs

Initial drafts placed `Certificate/letsencrypt-certificate` (`DEF-04`) inside `infrastructure/configs/cert-manager-config/` under `AppProject/infrastructure`, which omits namespace `home` from its allowed `destinations`.

#### Observed symptom and evidence

`home/charts/cert-manager/templates/letsencrypt-certificate.yaml` omits `metadata.namespace`, so Helm deployed the `Certificate` into namespace `home`. Keeping it in `cert-manager-config` would cause Argo CD to reject the sync against `AppProject/infrastructure` destination rules.

#### Root cause

`AppProject/infrastructure` restricts destinations to infrastructure namespaces (`argocd`, `cert-manager`, `kube-system`, `longhorn-system`, `metallb-system`, `vault`, `vault-secrets-operator-system`) to isolate `home` workloads under `AppProject/apps`.

#### Resolution steps executed

Kept `AppProject/infrastructure` strictly excluding `home`, added a Phase 0 consumer audit for `Secret/letsencrypt-certificate-secret`, and routed the manifest to `apps/home-base/` (Step 16, `project: apps`) only if Phase 0 proves active consumption.

#### Permanent back-port

Back-ported to [spec.md](./spec.md#56-pre-migration-defects-to-remediate), [spec.md](./spec.md#62-infrastructure-companion-configs-wave-1), [plan.md](./plan.md#51-companion-configs-steps-1-through-7), [plan.md](./plan.md#62-shared-vault-base-and-stateful-kustomize-workloads-steps-16-through-19), and [test-plan.md](./test-plan.md#21-pre-flight-audit-checklist-and-pass-criteria). Status is `Closed (back-ported)`.

---

### FND-003 ApplicationSet ignoreDifferences and AppProject sync wave ordering

| Field | Value |
| :--- | :--- |
| Date UTC | `2026-12-05` |
| Stage | `Pre-implementation` |
| Phase / Step / App | Phase 1, Commit 0 (`bootstrap`) |
| Severity | `High` |
| Related ledger row / Git SHA | Pre-cutover review at `26f2570` |

#### Gap against written docs

Early bootstrap designs placed both `AppProject` and `ApplicationSet` manifests in Sync Wave `-1` and had no `templatePatch` mechanism in `infrastructure-controllers.yaml` to inject per-controller `ignoreDifferences` arrays (such as webhook `caBundle` drift for `metallb` and `cert-manager`).

#### Observed symptom and evidence

Reconciling `AppProject` and `ApplicationSet` in the same wave allows `ApplicationSet` generation to race ahead of `AppProject` registration. Plain `spec.template` Go templating with `missingkey=error` cannot render optional YAML lists cleanly without `templatePatch`.

#### Root cause

Argo CD evaluates sync waves strictly across direct children of `root-app`. Separating projects into Wave `-2` guarantees project registration before Wave `-1` generators run. `ApplicationSet` `templatePatch` supports `hasKey` and `toYaml` for structured `ignoreDifferences` lists.

#### Resolution steps executed

Assigned `argocd.argoproj.io/sync-wave: "-2"` to `infrastructure-project.yaml` and `apps-project.yaml`, kept Wave `-1` on all four `ApplicationSet`s, standardized `ignoreDifferences` in every controller `config.json` (defaulting to `[]`), and added a `templatePatch` block to `bootstrap/applicationsets/infrastructure-controllers.yaml`.

#### Permanent back-port

Back-ported to [plan.md](./plan.md#11-bootstrap-files-bootstrap), [plan.md](./plan.md#12-configjson-schemas), and [plan.md](./plan.md#13-applicationset-template-patterns-stage-1a-manual-sync). Status is `Closed (back-ported)`.

---

### FND-004 Rollback deletion order and architecture workflow auto-commit race

| Field | Value |
| :--- | :--- |
| Date UTC | `2026-12-05` |
| Stage | `Pre-implementation` |
| Phase / Step / App | Phases 2 and 3, Steps 1 through 21 (all apps) |
| Severity | `High` |
| Related ledger row / Git SHA | Pre-cutover review at `26f2570` |

#### Gap against written docs

Early rollback procedures deleted the Argo CD `Application` before reverting Git, and the step loop did not require regenerating `ARCHITECTURE.md` inside each step commit before pushing to `main`.

#### Observed symptom and evidence

Deleting `Application/<app>` while its `config.json` remains on `main` allows the running `ApplicationSet` controller to recreate the `Application` immediately. Separately, pushing a manifest commit without updating `ARCHITECTURE.md` causes [update-architecture.yml](../../.github/workflows/update-architecture.yml) to push an automated commit to `main`, making subsequent `git push` or `git revert` commands fail with non-fast-forward conflicts.

#### Root cause

The `ApplicationSet` Git files generator treats `main` as the source of truth and recreates any missing `Application` matching a committed `config.json`. GitHub Actions commits on `main` advance remote HEAD out of band whenever `ARCHITECTURE.md` is stale.

#### Resolution steps executed

Reversed rollback order across all docs so every revert runs `git pull --ff-only origin main && git revert <step-sha> --no-edit && git push origin main` before `argocd app delete <app> --cascade=false --yes || true`. Required running `python3 scripts/generate-architecture.py` and staging `ARCHITECTURE.md` inside every step commit.

#### Permanent back-port

Back-ported to [plan.md](./plan.md#4-standard-single-application-commit-loop-phases-2-and-3), [plan.md](./plan.md#9-master-rollback-reference), [spec.md](./spec.md#per-application-adoption-loop-phases-2-and-3), [test-plan.md](./test-plan.md#31-rollback-drill-procedure-on-traefik-config-step-1), and [execution-tracker.md](./execution-tracker.md#5-debugging-and-triage-workflow). Status is `Closed (back-ported)`.

---

### FND-005 Post-Phase-5 architecture synthesis drops Helm workload nodes and edges

| Field | Value |
| :--- | :--- |
| Date UTC | `2026-12-05` |
| Stage | `Pre-implementation` |
| Phase / Step / App | Phase 5, Commit B (`pihole-1`, `pihole-2`, `headlamp`) |
| Severity | `Medium` |
| Related ledger row / Git SHA | Pre-cutover review at `26f2570` |

#### Gap against written docs

Deleting `home/` in Phase 5 Commit B removes `home/Chart.yaml` and vendored chart archives, forcing [generate-architecture.py](../../scripts/generate-architecture.py) to rely on `synthesize_from_helm_values()`. Earlier versions of that helper omitted workload `Deployment` objects, Pi-hole `-web` Ingress backend names, and `ClusterRoleBinding/home-headlamp-admin`.

#### Observed symptom and evidence

Dry-run testing without `home/` dropped the `home-pihole-1`, `home-pihole-2`, and `home-headlamp` nodes, Pi-hole MetalLB VIP edges (`.53`, `.54`), DNS traffic edges, and Headlamp RBAC arrows from `ARCHITECTURE.md`.

#### Root cause

`synthesize_from_helm_values()` previously synthesized only `Service`, `PersistentVolumeClaim`, and `Ingress` resources using a generic backend service name, whereas the Mermaid topology builder expects `Deployment` and `ClusterRoleBinding` objects and `-web` Ingress backends for Pi-hole.

#### Resolution steps executed

Updated `synthesize_from_helm_values()` in [generate-architecture.py](../../scripts/generate-architecture.py) (lines 73 through 197) to synthesize low-priority `Deployment` objects for Pi-hole and Headlamp, `ClusterRoleBinding/home-headlamp-admin`, and `-web` Ingress backends for Pi-hole. Added an explicit Commit B regeneration check in [plan.md](./plan.md#8-phase-5-post-soak-retirement-and-stage-2-hardening).

#### Permanent back-port

Back-ported to [generate-architecture.py](../../scripts/generate-architecture.py), [plan.md](./plan.md#8-phase-5-post-soak-retirement-and-stage-2-hardening), and [test-plan.md](./test-plan.md#53-phase-5-commit-b-for-legacy-chart-removal-and-architecture-checks). Status is `Closed (back-ported)`.

---

### FND-006 Cert-manager OCI repoURL doubled with chart field in Argo CD v3.4.4

| Field | Value |
| :--- | :--- |
| Date UTC | `2026-12-05` |
| Stage | `Pre-implementation` |
| Phase / Step / App | Phase 2 / Step 9 / `cert-manager` |
| Severity | `High` |
| Related ledger row / Git SHA | SME review `B1` at `26f2570` |

#### Gap against written docs

Canonical `cert-manager` examples in `plan.md` and `spec.md` set `repoURL: oci://quay.io/jetstack/charts/cert-manager` alongside `chart: cert-manager`.

#### Observed symptom and evidence

In Argo CD v3.4.4 multi-source Helm-over-OCI, Argo CD appends `/<chart>` to `repoURL`, producing `.../cert-manager/cert-manager` (manifest unknown) or conflicting with native `oci://` artifact mode.

#### Root cause

Helm CLI takes a full chart URI (`oci://quay.io/jetstack/charts/cert-manager`), whereas Argo CD multi-source Helm-over-OCI takes the registry base (`quay.io/jetstack/charts` or `oci://quay.io/jetstack/charts`) paired with `chart: cert-manager`.

#### Resolution steps executed

Updated canonical examples and `AppProject/infrastructure` `sourceRepos` to the registry base (`quay.io/jetstack/charts` or live OCI base verified in Phase 0 `argocd repo list` and `kubectl get app cert-manager`).

#### Permanent back-port

Back-ported to [plan.md](./plan.md#12-configjson-schemas) and [spec.md](./spec.md#42-appproject-isolation). Status is `Closed (back-ported)`.

---

### FND-007 Pi-hole broken client-side fallback, double Recreate rollout, and 120s timeout on k3s HA

| Field | Value |
| :--- | :--- |
| Date UTC | `2026-12-05` |
| Stage | `Pre-implementation` |
| Phase / Step / App | Phase 3 / Steps 20, 21 / `pihole-2`, `pihole-1` |
| Severity | `Critical` |
| Related ledger row / Git SHA | SME review `B2` at `26f2570` |

#### Gap against written docs

`test-plan.md` retained a client-side apply fallback if SSA dry-run showed two containers, `plan.md` and `spec.md` stated one `Recreate` rollout, and `kubectl rollout status` used `--timeout=120s`.

#### Observed symptom and evidence

Helm does not write `kubectl.kubernetes.io/last-applied-configuration`, so client-side Strategic Merge Patch also merges `[pihole-2, pihole]`. In addition, `home/charts/pihole-2.36.0.tgz` sets `readinessProbe.initialDelaySeconds: 60`, so Pod termination plus k3s HA Longhorn RWO detach/reattach plus 60s readiness exceeds 120 seconds.

#### Root cause

Both `kubectl patch` and `argocd app sync` mutate `spec.template`, producing two `Recreate` rollouts, and k3s HA cross-node Longhorn RWO handoff needs more than 120 seconds.

#### Resolution steps executed

Removed the client-side apply fallback from `test-plan.md`, unified on the pre-sync container rename JSON patch, raised rollout timeouts to `--timeout=300s`, added Longhorn `VolumeAttachment` diagnostics and MetalLB ARP retry guidance, and documented two brief `Recreate` rollouts before the hold window.

#### Permanent back-port

Back-ported to [plan.md](./plan.md#63-dual-pi-hole-pair-mandatory-pihole-2-first-container-rename-guard-hold-then-pihole-1-steps-20-and-21), [test-plan.md](./test-plan.md#45-phase-3-dual-pi-hole-pair-test-then-apply-gate-steps-20-and-21), and [spec.md](./spec.md#7-cutover-and-safety-requirements). Status is `Closed (back-ported)`.

---

### FND-008 Execution tracker false-HALTed on planned rollouts and aged warnings

| Field | Value |
| :--- | :--- |
| Date UTC | `2026-12-05` |
| Stage | `Pre-implementation` |
| Phase / Step / App | Phases 2 and 3 / `scripts/track-migration-step.sh` |
| Severity | `High` |
| Related ledger row / Git SHA | SME review `B3` at `26f2570` |

#### Gap against written docs

`scripts/track-migration-step.sh` always failed (`exit 2`) on Pi-hole planned Pod replacement, failed on stale 60-minute cluster Warning events, and silently skipped Pod checks during `20-hold`.

#### Observed symptom and evidence

`check_pod_baseline` had no rollout opt-in, `check_events` had no pre-sync diff, and `20-hold` looked for a nonexistent `pods-baseline-home.txt`.

#### Root cause

The initial script assumed every step was zero-rollout and had no event diff baseline or explicit hold-window Pod baseline flag.

#### Resolution steps executed

Added `pre-events.txt` capture and aged-event filtering, `--allow-pod-rollout`, `--baseline-pods`, and `--baseline-events` to `scripts/track-migration-step.sh`, and verified all paths with local stubbed unit tests.

#### Permanent back-port

Back-ported to [track-migration-step.sh](../../scripts/track-migration-step.sh), [execution-tracker.md](./execution-tracker.md#capturing-a-step-bundle), [plan.md](./plan.md#63-dual-pi-hole-pair-mandatory-pihole-2-first-container-rename-guard-hold-then-pihole-1-steps-20-and-21), and [test-plan.md](./test-plan.md#45-phase-3-dual-pi-hole-pair-test-then-apply-gate-steps-20-and-21). Status is `Closed (back-ported)`.

---

### FND-009 Two-node Vault HA Raft quorum has zero fault tolerance

| Field | Value |
| :--- | :--- |
| Date UTC | `2026-12-05` |
| Stage | `Pre-implementation` |
| Phase / Step / App | Phase 2 / Step 12 / `vault` |
| Severity | `Critical` |
| Related ledger row / Git SHA | SME review `B4` at `26f2570` |

#### Gap against written docs

Step 12 only stopped on `volumeClaimTemplates`, storage, or seal diffs, without stopping on other `StatefulSet/vault` `spec.template` diffs or taking a Phase 0 Raft snapshot.

#### Observed symptom and evidence

With `server.ha.replicas: 2`, Raft quorum is 2 of 2 nodes. Any `spec.template` diff (label, annotation, env order, ConfigMap checksum) restarts `vault-1` and immediately drops quorum.

#### Root cause

Two-node Raft provides zero fault tolerance during rolling restarts and wedges if Shamir manual unsealing is active.

#### Resolution steps executed

Added Phase 0 `vault status`, `vault operator raft list-peers`, and `vault operator raft snapshot save` commands, and broadened Step 12 hard-stop to any `StatefulSet/vault` `spec.template` diff.

#### Permanent back-port

Back-ported to [plan.md](./plan.md#52-existing-wave-0-infrastructure-controllers-handoff-steps-8-through-12), [test-plan.md](./test-plan.md#43-phase-2-existing-wave-0-controller-handoffs-steps-8-through-12), and [spec.md](./spec.md#61-infrastructure-controllers-wave-0-and-wave-2). Status is `Closed (back-ported)`.

---

### FND-010 Verification script ERE escape bug and Phase 0 command contradictions

| Field | Value |
| :--- | :--- |
| Date UTC | `2026-12-05` |
| Stage | `Pre-implementation` |
| Phase / Step / App | Phase 0 and Verification / `test-plan.md`, `spec.md` |
| Severity | `Medium` |
| Related ledger row / Git SHA | SME review `B5` at `26f2570` |

#### Gap against written docs

`test-plan.md` used `"200\|301\|302"` in a Bash ERE check (fails even on HTTP 200) and still required `helm get values -a` for all six releases, while `spec.md` still required `curl -fsSI`.

#### Observed symptom and evidence

Bash `[[ "200" =~ ^(200\|301\|302)$ ]]` exits `1` because `\|` matches a literal pipe, Argo CD-managed Helm charts lack `sh.helm.release.v1.*` Secrets, and `curl -fsSI` exits `22` on auth-gated `401` and `403` endpoints.

#### Root cause

Earlier fixes applied to `plan.md` were not synchronized into `test-plan.md` and `spec.md`, and a Markdown table pipe escape leaked into a Bash code block.

#### Resolution steps executed

Changed `"200\|301\|302"` to `"200|301|302"`, aligned Phase 0 Helm exports in `test-plan.md` to loop over `helm list -A` without `-a`, and replaced `curl -fsSI` in `spec.md` with TLS-verifying HTTP status checks.

#### Permanent back-port

Back-ported to [test-plan.md](./test-plan.md#2-read-only-live-pre-flight-checks-for-phase-0), [test-plan.md](./test-plan.md#45-phase-3-dual-pi-hole-pair-test-then-apply-gate-steps-20-and-21), and [spec.md](./spec.md#8-acceptance-criteria-and-verification). Status is `Closed (back-ported)`.

---

## 6. Live implementation findings

Append `FND-011` and every subsequent live finding below in chronological order during Phases 0 through 5. Copy the template from Section 4 and add a matching row to Section 3 (`Summary index`) for every entry.

### FND-011 Node zack-node-03 NotReady, degraded Longhorn volumes, and Delete PV reclaim policy

| Field | Value |
| :--- | :--- |
| Date UTC | `2026-12-05` |
| Stage | `Live implementation` |
| Phase / Step / App | Phase 0 / Pre-flight / `zack-node-03`, `longhorn`, `vault` |
| Severity | `Critical` |
| Related ledger row / Git SHA | `phase-0` baseline row at `26f2570` |

#### Gap against written docs

The plan assumed all k3s HA nodes were `Ready`, Longhorn volumes were `healthy`, and fresh Longhorn snapshots could be taken cleanly before Phase 1.

#### Observed symptom and evidence

Phase 0 read-only audit (`~/.local/state/argocd-migration-backup/k3s-nodes.txt`, `longhorn-volumes.txt`, `pv-reclaim.txt`, `vault-0-status.txt`):
- `zack-node-03` (`192.168.1.13`, `control-plane,etcd`) is `NotReady`; `kubectl exec vault-0` fails with `502 Bad Gateway` dialing `192.168.1.13:10250`.
- All 9 Longhorn volumes (`6` in `home`, `3` in `vault`) report `ROBUSTNESS=degraded` (`data-vault-0` is `attaching/unknown`).
- All 9 Longhorn PVs report `RECLAIM=Delete`, and existing Longhorn snapshots are 35 to 142 days old (`READYTOUSE=false`).

#### Root cause

One of the three k3s HA nodes (`zack-node-03`) is offline or unreachable, reducing 3-node etcd and 3-node Vault Raft to 2/3 quorum (zero fault tolerance) and degrading Longhorn replica redundancy.

#### Resolution steps executed

Operator restarted `zack-node-03` (`192.168.1.13`). Verified all 3 k3s HA nodes `Ready`, all 9 Longhorn volumes `attached` and `healthy`, all 3 MetalLB speakers `4/4 Running`, and patched all 9 Longhorn PVs (`6` in `home`, `3` in `vault`) from `Delete` to `Retain`. Refreshed `~/.local/state/argocd-migration-backup/` against the healthy 3/3 cluster state.

#### Permanent back-port

Logged in `.audit/argocd-migration.tsv`. Status is `Closed (back-ported)`.

---

### FND-012 Live Vault runs 3 replicas with inline AWS KMS credentials in Helm values

| Field | Value |
| :--- | :--- |
| Date UTC | `2026-12-05` |
| Stage | `Live implementation` |
| Phase / Step / App | Phase 0 / Pre-flight / `vault` |
| Severity | `Critical` |
| Related ledger row / Git SHA | `phase-0` baseline row at `26f2570` |

#### Gap against written docs

`infrastructure/vault/application.yaml` and `spec.md` listed Vault as `replicas: 2` without Raft or `dataStorage` config.

#### Observed symptom and evidence

Live `values-vault.yaml` (audited with credentials redacted) and `existing-argocd-apps.yaml` show:
- Vault runs `replicas: 3`, `server.dataStorage.enabled: true` (`1Gi`, `longhorn`), `server.ha.raft.enabled: true`, and `seal "awskms"` with inline `access_key`, `secret_key`, and `kms_key_id` (`<REDACTED>`).
- Existing `Application/vault` is `OutOfSync` with `SyncError` because `infrastructure/vault/application.yaml` omitted `dataStorage` and `raft`, attempting to strip `volumeClaimTemplates: data` from `StatefulSet/vault`.

#### Root cause

Vault was bootstrapped with a local `vault-values.yaml` containing inline AWS KMS credentials that were never migrated to a Kubernetes Secret or reflected in `infrastructure/vault/application.yaml`.

#### Resolution steps executed

Confirmed `Application/vault` had `finalizers: null`, deleted `Application/vault` non-cascading, restored `ConfigMap/vault-config` directly in-memory from `helm get manifest vault -n vault` (`storage "raft"` and `seal "awskms"`), and restarted only `vault-0`. Verified all three Vault pods (`vault-0`, `vault-1`, `vault-2`) are `1/1 Running`, `Initialized: true`, `Sealed: false`, and synced at `Raft Committed Index: 52792` (zero restarts on `vault-1` and `vault-2`). Raw AWS KMS credentials remain out of Git.

#### Permanent back-port

Operator confirmed inline AWS KMS keys stay out of Git; `vault` Helm controller stays out-of-band (only `vault-config` Ingress and RBAC move to Argo CD). Status is `Closed (back-ported)`.

---

### FND-013 Live trust-manager, cert-manager OCI repoURL, DEF-04 unused, and argocd CLI config

| Field | Value |
| :--- | :--- |
| Date UTC | `2026-12-05` |
| Stage | `Live implementation` |
| Phase / Step / App | Phase 0 / Pre-flight / `cert-manager`, `trust-manager`, `argocd` |
| Severity | `Medium` |
| Related ledger row / Git SHA | `phase-0` baseline row at `26f2570` |

#### Gap against written docs

Four live environment facts needed Phase 0 confirmation before Phase 1:
1. `trust-manager` `v0.22.1` is deployed via Helm in `cert-manager` namespace (`helm-releases.txt`), so Step 9b (`trust-manager`) is confirmed needed if adopting all Helm releases.
2. Live `Application/cert-manager` is `Synced` and `Healthy` using `repoURL: oci://quay.io/jetstack/charts/cert-manager` paired with `chart: cert-manager` (`v1.20.2`), so `AppProject/infrastructure` must include `oci://quay.io/jetstack/charts/cert-manager` (plus `oci://quay.io/jetstack/charts/trust-manager` if Step 9b is adopted).
3. `DEF-04` (`letsencrypt-certificate-secret`) returned `NO_CONSUMERS` across all cluster resources and can be safely omitted.
4. `argocd repo list` and `argocd app list` returned `configmap "argocd-cm" not found` because the local `argocd` CLI is not yet logged in against `argocd.teegeedoubleyou.work` or scoped to `-n argocd` in `--core` mode.

#### Observed symptom and evidence

Captured in `~/.local/state/argocd-migration-backup/{helm-releases.txt,existing-argocd-apps.yaml,def04-consumers.txt,argocd-repos.txt,argocd-certs.yaml,argocd-tls-secret-meta.txt}`.

#### Root cause

Expected Phase 0 discovery of live cluster configuration that was not tracked in Git.

#### Resolution steps executed

Recorded for Phase 1 `AppProject/infrastructure` and local `argocd` CLI setup (`argocd login` or `kubectl config set-context --current --namespace=argocd` / `argocd --core`).

#### Permanent back-port

Included `oci://quay.io/jetstack/charts/cert-manager` and `oci://quay.io/jetstack/charts/trust-manager` in `AppProject/infrastructure` and scheduled `trust-manager` `v0.22.1` as Step 9b. Status is `Closed (back-ported)`.

---

### FND-014 Public HTTPS repo URL required for Argo CD and argocd-namespace kubeconfig for --core

| Field | Value |
| :--- | :--- |
| Date UTC | `2026-12-05` |
| Stage | `Live implementation` |
| Phase / Step / App | Phase 0 / Pre-flight / `argocd` |
| Severity | `High` |
| Related ledger row / Git SHA | `phase-0` baseline at `26f2570` |

#### Gap against written docs

`spec.md` and `plan.md` used SSH `git@github.com:zacktay/argocd-config.git` for Argo CD `repoURL`, and assumed bare `argocd app list` worked without namespace scoping.

#### Observed symptom and evidence

`kubectl get secrets -n argocd -l argocd.argoproj.io/secret-type=repository` returned zero Secrets, `git ls-remote https://github.com/zacktay/argocd-config.git HEAD` returned `26f2570`, and bare `argocd app list` failed with `configmap "argocd-cm" not found` because `~/.config/argocd/config` defaults to `--core` while `~/.kube/config` defaults to namespace `default`.

#### Root cause

Argo CD has no SSH private key Secret configured for GitHub, and `argocd --core` reads the namespace from the active kubeconfig context.

#### Resolution steps executed

Switched Argo CD `bootstrap/` manifests to `https://github.com/zacktay/argocd-config.git` (zero credentials needed) and created a dedicated `chmod 600` kubeconfig at `~/.local/state/argocd-migration-backup/argocd-kubeconfig` with `namespace: argocd` for `argocd --core` commands without altering `~/.kube/config`.

#### Permanent back-port

Applied in Phase 1 `bootstrap/` manifests (`https://github.com/zacktay/argocd-config.git`). Status is `Closed (back-ported)`.

---

### FND-015 VSO 1.4.0 stale SecretSynced column tripped tracker VSO regex

| Field | Value |
| :--- | :--- |
| Date UTC | `2026-12-05` |
| Stage | `Live implementation` |
| Phase / Step / App | Phase 2 / Step 1 / `track-migration-step.sh` |
| Severity | `Low` |
| Related ledger row / Git SHA | Step 1 `traefik-config` at `97b92d8` |

#### Gap against written docs

`scripts/track-migration-step.sh` matched any `False` token on `kubectl get vaultstaticsecret -A -o wide` rows.

#### Observed symptom and evidence

All four `VaultStaticSecret`s printed `SYNCED=False HEALTHY=True READY=True`. `kubectl describe vaultstaticsecret cloudflare-token -n cert-manager` showed `Healthy=True` and `Ready=True` updated at `2026-12-05T03:43:13Z` (after `vault-0` recovery), while `SecretSynced=False` kept its `2026-12-04T22:35:26Z` timestamp from when `zack-node-03` was down.

#### Root cause

VSO `1.4.0` updates `Healthy` and `Ready` conditions on recovery while `SecretSynced` can hold an older `False` transition timestamp until the next secret mutation.

#### Resolution steps executed

Updated `check_certs_and_vso()` in `scripts/track-migration-step.sh` to validate columns 4 (`HEALTHY`) and 5 (`READY`) directly (`$4 != "True" || $5 != "True"`) and re-ran `snapshot 01 traefik-config kube-system` cleanly (exit `0`).

#### Permanent back-port

Back-ported to [track-migration-step.sh](../../scripts/track-migration-step.sh). Status is `Closed (back-ported)`.

---

### FND-016 Argo CD v3.4.4 default argocd-cm excludes discovery.k8s.io/EndpointSlice

| Field | Value |
| :--- | :--- |
| Date UTC | `2026-12-05` |
| Stage | `Live implementation` |
| Phase / Step / App | Phase 3 / Steps 14 and 18 / `reverse-proxy`, `bookstack` |
| Severity | `Medium` |
| Related ledger row / Git SHA | Commits `d1a6e49` (`reverse-proxy`) and `84be33d` (`bookstack`) |

#### Gap against written docs

`spec.md` and `plan.md` assumed Argo CD `v3.4.4` reconciles `discovery.k8s.io/EndpointSlice` manifests by default.

#### Observed symptom and evidence

`argocd app list --core` reported `ExcludedResourceWarning(5)` on `reverse-proxy` and `ExcludedResourceWarning` on `bookstack`. Inspecting `argocd-cm.yaml` showed `resource.exclusions` lists `apiGroups: ['', discovery.k8s.io]` and `kinds: [Endpoints, EndpointSlice]`.

#### Root cause

Argo CD v3 defaults `argocd-cm` `resource.exclusions` to ignore `Endpoints` and `EndpointSlice` to reduce watch noise on large clusters.

#### Resolution steps executed

With operator approval, backed up `argocd-cm` to `~/.local/state/argocd-migration-backup/argocd-cm-pre-fnd016.yaml` and patched `argocd-cm` `resource.exclusions` to remove `discovery.k8s.io` / `EndpointSlice` while keeping `Endpoints` excluded. Hard-refresh cleared all `ExcludedResourceWarning` conditions. Added explicit `conditions: {}` to `endpoints[0]` in all 6 `EndpointSlice` manifests (`apps/bookstack/mysql-external.yaml` and `apps/reverse-proxy/{plex,proxmox,synology,unifi,wireguard}.yaml`) to match Kubernetes API server defaulting, synced both apps to `Synced / Healthy`, and re-verified all 6 HTTPS endpoints (`SSL_VERIFY=0`).

#### Permanent back-port

Applied to live `ConfigMap/argocd-cm` and committed in `apps/bookstack/mysql-external.yaml` and `apps/reverse-proxy/*.yaml`. Status is `Closed (back-ported)`.

---

### FND-017 Dry-run List wrapping and benign Recreate termination probe warning on Step 20

| Field | Value |
| :--- | :--- |
| Date UTC | `2026-12-05` |
| Stage | `Live implementation` |
| Phase / Step / App | Phase 3 / Step 20 / `pihole-2`, `track-migration-step.sh` |
| Severity | `Low` |
| Related ledger row / Git SHA | Step 20 `pihole-2` at `1bf6603` |

#### Gap against written docs

Two verification edge cases surfaced during Step 20:
1. The live SSA dry-run assertion in `plan.md` iterated `yaml.safe_load_all(sys.stdin)` directly for `d.get("kind") == "Deployment"`, without unwrapping `kind: List` or asserting `found == True`.
2. `track-migration-step.sh snapshot --allow-pod-rollout` flagged a benign `Warning Unhealthy` (`Readiness probe errored ... context canceled`) emitted on the terminating old Pod during the planned `Recreate` rollout.

#### Observed symptom and evidence

1. First dry-run invocation exited `0` without printing `Dry-run containers:` because `kubectl apply --server-side --dry-run=server -o yaml` emits a `kind: List` object (`items: [...]`).
2. Post-sync snapshot `~/.local/state/argocd-migration-backup/steps/20-pihole-2/` exited `2` solely on `Warning Unhealthy pod/home-pihole-2-5b68b68969-w6lrh Readiness probe errored and resulted in unknown state: rpc error: code = Canceled desc = context canceled`, while the replacement Pod `home-pihole-2-b8dc6664-qw4np` had zero warnings and zero restarts.

#### Root cause

`kubectl apply -o yaml` emits a single `List` manifest when given multi-document stdin, and kubelet cancels any in-flight readiness probe with `context canceled` when terminating a `Recreate` Pod.

#### Resolution steps executed

Re-ran the dry-run assertion unwrapping `items` and asserting `found == True`, confirming `Dry-run containers: ['pihole']`. Verified `home-pihole-2-b8dc6664-qw4np` (`1/1 Running`, `0` restarts), UDP/TCP/external DNS on `192.168.1.54`, HTTPS `/admin/login` (`200`, `SSL_VERIFY=0`), original PV `pvc-7a939ad8-fc1e-43a4-a173-157ebbf98295` with `Prune=false`, and zero errors in FTL startup logs.

#### Permanent back-port

Applied the `kind: List` unwrap on Step 21 (`pihole-1`) and back-ported `--force-conflicts`, `kind: List` unwrapping, and `assert found` to [plan.md](./plan.md#63-dual-pi-hole-pair-mandatory-pihole-2-first-container-rename-guard-hold-then-pihole-1-steps-20-and-21) and [test-plan.md](./test-plan.md#45-phase-3-dual-pi-hole-pair-test-then-apply-gate-steps-20-and-21). Status is `Closed (back-ported)`.

---

### FND-018 Git files generator glob apps/*/config.json matched nested apps/pihole/*/config.json

| Field | Value |
| :--- | :--- |
| Date UTC | `2026-12-05` |
| Stage | `Live implementation` |
| Phase / Step / App | Phase 3 / Steps 20 and 21 / `home-kustomize-apps`, `root-app` |
| Severity | `High` |
| Related ledger row / Git SHA | Steps 20 and 21 (`1bf6603`, `66fe62a`) |

#### Gap against written docs

`spec.md` and `plan.md` assumed `apps/*/config.json` in `home-kustomize-apps` only matches single-depth directories under `apps/` and does not match two-level paths under `apps/pihole/pihole-*/config.json`.

#### Observed symptom and evidence

After adopting `pihole-2` and `pihole-1`, `argocd app list --core` reported `argocd/root-app` as `Degraded`. `kubectl describe applicationset home-kustomize-apps -n argocd` showed `ErrorOccurred: error while wrapping using MutateFn: Object argocd/pihole-2 is already owned by another ApplicationSet controller home-helm-apps`.

#### Root cause

Argo CD `v3.4.4` Git `files` generator glob matching treats `*` as matching path separators across nested subdirectories, so `apps/*/config.json` matched `apps/pihole/pihole-1/config.json` and `apps/pihole/pihole-2/config.json` and attempted to claim both `Application` objects already owned by `home-helm-apps`.

#### Resolution steps executed

Added `{ path: apps/pihole/*/config.json, exclude: true }` to `spec.generators[].git.files` in `bootstrap/applicationsets/home-kustomize-apps.yaml`, synced `root-app`, and verified `home-kustomize-apps` and `root-app` returned to `Synced` and `Healthy` with zero ownership collisions.

#### Permanent back-port

Committed in [home-kustomize-apps.yaml](../../bootstrap/applicationsets/home-kustomize-apps.yaml). Status is `Closed (back-ported)`.

---

## 7. Post-migration review checklist

Run this five-step audit after Phase 5 Commit B passes CI and final runtime checks, before declaring the migration closed.

1. **Reconcile ledger anomalies and reverts against Section 3.** Run the command below and confirm every `anomaly` or `revert` row in `.audit/argocd-migration.tsv` maps to an `FND-NNN` entry in this file.

```bash
awk -F'\t' 'NR==1 || $5=="anomaly" || $5=="revert"' .audit/argocd-migration.tsv | column -s $'\t' -t
```

2. **Audit all open or unback-ported findings.** Review every row in Section 3 whose `Status` is `Open` or `Resolved (back-port pending)`. Either land the permanent fix in the target `.md` file or script now, or record explicit operator sign-off if deferred to Phase 6.
3. **Re-run static validation after final doc and script back-ports.** Confirm every modified manifest, script, and architecture file passes local checks.

```bash
python3 scripts/generate-architecture.py --check
```

4. **Verify secret hygiene across `findings-log.md`.** Scan this file for private key headers, Vault tokens, or accidental credential dumps before committing the final log.

```bash
grep -nEi -e '-----BEGIN .*PRIVATE KEY-----|hvs\.[A-Za-z0-9]{20,}|api_token[[:space:]]*[:=]|client_secret[[:space:]]*[:=]|password[[:space:]]*[:=][[:space:]]*[^<[:space:]]' specs/argocd_migration/findings-log.md | grep -v 'grep -nEi' || echo "OK: no secret patterns detected"
```

5. **Close the log.** Update every verified row in Section 3 and its corresponding entry in Section 6 to `Closed (back-ported)` and commit `specs/argocd_migration/findings-log.md` alongside any final Phase 5 documentation cleanup.

---

## 8. Kickoff prompt template for launching the findings scribe agent

Paste the prompt below when launching the live findings scribe agent alongside the executor agent and the execution tracker agent at the start of Phase 0.

```text
Role: Live Implementation Findings Scribe (strictly documentation-only) for the Argo CD v3.4.4 homelab migration.

Read these repository files before doing anything else:
- /mnt/secondary/projects/argocd-config/specs/argocd_migration/spec.md
- /mnt/secondary/projects/argocd-config/specs/argocd_migration/plan.md
- /mnt/secondary/projects/argocd-config/specs/argocd_migration/test-plan.md
- /mnt/secondary/projects/argocd-config/specs/argocd_migration/execution-tracker.md
- /mnt/secondary/projects/argocd-config/specs/argocd_migration/findings-log.md

Hard boundaries:
1. You are strictly documentation-only. Never mutate the Kubernetes cluster, Argo CD, or Helm.
2. Forbidden commands: kubectl apply/delete/patch/edit/scale/rollout/exec, helm install/upgrade/uninstall/rollback, argocd app sync/delete/rollback/set/patch, and any edit to live workload manifests under bootstrap/, infrastructure/, apps/, or home/.
3. Never run git push or git revert on main without explicit operator instruction.
4. Enforce secret hygiene: never paste Kubernetes Secret values, base64 payloads, Vault tokens, TLS private keys, API tokens, or passwords into findings-log.md. Redact sensitive values as <REDACTED> and cite local paths under ~/.local/state/argocd-migration-backup/steps/ instead of copying backup files into Git.

Continuous recording loop across Phases 0 through 5:
1. Watch executor reports, new anomaly or revert rows in .audit/argocd-migration.tsv, and forensic bundles under ~/.local/state/argocd-migration-backup/steps/<step>-<app>/.
2. Open a new FND-NNN entry (starting at FND-011) in findings-log.md Section 6 and add a matching row to Section 3 whenever ANY of these occurs:
   - A live command output or argocd app diff diverges from spec.md, plan.md, or test-plan.md.
   - An undocumented prerequisite, manual patch, RBAC rule, k3s HA quirk, or ignoreDifferences entry is needed.
   - A verification check gives a false positive or false negative, or requires an unexpected workaround.
   - A step triggers an execution tracker HALT (anomaly) or a rollback (revert).
3. Use the exact Section 4 template (Metadata table, Gap against written docs, Observed symptom and evidence, Root cause, Resolution steps executed, Permanent back-port).
4. Keep every entry updated as resolution progresses from Open to Resolved (back-port pending) to Closed (back-ported).
5. At the end of Phase 5, run the Section 7 Post-migration review checklist and report any finding that still needs a permanent doc or script back-port before the migration closes.

First action: confirm findings-log.md shows FND-001 through FND-010 closed, confirm the next available ID is FND-011, and wait for the first Phase 0 report from the executor or tracker.
```
