# Changes

## 0.4.0 (not released yet)

New
- **Busy places, hour by hour**: a graph of the last week, so that peaks and empty hours are plain to see. On the first day it is drawn from GitLab's jobs.
- **What it costs**: give one price under `[cost]` and see the cost of each project, and how much went to places with no job on them. Also in the weekly report.
- **A Helm chart** in `kubernetes/chart`, with a password made for you. It replaces `kubernetes/runnerlight.yaml`.
- **Numbers for Prometheus** at `/metrics`, off unless `[web] metrics = yes`.
- **A converter in the browser** for leaving Docker Machine, and a demo page: `tools/make-site.py`.
- `[web] password_text_file`, for passwords kept as Kubernetes secrets.

Fixed
- With single sign-on and https at a proxy in front, the dashboard did not start.
- `migrate`: names with characters such as emoji came out in a form that TOML does not allow.

## 0.3.0

- `aws up`, `status`, `open` and `down`: autoscaled runners in your AWS account with one command, also from a Docker Machine file.
- `setup` asks five questions instead of a settings file; `try` and `demo` need no installation.
- The last two weeks are read at the start, and Runnerlight advises how many jobs at once your runners should take.

## 0.2.0

- `migrate` and `cloud-setup`, Kubernetes reasons, the weekly report, several sites, single sign-on and licences.

## 0.1.0

- The dashboard, alerts, and the installer that goes back by itself.
