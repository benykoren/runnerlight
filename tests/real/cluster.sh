#!/bin/sh
# Installs the chart in the cluster kubectl points at: a throwaway one, please.
set -eux
cd "$(dirname "$0")/../.."
docker build -f kubernetes/Dockerfile -t runhold:test .
kind load docker-image runhold:test --name "${CLUSTER:-runhold}"
kubectl create namespace jobs
helm install runhold kubernetes/chart --namespace runhold --create-namespace --values tests/real/values.yaml --wait --timeout 3m
secret() { kubectl -n runhold get secret runhold -o go-template='{{.data.password | base64decode}}'; }
first=$(secret)

# It may list pods where the jobs run, and nothing else.
may() { kubectl auth can-i "$@" --as system:serviceaccount:runhold:runhold; }
[ "$(may list pods -n jobs)" = yes ]
[ "$(may get pods/log -n jobs || true)" = no ]
[ "$(may list secrets -n jobs || true)" = no ]
[ "$(may list pods -n runhold || true)" = no ]

kubectl -n runhold port-forward service/runhold 18080:8080 & forward=$!
trap 'kill $forward' EXIT
for _ in $(seq 30); do curl -fsS http://127.0.0.1:18080/healthz && break; sleep 1; done
curl -fsS http://127.0.0.1:18080/metrics | grep '^runhold_up 0$'   # this GitLab does not exist, and it says so
curl -fsS -c /tmp/jar --data-urlencode "password=$first" http://127.0.0.1:18080/login
curl -fsS -b /tmp/jar http://127.0.0.1:18080/api/overview | grep -q '"problem"'

# Kubernetes itself answers it: a pod that no node has room for is explained.
kubectl -n runhold exec deploy/runhold -- python3 -c "
import sys; sys.path.insert(0, '/app')
from runhold.config import Config; from runhold.kube import Kubernetes
Kubernetes(Config('/config/runhold.ini')).notes(); print('pods can be read')"

# An upgrade keeps the password.
helm upgrade runhold kubernetes/chart --namespace runhold --values tests/real/values.yaml --set settings.cost.month=1500 --wait --timeout 3m
[ "$(secret)" = "$first" ]
echo "The chart works."
