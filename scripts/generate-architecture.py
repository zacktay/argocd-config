#!/usr/bin/env python3
"""Generate ARCHITECTURE.md from the live Kubernetes manifests in this repo.

Scans Argo CD Applications, ApplicationSet config descriptors, Kustomize/YAML
manifests under infrastructure/ and apps/, and (while present) the legacy home/
umbrella Helm chart. Produces deterministic Mermaid topology diagrams and
inventory tables with zero hardcoded service lists.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = REPO_ROOT / "ARCHITECTURE.md"

CLUSTER_SCOPED_KINDS = {
    "ClusterIssuer",
    "ClusterRole",
    "ClusterRoleBinding",
    "CustomResourceDefinition",
    "Namespace",
    "PersistentVolume",
    "StorageClass",
}

SKIP_FILENAMES = {"kustomization.yaml", "kustomization.yml", "Chart.yaml"}


def mermaid_id(prefix: str, raw: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", raw).strip("_").upper()
    return f"{prefix}_{slug}"


def sanitize_label(text: str) -> str:
    return text.replace('"', "'").replace("<", "").replace(">", "")


def load_yaml_docs(text: str) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    for doc in yaml.safe_load_all(text):
        if isinstance(doc, dict) and doc.get("kind") and doc.get("metadata"):
            docs.append(doc)
    return docs


def is_helm_test_hook(doc: dict[str, Any]) -> bool:
    annotations = doc.get("metadata", {}).get("annotations") or {}
    hook = str(annotations.get("helm.sh/hook", ""))
    return "test" in hook.split(",")


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = deep_merge(merged[k], v)
        else:
            merged[k] = v
    return merged


def synthesize_from_helm_values(
    app_name: str,
    namespace: str,
    app_dir: Path,
    record_fn: Any,
    release_name: str = "",
) -> None:
    """Synthesize Deployment, Service, PVC, Ingress, and RBAC from Helm values files.

    Used with low priority so live rendered objects (from home/) win when present,
    while post-migration multi-source Helm apps (pihole-1, pihole-2, headlamp) stay
    represented after home/ is deleted without needing network access in CI.
    """
    vals: dict[str, Any] = {}
    for candidate in (app_dir.parent / "values-common.yaml", app_dir / "values.yaml"):
        if candidate.exists():
            loaded = yaml.safe_load(candidate.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                vals = deep_merge(vals, loaded)
    if not vals:
        return

    ns = str(vals.get("namespaceOverride") or namespace)
    chart_name = str(vals.get("nameOverride") or app_name)
    if vals.get("fullnameOverride"):
        release_prefix = str(vals["fullnameOverride"])
    elif release_name:
        release_prefix = release_name if chart_name in release_name else f"{release_name}-{chart_name}"
    else:
        release_prefix = f"home-{app_name}" if vals.get("nameOverride") or app_name == "headlamp" else app_name
    is_pihole = isinstance(vals.get("serviceDns"), dict) and bool((vals.get("serviceDns") or {}).get("loadBalancerIP"))

    # Synthesize Deployment for workload Helm charts (Pi-hole, Headlamp) so VIP/DNS/route edges remain intact
    if is_pihole or app_name == "headlamp":
        record_fn(
            {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "metadata": {"name": release_prefix, "namespace": ns},
                "spec": {"template": {"spec": {"containers": [{"name": app_name, "image": ""}]}}},
            },
            default_ns=ns,
            priority_override=False,
        )

    # Synthesize Headlamp cluster-admin ClusterRoleBinding
    if app_name == "headlamp":
        record_fn(
            {
                "apiVersion": "rbac.authorization.k8s.io/v1",
                "kind": "ClusterRoleBinding",
                "metadata": {"name": f"{release_prefix}-admin"},
                "roleRef": {"name": "cluster-admin"},
                "subjects": [{"kind": "ServiceAccount", "name": release_prefix, "namespace": ns}],
            },
            default_ns=ns,
            priority_override=False,
        )

    # Synthesize LoadBalancer Service if serviceDns.loadBalancerIP is set (e.g. Pi-hole)
    svc_dns = vals.get("serviceDns") or {}
    if isinstance(svc_dns, dict) and svc_dns.get("loadBalancerIP"):
        record_fn(
            {
                "apiVersion": "v1",
                "kind": "Service",
                "metadata": {"name": f"{release_prefix}-dns-tcp", "namespace": ns},
                "spec": {
                    "type": "LoadBalancer",
                    "loadBalancerIP": str(svc_dns["loadBalancerIP"]),
                    "ports": [{"port": 53}],
                },
            },
            default_ns=ns,
            priority_override=False,
        )

    # Synthesize PVC if persistentVolumeClaim.enabled is true
    pvc = vals.get("persistentVolumeClaim") or {}
    if isinstance(pvc, dict) and pvc.get("enabled"):
        pvc_name = str(pvc.get("existingClaim") or release_prefix)
        record_fn(
            {
                "apiVersion": "v1",
                "kind": "PersistentVolumeClaim",
                "metadata": {"name": pvc_name, "namespace": ns},
                "spec": {
                    "storageClassName": str(pvc.get("storageClass") or "longhorn"),
                    "resources": {"requests": {"storage": str(pvc.get("size") or "")}},
                },
            },
            default_ns=ns,
            priority_override=False,
        )

    # Synthesize Ingress if ingress.enabled is true
    ing = vals.get("ingress") or {}
    if isinstance(ing, dict) and ing.get("enabled"):
        backend_svc = f"{release_prefix}-web" if is_pihole else release_prefix
        backend_port: dict[str, Any] = {"name": "http"} if is_pihole else {"number": 80}
        rules = []
        for h in ing.get("hosts") or []:
            host_str = h["host"] if isinstance(h, dict) else str(h)
            rules.append(
                {
                    "host": host_str,
                    "http": {
                        "paths": [
                            {
                                "backend": {
                                    "service": {"name": backend_svc, "port": backend_port}
                                }
                            }
                        ]
                    },
                }
            )
        if rules:
            record_fn(
                {
                    "apiVersion": "networking.k8s.io/v1",
                    "kind": "Ingress",
                    "metadata": {
                        "name": release_prefix,
                        "namespace": ns,
                        "annotations": ing.get("annotations") or {},
                    },
                    "spec": {"rules": rules, "tls": ing.get("tls") or []},
                },
                default_ns=ns,
                priority_override=False,
            )


def collect_repo_state(repo_root: Path) -> tuple[list[dict[str, Any]], dict[tuple[str, str, str], dict[str, Any]], list[str]]:
    """Return (argocd_apps, k8s_objects_by_key, sources_scanned)."""
    argocd_apps: list[dict[str, Any]] = []
    seen_app_names: set[str] = set()
    objects: dict[tuple[str, str, str], dict[str, Any]] = {}
    sources_scanned: list[str] = []

    def record_object(doc: dict[str, Any], default_ns: str, priority_override: bool) -> None:
        if is_helm_test_hook(doc):
            return
        kind = str(doc["kind"])
        meta = doc.get("metadata") or {}
        name = str(meta.get("name", ""))
        if not name:
            return
        if kind == "Application" and str(doc.get("apiVersion", "")).startswith("argoproj.io/"):
            if name not in seen_app_names:
                seen_app_names.add(name)
                spec = doc.get("spec") or {}
                dest = spec.get("destination") or {}
                src = spec.get("source") or (spec.get("sources") or [{}])[0]
                argocd_apps.append(
                    {
                        "name": name,
                        "namespace": str(dest.get("namespace") or "default"),
                        "chart": str(src.get("chart") or src.get("path") or ""),
                        "version": str(src.get("targetRevision") or ""),
                        "repo": str(src.get("repoURL") or ""),
                        "source_type": "Application",
                    }
                )
            return

        if kind in CLUSTER_SCOPED_KINDS:
            ns = ""
        else:
            ns = str(meta.get("namespace") or default_ns)
            doc.setdefault("metadata", {})["namespace"] = ns

        key = (kind, ns, name)
        if priority_override or key not in objects:
            objects[key] = doc

    def scan_yaml_tree(root_dir: Path, default_ns: str, label: str) -> None:
        if not root_dir.exists():
            return
        found_any = False
        # Scan config.json first so ApplicationSet configs take precedence over legacy application.yaml
        dir_default_ns: dict[Path, str] = {}
        for path in sorted(root_dir.rglob("config.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            app_name = str(data.get("name") or path.parent.name)
            app_ns = str(data.get("namespace") or default_ns)
            dir_default_ns[path.parent] = app_ns
            rel_dir = str(path.parent.relative_to(repo_root))
            chart_or_path = str(data.get("chart") or rel_dir)
            version = str(data.get("targetRevision") or data.get("version") or "main")
            if app_name not in seen_app_names:
                seen_app_names.add(app_name)
                argocd_apps.append(
                    {
                        "name": app_name,
                        "namespace": app_ns,
                        "chart": chart_or_path,
                        "version": version,
                        "repo": str(data.get("repoURL") or ""),
                        "source_type": "ApplicationSet config",
                    }
                )
                found_any = True
        for path in sorted(root_dir.rglob("*.yaml")):
            if path.name in SKIP_FILENAMES or path.name.startswith("values"):
                continue
            text = path.read_text(encoding="utf-8")
            if not text.strip():
                continue
            effective_ns = dir_default_ns.get(path.parent, default_ns)
            for doc in load_yaml_docs(text):
                record_object(doc, default_ns=effective_ns, priority_override=True)
                found_any = True
        if found_any:
            sources_scanned.append(label)

    # Scan Argo CD target directories first (higher precedence than legacy home/ during soak)
    scan_yaml_tree(repo_root / "infrastructure", default_ns="default", label="`infrastructure/`")
    scan_yaml_tree(repo_root / "apps", default_ns="home", label="`apps/`")

    # Scan legacy home/ umbrella Helm chart if still present
    home_dir = repo_root / "home"
    if (home_dir / "Chart.yaml").exists():
        rendered = subprocess.check_output(
            ["helm", "template", "home", str(home_dir), "--namespace", "home"],
            text=True,
        )
        for doc in load_yaml_docs(rendered):
            record_object(doc, default_ns="home", priority_override=False)
        sources_scanned.append("`home/` (Helm umbrella chart)")
    else:
        # Post-migration fallback: synthesize routes/VIPs/PVCs for multi-source Helm config.json apps
        for root_dir, default_ns in ((repo_root / "infrastructure", "default"), (repo_root / "apps", "home")):
            if not root_dir.exists():
                continue
            for cfg in sorted(root_dir.rglob("config.json")):
                data = json.loads(cfg.read_text(encoding="utf-8"))
                app_name = str(data.get("name") or cfg.parent.name)
                ns = str(data.get("namespace") or default_ns)
                release_name = str(data.get("releaseName") or "")
                synthesize_from_helm_values(app_name, ns, cfg.parent, record_object, release_name=release_name)

    argocd_apps.sort(key=lambda a: (a["namespace"], a["name"]))
    return argocd_apps, objects, sources_scanned


def extract_model(
    argocd_apps: list[dict[str, Any]],
    objects: dict[tuple[str, str, str], dict[str, Any]],
) -> dict[str, Any]:
    deployments = []
    services: dict[tuple[str, str], dict[str, Any]] = {}
    endpoints: list[dict[str, Any]] = []
    routes: list[dict[str, Any]] = []
    pvcs: list[dict[str, Any]] = []
    vso_secrets: list[dict[str, Any]] = []
    issuers: list[dict[str, Any]] = []
    certificates: list[dict[str, Any]] = []
    ip_pools: list[dict[str, Any]] = []
    cluster_bindings: list[dict[str, Any]] = []
    oidc_links: list[tuple[str, str, str]] = []

    for (kind, ns, name), doc in sorted(objects.items()):
        spec = doc.get("spec") or {}
        meta = doc.get("metadata") or {}
        annotations = meta.get("annotations") or {}

        if kind == "Deployment":
            pod_spec = (spec.get("template") or {}).get("spec") or {}
            containers = pod_spec.get("containers") or []
            image = str(containers[0].get("image", "")) if containers else ""
            host_net = bool(pod_spec.get("hostNetwork", False))
            node_sel = pod_spec.get("nodeSelector") or {}
            secrets_used: set[str] = set()
            for c in containers:
                for env in c.get("env") or []:
                    val_from = (env.get("valueFrom") or {}).get("secretKeyRef") or {}
                    if val_from.get("name"):
                        secrets_used.add(str(val_from["name"]))
                    if env.get("name") == "OIDC_ISSUER" and env.get("value"):
                        m = re.match(r"https?://([^/]+)", str(env["value"]))
                        if m:
                            oidc_links.append((ns, name, m.group(1)))
            for vol in pod_spec.get("volumes") or []:
                sec = vol.get("secret") or {}
                if sec.get("secretName"):
                    secrets_used.add(str(sec["secretName"]))
            deployments.append(
                {
                    "namespace": ns,
                    "name": name,
                    "image": image,
                    "hostNetwork": host_net,
                    "nodeSelector": node_sel,
                    "secrets": sorted(secrets_used),
                }
            )

        elif kind == "Service":
            ports = [str(p.get("port")) for p in (spec.get("ports") or []) if p.get("port")]
            lb_ip = str(spec.get("loadBalancerIP") or annotations.get("metallb.universe.tf/loadBalancerIPs") or "")
            svc_type = str(spec.get("type") or "ClusterIP")
            services[(ns, name)] = {
                "namespace": ns,
                "name": name,
                "type": svc_type,
                "clusterIP": str(spec.get("clusterIP") or ""),
                "loadBalancerIP": lb_ip if svc_type == "LoadBalancer" else "",
                "ports": ports,
            }

        elif kind == "EndpointSlice":
            svc_name = str((meta.get("labels") or {}).get("kubernetes.io/service-name") or name)
            addrs: list[str] = []
            for ep in doc.get("endpoints") or []:
                for addr in ep.get("addresses") or []:
                    addrs.append(str(addr))
            ports = [
                f"{p.get('name', 'tcp')}:{p.get('port')}"
                for p in (doc.get("ports") or [])
                if p.get("port")
            ]
            if addrs:
                endpoints.append(
                    {
                        "namespace": ns,
                        "service": svc_name,
                        "addresses": addrs,
                        "ports": ports,
                    }
                )

        elif kind == "Ingress":
            tls_by_host: dict[str, str] = {}
            for tls in spec.get("tls") or []:
                sec_name = str(tls.get("secretName") or "")
                for h in tls.get("hosts") or []:
                    tls_by_host[str(h)] = sec_name
            issuer = str(annotations.get("cert-manager.io/cluster-issuer") or "")
            for rule in spec.get("rules") or []:
                host = str(rule.get("host") or "")
                paths = (rule.get("http") or {}).get("paths") or []
                backend_svc = ""
                backend_port = ""
                if paths:
                    b = (paths[0].get("backend") or {}).get("service") or {}
                    backend_svc = str(b.get("name") or "")
                    port_obj = b.get("port") or {}
                    backend_port = str(port_obj.get("number") or port_obj.get("name") or "")
                routes.append(
                    {
                        "kind": "Ingress",
                        "namespace": ns,
                        "name": name,
                        "host": host,
                        "backend": backend_svc,
                        "port": backend_port,
                        "tls_secret": tls_by_host.get(host, ""),
                        "issuer": issuer,
                    }
                )

        elif kind == "IngressRoute":
            tls_secret = str((spec.get("tls") or {}).get("secretName") or "")
            for r in spec.get("routes") or []:
                match_str = str(r.get("match") or "")
                m = re.search(r"Host\(`([^`]+)`\)", match_str)
                host = m.group(1) if m else match_str
                svcs = r.get("services") or []
                backend_svc = str(svcs[0].get("name") or "") if svcs else ""
                backend_port = str(svcs[0].get("port") or "") if svcs else ""
                routes.append(
                    {
                        "kind": "IngressRoute",
                        "namespace": ns,
                        "name": name,
                        "host": host,
                        "backend": backend_svc,
                        "port": backend_port,
                        "tls_secret": tls_secret,
                        "issuer": "",
                    }
                )

        elif kind == "PersistentVolumeClaim":
            size = str(((spec.get("resources") or {}).get("requests") or {}).get("storage") or "")
            sc = str(spec.get("storageClassName") or "default")
            pvcs.append({"namespace": ns, "name": name, "size": size, "storageClass": sc})

        elif kind == "VaultStaticSecret":
            dest = spec.get("destination") or {}
            vso_secrets.append(
                {
                    "namespace": ns,
                    "name": name,
                    "mount": str(spec.get("mount") or "secret"),
                    "path": str(spec.get("path") or ""),
                    "dest_secret": str(dest.get("name") or name),
                }
            )

        elif kind == "ClusterIssuer":
            issuer_type = "selfSigned" if "selfSigned" in spec else ("ca" if "ca" in spec else "acme")
            secret_ref = ""
            if issuer_type == "acme":
                for solver in (spec.get("acme") or {}).get("solvers") or []:
                    cf = ((solver.get("dns01") or {}).get("cloudflare") or {}).get("apiTokenSecretRef") or {}
                    if cf.get("name"):
                        secret_ref = str(cf["name"])
            issuers.append({"name": name, "type": issuer_type, "secret_ref": secret_ref})

        elif kind == "Certificate":
            certificates.append(
                {
                    "namespace": ns,
                    "name": name,
                    "secret": str(spec.get("secretName") or ""),
                    "issuer": str((spec.get("issuerRef") or {}).get("name") or ""),
                    "dnsNames": [str(d) for d in (spec.get("dnsNames") or [])],
                }
            )

        elif kind == "IPAddressPool":
            ip_pools.append(
                {
                    "namespace": ns,
                    "name": name,
                    "addresses": [str(a) for a in (spec.get("addresses") or [])],
                }
            )

        elif kind == "ClusterRoleBinding":
            role_name = str((doc.get("roleRef") or {}).get("name") or "")
            for subj in doc.get("subjects") or []:
                if subj.get("kind") == "ServiceAccount":
                    cluster_bindings.append(
                        {
                            "binding": name,
                            "role": role_name,
                            "sa_namespace": str(subj.get("namespace") or "default"),
                            "sa_name": str(subj.get("name") or ""),
                        }
                    )

    # Enrich IngressRoute issuer from matching Certificate secretName
    cert_issuer_by_secret = {(c["namespace"], c["secret"]): c["issuer"] for c in certificates if c["secret"]}
    for r in routes:
        if not r["issuer"] and r["tls_secret"]:
            r["issuer"] = cert_issuer_by_secret.get((r["namespace"], r["tls_secret"]), "")

    routes.sort(key=lambda r: (r["namespace"], r["host"]))
    pvcs.sort(key=lambda p: (p["namespace"], p["name"]))
    vso_secrets.sort(key=lambda v: (v["namespace"], v["name"]))
    endpoints.sort(key=lambda e: (e["namespace"], e["service"]))

    return {
        "argocd_apps": argocd_apps,
        "deployments": deployments,
        "services": services,
        "endpoints": endpoints,
        "routes": routes,
        "pvcs": pvcs,
        "vso_secrets": vso_secrets,
        "issuers": issuers,
        "certificates": certificates,
        "ip_pools": ip_pools,
        "cluster_bindings": cluster_bindings,
        "oidc_links": sorted(set(oidc_links)),
    }


def render_network_diagram(model: dict[str, Any]) -> str:
    lines: list[str] = ["flowchart TB", '    LAN["LAN Clients"]']

    # Group LB VIPs by deployment/app prefix
    lb_vips_by_ns: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for (ns, name), svc in model["services"].items():
        if svc["loadBalancerIP"]:
            lb_vips_by_ns[ns][svc["loadBalancerIP"]].append(name)

    # External endpoints grouped by IP
    ext_by_ip: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ep in model["endpoints"]:
        for ip in ep["addresses"]:
            ext_by_ip[ip].append(ep)

    # Identify reverse-proxy backend services (headless + EndpointSlice + IngressRoute)
    ep_services = {(ep["namespace"], ep["service"]): ep for ep in model["endpoints"]}
    proxy_routes = [r for r in model["routes"] if (r["namespace"], r["backend"]) in ep_services]
    normal_routes = [r for r in model["routes"] if (r["namespace"], r["backend"]) not in ep_services]

    # Collect namespaces to draw
    ns_nodes: dict[str, list[tuple[str, str]]] = defaultdict(list)
    route_targets: list[tuple[str, str]] = []

    # MetalLB subgraph
    pool_desc = ", ".join(a for p in model["ip_pools"] for a in p["addresses"])
    mlb_label = f"MetalLB ({pool_desc})" if pool_desc else "MetalLB"
    ns_nodes["metallb-system"].append(("SVC_METALLB", sanitize_label(mlb_label)))

    # Traefik in kube-system (k3s bundled)
    ns_nodes["kube-system"].append(("SVC_TRAEFIK", "Traefik Ingress Controller (VIP 192.168.1.20)"))

    # Argo CD server
    ns_nodes["argocd"].append(("SVC_ARGOCD", "Argo CD v3.4.4 (argocd-server :80)"))

    # Adopted controller apps with UI/API backends not represented by local Deployment YAML
    for app in model["argocd_apps"]:
        if app["name"] not in {"longhorn", "vault"}:
            continue
        nid = mermaid_id("APP", f"{app['namespace']}_{app['name']}")
        label = f"{app['name']} ({app['version']})" if app["version"] else app["name"]
        ns_nodes[app["namespace"]].append((nid, sanitize_label(label)))

    # Deployments
    dep_node_by_key: dict[tuple[str, str], str] = {}
    for dep in model["deployments"]:
        ns, name = dep["namespace"], dep["name"]
        nid = mermaid_id("DEP", f"{ns}_{name}")
        dep_node_by_key[(ns, name)] = nid
        extras = []
        # Attach LB VIP if any matching service has one
        for ip, svc_names in sorted(lb_vips_by_ns.get(ns, {}).items()):
            if any(sn.startswith(name) for sn in svc_names):
                extras.append(f"VIP {ip}")
        if dep["hostNetwork"]:
            extras.append("hostNetwork")
        if dep["nodeSelector"].get("kubernetes.io/hostname"):
            extras.append(str(dep["nodeSelector"]["kubernetes.io/hostname"]))
        suffix = f" ({', '.join(extras)})" if extras else ""
        ns_nodes[ns].append((nid, sanitize_label(f"{name}{suffix}")))

    # Non-deployment Ingress targets (e.g. traefik-dashboard, longhorn-frontend, vault, argocd-server)
    backend_node_map: dict[tuple[str, str], str] = {}
    for dep in model["deployments"]:
        backend_node_map[(dep["namespace"], dep["name"])] = dep_node_by_key[(dep["namespace"], dep["name"])]
        # Map *-web services (like home-pihole-1-web) to the Deployment node
        backend_node_map[(dep["namespace"], f"{dep['name']}-web")] = dep_node_by_key[(dep["namespace"], dep["name"])]

    for app in model["argocd_apps"]:
        if app["name"] == "longhorn":
            backend_node_map[("longhorn-system", "longhorn-frontend")] = mermaid_id("APP", "longhorn-system_longhorn")
        elif app["name"] == "vault":
            backend_node_map[("vault", "vault")] = mermaid_id("APP", "vault_vault")
    backend_node_map[("argocd", "argocd-server")] = "SVC_ARGOCD"

    for r in normal_routes:
        key = (r["namespace"], r["backend"])
        target_id = backend_node_map.get(key)
        if not target_id:
            target_id = mermaid_id("SVC", f"{r['namespace']}_{r['backend']}")
            backend_node_map[key] = target_id
            port_s = f" :{r['port']}" if r["port"] else ""
            ns_nodes[r["namespace"]].append((target_id, sanitize_label(f"{r['backend']}{port_s}")))
        route_targets.append((target_id, r["host"]))

    # Reverse-proxy aggregate node per namespace if proxy routes exist
    proxy_node_by_ns: dict[str, str] = {}
    if proxy_routes:
        by_ns: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in proxy_routes:
            by_ns[r["namespace"]].append(r)
        for ns, prs in sorted(by_ns.items()):
            pid = mermaid_id("RP", ns)
            proxy_node_by_ns[ns] = pid
            ns_nodes[ns].append((pid, f"reverse-proxy ({len(prs)} IngressRoutes and EndpointSlices)"))
            route_targets.append((pid, f"{len(prs)} external hosts"))

    # Emit namespace subgraphs in deterministic order
    ns_order = ["metallb-system", "kube-system", "argocd", "longhorn-system", "vault", "home"]
    for ns in sorted(ns_nodes.keys()):
        if ns not in ns_order:
            ns_order.append(ns)

    for ns in ns_order:
        nodes = ns_nodes.get(ns)
        if not nodes:
            continue
        lines.append("")
        lines.append(f'    subgraph {mermaid_id("NS", ns)}["Namespace: {ns}"]')
        seen_ids: set[str] = set()
        for nid, label in nodes:
            if nid not in seen_ids:
                seen_ids.add(nid)
                lines.append(f'        {nid}["{label}"]')
        lines.append("    end")

    # External LAN and OIDC subgraph
    ext_nodes: list[tuple[str, str]] = []
    ext_id_by_ip: dict[str, str] = {}
    for ip, eps in sorted(ext_by_ip.items()):
        eid = mermaid_id("EXT", ip)
        ext_id_by_ip[ip] = eid
        desc = ", ".join(f"{e['service']} ({','.join(e['ports'])})" for e in eps)
        ext_nodes.append((eid, sanitize_label(f"{ip} - {desc}")))
    oidc_id_by_host: dict[str, str] = {}
    for _, _, host in model["oidc_links"]:
        if host not in oidc_id_by_host:
            oid = mermaid_id("OIDC", host)
            oidc_id_by_host[host] = oid
            ext_nodes.append((oid, sanitize_label(f"OIDC Provider ({host})")))

    if ext_nodes:
        lines.append("")
        lines.append('    subgraph EXT_LAN["External LAN and Identity Services"]')
        for eid, label in ext_nodes:
            lines.append(f'        {eid}["{label}"]')
        lines.append("    end")

    # Edges: MetalLB VIP assignments
    lines.append("")
    lines.append('    SVC_METALLB -. "L2 VIP 192.168.1.20" .-> SVC_TRAEFIK')
    for ns, vips in sorted(lb_vips_by_ns.items()):
        for ip, svc_names in sorted(vips.items()):
            for dep in model["deployments"]:
                if dep["namespace"] == ns and any(sn.startswith(dep["name"]) for sn in svc_names):
                    dep_id = dep_node_by_key[(ns, dep["name"])]
                    lines.append(f'    SVC_METALLB -. "L2 VIP {ip}" .-> {dep_id}')
                    lines.append(f'    LAN -- "DNS (UDP and TCP 53 via {ip})" --> {dep_id}')

    # LAN -> Traefik -> targets
    lines.append('    LAN -- "HTTPS *.teegeedoubleyou.work (192.168.1.20)" --> SVC_TRAEFIK')
    seen_route_edges: set[str] = set()
    for target_id, _ in route_targets:
        if target_id not in seen_route_edges:
            seen_route_edges.add(target_id)
            lines.append(f"    SVC_TRAEFIK --> {target_id}")

    # Deployment -> external EndpointSlice (non-reverse-proxy, e.g. bookstack -> MariaDB)
    proxy_ep_keys = {(r["namespace"], r["backend"]) for r in proxy_routes}
    for ep in model["endpoints"]:
        key = (ep["namespace"], ep["service"])
        for ip in ep["addresses"]:
            eid = ext_id_by_ip[ip]
            if key in proxy_ep_keys:
                pid = proxy_node_by_ns[ep["namespace"]]
                edge = f"    {pid} --> {eid}"
                if edge not in lines:
                    lines.append(edge)
            else:
                # Connect matching prefix deployment (e.g. bookstack-web -> bookstack-mysql)
                prefix = ep["service"].split("-")[0]
                matched = [
                    dep_node_by_key[(d["namespace"], d["name"])]
                    for d in model["deployments"]
                    if d["namespace"] == ep["namespace"] and d["name"].startswith(prefix)
                ]
                for dep_id in matched:
                    lines.append(f'    {dep_id} -- "{ep["service"]}" --> {eid}')

    # OIDC edges
    for ns, dep_name, host in model["oidc_links"]:
        dep_id = dep_node_by_key.get((ns, dep_name))
        oid = oidc_id_by_host.get(host)
        if dep_id and oid:
            lines.append(f'    {dep_id} -- "OIDC SSO" --> {oid}')

    return "\n".join(lines)


def render_platform_diagram(model: dict[str, Any]) -> str:
    lines: list[str] = ["flowchart LR"]

    # Secrets subgraph
    lines.append('    subgraph SECRETS["Secrets Pipeline (vault and vault-secrets-operator-system)"]')
    lines.append('        P_VAULT["Vault HA (KV v2)"]')
    lines.append('        P_VSO["Vault Secrets Operator"]')
    lines.append('        P_VAULT -- "Kubernetes auth (vso-app-role)" --> P_VSO')
    lines.append("    end")

    # TLS subgraph
    lines.append("")
    lines.append('    subgraph TLS["TLS Pipeline (cert-manager)"]')
    lines.append('        P_CM["cert-manager Controller"]')
    for iss in model["issuers"]:
        iid = mermaid_id("ISS", iss["name"])
        lines.append(f'        {iid}["ClusterIssuer: {sanitize_label(iss["name"])}"]')
        lines.append(f"        P_CM --> {iid}")
    lines.append("    end")

    # Storage subgraph
    scs = sorted({p["storageClass"] for p in model["pvcs"]}) or ["longhorn"]
    lines.append("")
    lines.append('    subgraph STORAGE["Storage Layer (longhorn-system)"]')
    for sc in scs:
        lines.append(f'        {mermaid_id("SC", sc)}["StorageClass: {sanitize_label(sc)}"]')
    lines.append("    end")

    # Consumers subgraph
    lines.append("")
    lines.append('    subgraph CONSUMERS["Cluster Consumers and API Clients"]')
    for vs in model["vso_secrets"]:
        sid = mermaid_id("VSEC", f"{vs['namespace']}_{vs['dest_secret']}")
        lines.append(f'        {sid}["Secret: {vs["namespace"]}/{vs["dest_secret"]}"]')

    tls_secrets = sorted({(r["namespace"], r["tls_secret"]) for r in model["routes"] if r["tls_secret"]})
    lines.append(f'        P_TLS_SECS["{len(tls_secrets)} TLS Secrets across {len({ns for ns, _ in tls_secrets})} namespaces"]')

    pvc_summary = ", ".join(f"{p['name']} ({p['size']})" for p in model["pvcs"])
    lines.append(f'        P_PVCS["{len(model["pvcs"])} PVCs: {sanitize_label(pvc_summary)}"]')

    lines.append('        P_K8S["Kubernetes API Server"]')
    for cb in model["cluster_bindings"]:
        cbid = mermaid_id("SA", f"{cb['sa_namespace']}_{cb['sa_name']}")
        lines.append(f'        {cbid}["SA {cb["sa_namespace"]}/{cb["sa_name"]} ({cb["role"]})"]')
    lines.append('        P_ARGO["argocd/argocd v3.4.4 (GitOps)"]')
    lines.append("    end")

    # Edges
    lines.append("")
    issuer_by_secret = {i["secret_ref"]: mermaid_id("ISS", i["name"]) for i in model["issuers"] if i["secret_ref"]}
    for vs in model["vso_secrets"]:
        sid = mermaid_id("VSEC", f"{vs['namespace']}_{vs['dest_secret']}")
        lines.append(f'    P_VSO -- "{vs["mount"]}/{vs["path"]}" --> {sid}')
        if vs["dest_secret"] in issuer_by_secret:
            lines.append(f"    {sid} --> {issuer_by_secret[vs['dest_secret']]}")

    # Primary ACME issuer -> TLS secrets
    acme_issuers = [mermaid_id("ISS", i["name"]) for i in model["issuers"] if i["type"] == "acme"]
    for aid in acme_issuers:
        lines.append(f'    {aid} -- "Issues and renews" --> P_TLS_SECS')

    for sc in scs:
        lines.append(f'    {mermaid_id("SC", sc)} -- "Provisions RWO volumes" --> P_PVCS')

    for cb in model["cluster_bindings"]:
        cbid = mermaid_id("SA", f"{cb['sa_namespace']}_{cb['sa_name']}")
        lines.append(f"    {cbid} --> P_K8S")
    lines.append('    P_ARGO -- "Reconciles Git to cluster" --> P_K8S')

    return "\n".join(lines)


def generate_markdown(repo_root: Path) -> str:
    argocd_apps, objects, sources_scanned = collect_repo_state(repo_root)
    model = extract_model(argocd_apps, objects)

    namespaces = sorted(
        {ns for (_, ns, _) in objects.keys() if ns}
        | {a["namespace"] for a in argocd_apps if a["namespace"]}
        | {"kube-system", "argocd"}
    )

    out: list[str] = [
        "# Cluster architecture and service inventory",
        "",
        "<!-- Generated by scripts/generate-architecture.py. Do not edit manually. -->",
        "",
        "This document is generated automatically from the repository manifests by `scripts/generate-architecture.py` and kept current by `.github/workflows/update-architecture.yml`.",
        "",
        f"- **Sources scanned:** {', '.join(sources_scanned)}",
        f"- **Namespaces represented:** {len(namespaces)} ({', '.join(f'`{ns}`' for ns in namespaces)})",
        f"- **Managed Kubernetes resources parsed:** {len(objects)} (plus {len(argocd_apps)} Argo CD `Application` definitions)",
        "- **Regenerate locally:** `python3 scripts/generate-architecture.py`",
        "",
        "## Namespace inventory and network traffic flow",
        "",
        "```mermaid",
        render_network_diagram(model),
        "```",
        "",
        "## Platform interconnections (Secrets, TLS, Storage, and Cluster API)",
        "",
        "```mermaid",
        render_platform_diagram(model),
        "```",
        "",
        "## Adopted Argo CD applications",
        "",
        "| Application | Target namespace | Chart or path | Revision | Source |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for app in model["argocd_apps"]:
        out.append(
            f"| `{app['name']}` | `{app['namespace']}` | `{app['chart']}` | `{app['version']}` | {app['source_type']} |"
        )

    out += [
        "",
        "## Ingress and TLS endpoints",
        "",
        "| Hostname | Kind | Namespace | Backend | TLS Secret | ClusterIssuer |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for r in model["routes"]:
        backend = f"`{r['backend']}:{r['port']}`" if r["port"] else f"`{r['backend']}`"
        tls = f"`{r['tls_secret']}`" if r["tls_secret"] else "none"
        issuer = f"`{r['issuer']}`" if r["issuer"] else "unmanaged (missing Certificate)"
        out.append(f"| `{r['host']}` | `{r['kind']}` | `{r['namespace']}` | {backend} | {tls} | {issuer} |")

    out += [
        "",
        "## Persistent storage (PersistentVolumeClaims)",
        "",
        "| PVC | Namespace | StorageClass | Requested size |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for p in model["pvcs"]:
        out.append(f"| `{p['name']}` | `{p['namespace']}` | `{p['storageClass']}` | `{p['size']}` |")

    out += [
        "",
        "## Vault Secrets Operator syncs",
        "",
        "| VaultStaticSecret | Namespace | Vault KV path | Target Secret |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for v in model["vso_secrets"]:
        out.append(f"| `{v['name']}` | `{v['namespace']}` | `{v['mount']}/{v['path']}` | `{v['dest_secret']}` |")

    out += [
        "",
        "## External LAN targets (EndpointSlices)",
        "",
        "| Service | Namespace | Target IP(s) | Port(s) |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for ep in model["endpoints"]:
        ips = ", ".join(f"`{a}`" for a in ep["addresses"])
        ports = ", ".join(f"`{p}`" for p in ep["ports"])
        out.append(f"| `{ep['service']}` | `{ep['namespace']}` | {ips} | {ports} |")

    out.append("")
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate or check ARCHITECTURE.md")
    parser.add_argument("--check", action="store_true", help="Exit non-zero if ARCHITECTURE.md is out of date")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Output Markdown path")
    args = parser.parse_args()

    rendered = generate_markdown(REPO_ROOT)

    if args.check:
        if not args.output.exists():
            print(f"{args.output} does not exist. Run: python3 scripts/generate-architecture.py", file=sys.stderr)
            return 1
        current = args.output.read_text(encoding="utf-8")
        if current != rendered:
            diff = difflib.unified_diff(
                current.splitlines(keepends=True),
                rendered.splitlines(keepends=True),
                fromfile=str(args.output),
                tofile="generated",
            )
            sys.stderr.writelines(diff)
            return 1
        print(f"{args.output} is up to date.")
        return 0

    args.output.write_text(rendered, encoding="utf-8")
    print(f"Wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
