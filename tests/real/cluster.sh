#!/bin/sh
# Installs the chart in the cluster kubectl points at: a throwaway one, please.
set -eux
cd "$(dirname "$0")/../.."
docker build -f kubernetes/Dockerfile -t runnerlight:test .
kind load docker-image runnerlight:test --name "${CLUSTER:-runnerlight}"
kubectl create namespace jobs
helm install runnerlight kubernetes/chart --namespace runnerlight --create-namespace --values tests/real/values.yaml --wait --timeout 3m
secret() { kubectl -n runnerlight get secret runnerlight -o go-template='{{.data.password | base64decode}}'; }
first=$(secret)

# It may list pods where the jobs run, and nothing else.
may() { kubectl auth can-i "$@" --as system:serviceaccount:runnerlight:runnerlight; }
[ "$(may list pods -n jobs)" = yes ]
[ "$(may get pods/log -n jobs || true)" = no ]
[ "$(may list secrets -n jobs || true)" = no ]
[ "$(may list pods -n runnerlight || true)" = no ]

kubectl -n runnerlight port-forward service/runnerlight 18080:8080 & forward=$!
trap 'kill $forward' EXIT
for _ in $(seq 30); do curl -fsS http://127.0.0.1:18080/healthz && break; sleep 1; done
curl -fsS http://127.0.0.1:18080/metrics | grep '^runnerlight_up 0$'   # this GitLab does not exist, and it says so
curl -fsS -c /tmp/jar --data-urlencode "password=$first" http://127.0.0.1:18080/login
curl -fsS -b /tmp/jar http://127.0.0.1:18080/api/overview | grep -q '"problem"'

# Kubernetes itself answers it: a pod that no node has room for is explained.
kubectl -n runnerlight exec deploy/runnerlight -- python3 -c "
import sys; sys.path.insert(0, '/app')
from runnerlight.config import Config; from runnerlight.kube import Kubernetes
Kubernetes(Config('/config/runnerlight.ini')).notes(); print('pods can be read')"

# An upgrade keeps the password.
helm upgrade runnerlight kubernetes/chart --namespace runnerlight --values tests/real/values.yaml --set settings.cost.month=1500 --wait --timeout 3m
[ "$(secret)" = "$first" ]
echo "The chart works."
