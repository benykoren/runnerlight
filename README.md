# Runhold

See into your GitLab™ CI runners: on your own servers, in Kubernetes, in the cloud, or in a network that nothing outside can reach.

One file goes in. It installs GitLab's official runner next to a dashboard that says what is waiting, why, and what failed because of the machinery rather than the code. Updates come in the same way, and undo themselves when they do not start.

![The dashboard: one job has waited more than 10 minutes because every runner is full](docs/dashboard.png)

**Status: 0.3, early.** Tested against stand-ins for GitLab, Kubernetes and AWS, not yet against the real ones. Try it beside what you have before you rely on it.

## See it now

You need Python 3.9. Nothing is installed.

```sh
python3 main.py demo    # made-up jobs, no GitLab
python3 main.py try     # your own GitLab: asks for its address and a read-only token
```

`try` reads the last two weeks, so it has something to say within minutes. It runs on your machine only and removes everything when you stop it.

## Why

- **Nothing has to reach in.** Runhold asks GitLab for news. No webhook, no open port, no cloud account.
- **Nothing goes out.** No telemetry, no licence server. History stays in one SQLite file on the machine.
- **Nothing to fetch.** The dashboard is plain Python with no packages to install.
- **Nothing depends on it.** If Runhold stops, your jobs keep running.
- **It says what to do.** "With room for 8 jobs at once instead of 6, 95% of the jobs would wait up to 2 min instead of 9." It plays your last two weeks again with other sizes. If today's size does not come out like what really happened, it says so and gives no advice.

## Leaving Docker Machine

GitLab removes Docker Machine in version 20.0, planned for May 2027. This reads your old settings and writes the new ones for GitLab's own autoscaler, Terraform for AWS, and a list of what a person should check:

```sh
python3 main.py migrate /etc/gitlab-runner/config.toml
```

It needs Python 3.11 and nothing else, changes nothing, and sends nothing. Keys from the old file never reach the list or the Terraform. For Google Cloud and Azure it writes the runner's settings, not the Terraform.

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

You need Amazon's `aws` program, signed in. It shows what it will make and asks before it does. It makes one small machine with GitLab's runner and Runhold, and a group of job machines that grows and shrinks with the work, through GitLab's own autoscaler. No image to prepare, no open port, and the cache is included. Job machines have no rights in your account. AWS charges you for what runs.

This has run from start to end against a simulation of AWS, not yet in a real account. Try it in a test account first.

## Make the bundle (on a machine with internet)

```sh
tools/make-bundle.sh --runner v19.7.0 --image alpine:3.22
```

This writes `dist/runhold-0.3.0-linux-amd64.tar.gz` and its checksum. The runner is checked against the checksum GitLab publishes. Leave out `--runner` if you already have runners and want only the dashboard. Images need docker on that machine.

## Install (inside the closed network)

You need Linux with systemd and Python 3.9 or newer, plus docker if your jobs run in containers.

```sh
tar -xzf runhold-0.3.0-linux-amd64.tar.gz
cd runhold-0.3.0-linux-amd64
sudo ./install.sh
```

The installer checks every file, then asks five questions: GitLab's address, a token that can only read (it shows the page that makes one), what to watch, an address for alerts, and that is it. It finds a runner on the same machine by itself, makes a password and starts.

Ask again any time with `sudo runhold setup`. Every setting is in `/etc/runhold/runhold.ini`, with an explanation beside it.

`runhold check` tries every setting and says in plain words what is wrong.

To add a runner: `sudo gitlab-runner register`, then `sudo systemctl start runhold-runner`. If the machine already has a `gitlab-runner`, Runhold leaves it alone. Set `listen_address = "127.0.0.1:9252"` in its `config.toml` so that the dashboard can see it.

The dashboard listens on `127.0.0.1:8080`, reachable from that machine only. To open it to the network, set `listen`, `tls_cert` and `tls_key`.

## Update and go back

Carry in a newer bundle and run its `install.sh`. If the new version does not answer, the old one returns by itself. To go back later:

```sh
sudo /opt/runhold/current/install.sh rollback
```

A new runner version starts once the running jobs have finished. If it does not start, run the rollback: only the dashboard is checked automatically.

## Alerts

Runhold tells you once when something starts and once when it is solved:

- a job has waited too long, with the likeliest reason
- a job runs far too long
- a job failed because of the runner, not its script
- a runner or GitLab stops answering

They go to a webhook that takes `{"text": "..."}` (Mattermost, Slack, your own) or to a mail server. Try them with `sudo runhold test-alert`.

The week in numbers goes out by the same ways if you set `[report] day`. `sudo runhold report` prints it any time.

## Kubernetes

If your runner makes job pods in Kubernetes, set `[kubernetes] namespaces`. The dashboard then says why a job is stuck ("No node takes it: 3 Insufficient memory", "The image cannot be pulled") and which job ran out of memory. A pod that is gone between two looks can be missed.

Runhold can run outside the cluster or in it: see [kubernetes/runhold.yaml](kubernetes/runhold.yaml). It may list pods in the runner's namespace and nothing else.

## Free and paid

Free for runners that together may run up to 20 jobs at once. Above that, and for these two features, you need a licence:

- **Several sites on one page.** Each site shares numbers only, never job names.
- **Single sign-on** with OpenID Connect. GitLab itself can be the provider.

A licence is a small signed file in `/etc/runhold/licence`, readable by the group `runhold`. It is checked on your machine, without internet. Nothing stops when it ends or when you outgrow it: a notice shows, and the two paid features go off after 30 days. For a licence, write to CONTACT_EMAIL.

## What it does not do

- It does not start or stop servers. GitLab's autoscaler does that, with the settings above.
- Linux only. It does not change your runner's `config.toml`.

## Develop

```sh
python3 tests/test_runhold.py     # behaviour, against a stand-in GitLab
python3 tests/test_paid_and_cloud.py
python3 tests/test_first_day.py
python3 tests/test_aws.py         # needs: pip install awscli "moto[server]"
tests/test_install.sh             # install, update, broken update, rollback
```

## Licence

Business Source License 1.1: read it, change it, and use it in production up to the free size. Each version becomes Apache 2.0 after four years. GitLab Runner is GitLab's, under the MIT licence; the bundle maker downloads it from GitLab.

GITLAB is a trademark of GitLab Inc. in the United States and other countries and regions. Runhold is not affiliated with, endorsed, sponsored or approved by GitLab Inc.
