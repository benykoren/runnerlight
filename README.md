# Runnerlight

See into your GitLab™ CI runners: on your own servers, in Kubernetes, in the cloud, or in a network that nothing outside can reach.

One file goes in. It installs GitLab's official runner next to a dashboard that says what is waiting, why, and what failed because of the machinery rather than the code. Updates come in the same way, and undo themselves when they do not start.

![The dashboard: two jobs wait because every runner is full; below, how many runners are needed, busy places by hour, and costs](docs/dashboard.png)

**Status: 0.4, early.** Tested against a real GitLab 19.7 with its runner, a real systemd and a real Kubernetes cluster (see `tests/real`). AWS only against a simulation, and single sign-on only against a stand-in. Try it beside what you have before you rely on it.

**[Live demo](https://benykoren.github.io/runnerlight/demo.html)** with made-up jobs · **[Convert a Docker Machine config.toml](https://benykoren.github.io/runnerlight/convert.html)** in the browser

## See it now

You need Python 3.9. Nothing is installed.

```sh
git clone https://github.com/benykoren/runnerlight && cd runnerlight
python3 main.py demo    # made-up jobs, no GitLab
python3 main.py try     # your own GitLab: asks for its address and a read-only token
```

`try` reads the last two weeks, so it has something to say within minutes. It runs on your machine only and removes everything when you stop it.

## Why

- **Nothing has to reach in.** Runnerlight asks GitLab for news. No webhook, no open port, no cloud account.
- **Nothing goes out.** No telemetry, no licence server. History stays in one SQLite file on the machine.
- **Nothing to fetch.** The dashboard is plain Python with no packages to install.
- **Nothing depends on it.** If Runnerlight stops, your jobs keep running.
- **It says what to do.** "With room for 8 jobs at once instead of 6, 95% of the jobs would wait up to 2 min instead of 9." It plays your last two weeks again with other sizes. If today's size does not come out like what really happened, it says so and gives no advice.
- **It says what it costs.** Give it your monthly bill, or the price of a machine, and it shows the cost of each project and of runners with no job on them.

## Leaving Docker Machine

GitLab removes Docker Machine in version 20.0, planned for May 2027. This reads your old settings and writes the new ones for GitLab's own autoscaler, Terraform for AWS, and a list of what a person should check:

```sh
python3 main.py migrate /etc/gitlab-runner/config.toml
```

No Python at hand? [This page](https://benykoren.github.io/runnerlight/convert.html) does the same in your browser. Your file stays in the page, and you can save the page and use it without internet.

The command needs Python 3.11 and nothing else, changes nothing, and sends nothing. Keys from the old file never reach the list or the Terraform. For Google Cloud and Azure it writes the runner's settings, not the Terraform.

Rather have files for your own Terraform? `python3 main.py cloud-setup --gitlab https://gitlab.example.com --region eu-west-1`

The files have been checked for their form, not yet applied to a real account. Read them before you apply them.

## On AWS, with one command

```sh
python3 main.py aws up                                             # asks for what it needs
python3 main.py aws up --from /etc/gitlab-runner/config.toml       # takes over a Docker Machine setup
python3 main.py aws open                                           # the dashboard, without an open port
python3 main.py aws up --max 40 --spot                             # change it later
python3 main.py aws down                                           # remove everything
```

You need Amazon's `aws` program, signed in. It shows what it will make and asks before it does. It makes one small machine with GitLab's runner and Runnerlight, and a group of job machines that grows and shrinks with the work, through GitLab's own autoscaler. No image to prepare, no open port, and the cache is included. Job machines have no rights in your account. AWS charges you for what runs.

This has run from start to end against a simulation of AWS, not yet in a real account. Try it in a test account first.

## Make the bundle (on a machine with internet)

```sh
tools/make-bundle.sh --runner v19.7.0 --image alpine:3.22
```

This writes `dist/runnerlight-0.4.0-linux-amd64.tar.gz` and its checksum. The runner is checked against the checksum GitLab publishes. Leave out `--runner` if you already have runners and want only the dashboard. Images need docker on that machine.

## Install (inside the closed network)

You need Linux with systemd and Python 3.9 or newer, plus docker if your jobs run in containers.

```sh
tar -xzf runnerlight-0.4.0-linux-amd64.tar.gz
cd runnerlight-0.4.0-linux-amd64
sudo ./install.sh
```

The installer checks every file, then asks five questions: GitLab's address, a token that can only read (it shows the page that makes one), what to watch, an address for alerts, and that is it. It finds a runner on the same machine by itself, makes a password and starts.

Ask again any time with `sudo runnerlight setup`. Every setting is in `/etc/runnerlight/runnerlight.ini`, with an explanation beside it.

`runnerlight check` tries every setting and says in plain words what is wrong.

To add a runner: `sudo gitlab-runner register`, then `sudo systemctl start runnerlight-runner`. If the machine already has a `gitlab-runner`, Runnerlight leaves it alone. Set `listen_address = "127.0.0.1:9252"` in its `config.toml` so that the dashboard can see it.

The dashboard listens on `127.0.0.1:8080`, reachable from that machine only. To open it to the network, set `listen`, `tls_cert` and `tls_key`.

## Update and go back

Carry in a newer bundle and run its `install.sh`. If the new version does not answer, the old one returns by itself. To go back later:

```sh
sudo /opt/runnerlight/current/install.sh rollback
```

A new runner version starts once the running jobs have finished. If it does not start, run the rollback: only the dashboard is checked automatically.

## Alerts

Runnerlight tells you once when something starts and once when it is solved:

- a job has waited too long, with the likeliest reason
- a job runs far too long
- a job failed because of the runner, not its script
- a runner or GitLab stops answering

They go to a webhook that takes `{"text": "..."}` (Mattermost, Slack, your own) or to a mail server. Try them with `sudo runnerlight test-alert`.

The week in numbers goes out by the same ways if you set `[report] day`. `sudo runnerlight report` prints it any time.

## Kubernetes

There is no ready image yet, so build one first:

```sh
docker build -f kubernetes/Dockerfile -t registry.example.com/runnerlight:0.4.0 . && docker push registry.example.com/runnerlight:0.4.0
helm install runnerlight kubernetes/chart --namespace runnerlight --create-namespace \
  --set image.repository=registry.example.com/runnerlight \
  --set gitlab.url=https://gitlab.example.com --set gitlab.groups=my-group --set-file gitlab.token=./token \
  --set 'runner.jobNamespaces={gitlab-runner}'
```

It makes a password and prints how to read it. Everything else is in [values.yaml](kubernetes/chart/values.yaml).

If your runner makes job pods in Kubernetes, name their namespaces (`runner.jobNamespaces` in the chart, `[kubernetes] namespaces` in the settings). The dashboard then says why a job is stuck ("No node takes it: 3 Insufficient memory", "The image cannot be pulled") and which job ran out of memory. A pod that is gone between two looks can be missed.

Runnerlight can run outside the cluster or in it. It may list pods in the namespaces you name and nothing else.

## Costs

Under `[cost]` set one of two prices: `month`, what machines that are always on cost together, or `machine_hour`, the price of one machine that an autoscaler starts and stops. The empty share is measured on the runners themselves, so it also counts jobs of projects that Runnerlight does not watch. If your projects use other runners too, name the ones this price is for under `runners`.

## Prometheus

`[web] metrics = yes` puts Runnerlight's numbers at `/metrics`: jobs that wait and run, how long, and how full each runner is.

## Free and paid

Free for runners that together may run up to 20 jobs at once. Above that, and for these two features, you need a licence:

- **Several sites on one page.** Each site shares numbers only, never job names.
- **Single sign-on** with OpenID Connect. GitLab itself can be the provider.

A licence is a small signed file in `/etc/runnerlight/licence`, readable by the group `runnerlight`. It is checked on your machine, without internet. Nothing stops when it ends or when you outgrow it: a notice shows, and the two paid features go off after 30 days. For a licence, write to bnykor@gmail.com.

## What it does not do

- It does not start or stop servers. GitLab's autoscaler does that, with the settings above.
- Linux only. It does not change your runner's `config.toml`.

## Develop

```sh
python3 tests/test_runnerlight.py     # behaviour, against a stand-in GitLab
python3 tests/test_paid_and_cloud.py
python3 tests/test_first_day.py
python3 tests/test_cost.py
python3 tests/test_operations.py
python3 tests/test_site.py        # needs node
python3 tests/test_aws.py         # needs: pip install awscli "moto[server]"
tests/test_install.sh             # install, update, broken update, rollback
```

## Licence

Business Source License 1.1: read it, change it, and use it in production up to the free size. Each version becomes Apache 2.0 after four years. GitLab Runner is GitLab's, under the MIT licence; the bundle maker downloads it from GitLab.

GITLAB is a trademark of GitLab Inc. in the United States and other countries and regions. Runnerlight is not affiliated with, endorsed, sponsored or approved by GitLab Inc.
