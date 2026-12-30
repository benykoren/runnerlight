# Contributing

Problems and ideas are welcome as issues. Say what you saw, what you expected, and what `runnerlight check` prints (it shows no token).

**Before you write code**, open an issue. Runnerlight is also sold with a commercial licence, so code from others can only go in after a short written agreement that allows this. Without one, a pull request cannot be merged, however good it is.

## Working on it

There is nothing to install.

```sh
python3 main.py demo          # the dashboard with made-up jobs
for t in tests/test_*.py; do python3 $t; done
tests/test_install.sh         # install, update, broken update, rollback
ruff check .
```

`tests/real/` holds the tests that need the real thing: a cluster, systemd, and `gitlab.py`, which starts a GitLab and a runner in docker. GitHub runs them.

- Python 3.9 and its standard library only.
- The converter exists twice, in `runnerlight/migrate.py` and `site/src/convert.js`. `tests/test_site.py` fails when they differ.
- Words on the screen: short, plain, and what to do next.
