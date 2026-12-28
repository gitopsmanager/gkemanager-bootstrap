#!/usr/bin/env bash
# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
# What bootstrap-destroy-cluster.yml removes inside a cluster before the
# cluster itself, so nothing the cluster made in Google Cloud is left behind
# and costing: its load balancers and its volumes' disks.
#
#   destroy-cluster-kubernetes.sh <project> <location> <cluster> <plan|apply>
#
# plan: shows what would go, and which disks would be kept; changes nothing.
# apply:
#   1. Argo CD's application controller is scaled to nothing, so nothing
#      deleted here is put back from the CD repo.
#   2. With DELETE_RETAINED_DISKS=true: each volume whose reclaim policy is
#      Retain is set to Delete, so its disk goes with its claim. Without it
#      those disks are kept, and listed with the command that deletes each
#      (build/destroy-cluster/kept-disks.txt).
#   3. Every Service of type LoadBalancer is deleted (its load balancer goes
#      with it), and every namespace that holds a volume claim, with all that
#      is in it: a claim comes back while what uses it is still running.
#   4. It waits, up to WAIT_MINUTES (20), until the Services, the claims and
#      the volumes whose disk was to go are gone, and fails naming what is
#      left. Safe to run again.
#
# scripts/destroy_cluster.py works out the lists (its header says why each
# goes); this only runs kubectl. Needs gcloud, kubectl and the GKE sign-in
# plugin, and the right to administer the cluster (the runner has it).
set -euo pipefail

project="$1" location="$2" cluster="$3" mode="$4"
case "$mode" in plan|apply) ;; *) echo "::error::mode must be plan or apply"; exit 1 ;; esac
here=$(cd "$(dirname "$0")" && pwd)
out=build/destroy-cluster
mkdir -p "$out"
retained=()
[ "${DELETE_RETAINED_DISKS:-}" != true ] || retained=(--delete-retained)

export KUBECONFIG
KUBECONFIG=$(mktemp)
trap 'rm -f "$KUBECONFIG"' EXIT
export USE_GKE_GCLOUD_AUTH_PLUGIN=True
gcloud container clusters get-credentials "$cluster" --project "$project" --location "$location" --dns-endpoint >/dev/null

# look <folder>: the cluster's Services, volume claims and volumes, as kubectl lists them.
look() {
  mkdir -p "$1"
  kubectl get services --all-namespaces -o json > "$1/services.json"
  kubectl get persistentvolumeclaims --all-namespaces -o json > "$1/claims.json"
  kubectl get persistentvolumes -o json > "$1/volumes.json"
}
lists() { echo --services "$1/services.json" --claims "$1/claims.json" --volumes "$1/volumes.json"; }
# of <list>: one list of the plan, a line each.
of() { python3 "$here/destroy_cluster.py" list --plan "$out/plan.json" --what "$1"; }

look "$out/before"
# shellcheck disable=SC2046
python3 "$here/destroy_cluster.py" plan $(lists "$out/before") "${retained[@]}" --out "$out/plan.json"
of kept > "$out/kept-disks.txt"

if [ "$mode" = plan ]; then
  echo "Plan only: nothing in the cluster was changed."
  exit 0
fi

# 1. Argo CD's application controller: it puts back what is deleted from
# under it. It can also put back its own replica count in the moment before
# it stops, so this is asked again until it stays stopped.
controller=app.kubernetes.io/name=argocd-application-controller
if kubectl get namespace argocd >/dev/null 2>&1; then
  for attempt in 1 2 3 4 5; do
    kubectl -n argocd scale statefulset,deployment -l "$controller" --replicas=0 2>/dev/null || true
    kubectl -n argocd wait --for=delete pod -l "$controller" --timeout=180s >/dev/null 2>&1 || true
    sleep 15
    [ -n "$(kubectl -n argocd get pod -l "$controller" -o name)" ] || break
    [ "$attempt" != 5 ] || { echo "::error::Argo CD's application controller keeps coming back; nothing was deleted"; exit 1; }
  done
  echo "Argo CD's application controller is stopped."
else
  echo "No argocd namespace: nothing to stop."
fi

# 2. Retained volumes, when their disks are to go too.
while read -r volume; do
  [ -n "$volume" ] || continue
  echo "Reclaim policy of $volume: Delete"
  kubectl patch persistentvolume "$volume" --type merge -p '{"spec":{"persistentVolumeReclaimPolicy":"Delete"}}' >/dev/null
done < <(of set_delete)

# 3. The load balancer Services, the namespaces that hold claims, and the
# claims in a namespace that is never deleted. None is waited for here: the
# wait below is for all of them.
while IFS=/ read -r namespace name; do
  [ -n "$name" ] || continue
  kubectl -n "$namespace" delete service "$name" --wait=false --ignore-not-found
done < <(of load_balancers)
while read -r namespace; do
  [ -n "$namespace" ] || continue
  kubectl delete namespace "$namespace" --wait=false --ignore-not-found
done < <(of namespaces)
while IFS=/ read -r namespace name; do
  [ -n "$name" ] || continue
  kubectl -n "$namespace" delete persistentvolumeclaim "$name" --wait=false --ignore-not-found
done < <(of claims)

# 4. Until they are gone.
deadline=$(( $(date +%s) + ${WAIT_MINUTES:-20} * 60 ))
while :; do
  look "$out/now"
  # shellcheck disable=SC2046
  if left=$(python3 "$here/destroy_cluster.py" remaining --plan "$out/plan.json" $(lists "$out/now")); then
    echo "The load balancer Services, the volume claims and the disks that were to go are gone."
    break
  fi
  if [ "$(date +%s)" -ge "$deadline" ]; then
    echo "::error::Still in the cluster after ${WAIT_MINUTES:-20} minutes; the cluster was not deleted. Run again, or look at what holds them:"
    echo "$left"
    exit 1
  fi
  echo "Waiting for: $(echo "$left" | tr '\n' ';')"
  sleep 15
done
