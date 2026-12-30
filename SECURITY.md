# Security

**Found a weakness?** Please do not open an issue. Use "Report a vulnerability" on the Security tab of this repository, or write to bnykor@gmail.com. One person maintains this, so an answer can take some days. Fixes go into the newest version.

## What Runnerlight can and cannot do

| | |
|---|---|
| GitLab | A token with `read_api`. It reads jobs and projects; it cannot change anything. |
| Kubernetes | May list pods in the namespaces you name. No logs, no secrets, no changes. |
| AWS (`aws up` only) | Uses your own sign-in, on your computer, and shows what it will make first. The machine it makes may change one group of machines and read its own settings. |
| Outside | No telemetry, no licence server, no updates by itself. |

- The dashboard listens on `127.0.0.1` until you open it. Passwords are kept as scrypt hashes; eight wrong tries lock an address out for five minutes.
- On a server it runs as its own user, with systemd's restrictions. In Kubernetes: not root, a read-only file system and no extra rights.
- It has no dependencies outside Python's standard library. The web pages carry one library, smol-toml, inside the converter page.
- `/metrics`, when you turn it on, can be read without a password. It holds counts, and the addresses of your runners.

## Check what you downloaded

Each release has a `.sha256` file, and GitHub's signed statement of where it was built:

```sh
sha256sum -c runnerlight-*.tar.gz.sha256
gh attestation verify runnerlight-*.tar.gz --repo benykoren/runnerlight
```
