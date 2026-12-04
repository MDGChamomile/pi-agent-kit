# Contributing

This repository is an opinionated collection of skills and extensions maintained for the author's own Pi workflow. Issues, examples, and focused suggestions are welcome; inclusion in the collection is not guaranteed.

For a proposed change:

1. Explain the recurring problem and the observable improvement.
2. Keep each skill or extension small, self-contained, and inspectable.
3. Document invocation, side effects, platform assumptions, and any required setup.
4. Keep credentials and private data out of the repository.
5. Prefer adapting a resource in your own fork when the desired behavior is personal or highly specific.

The [harness-minimalism principles](https://github.com/MDGChamomile/MDGChamomile/blob/main/PRINCIPLE.md) are maintained in the MDGChamomile repository; propose changes to the principles at the canonical source.

## Pull requests

Create your contribution branch from the latest `updates` branch, and select
`updates` as the base branch when opening a pull request. GitHub may suggest
`main` because it is the repository's default branch; validation fails for PRs
that target `main` from any branch other than this repository's `updates`.

In a fresh clone of your fork, where `origin` points to your fork:

```bash
git remote add upstream https://github.com/MDGChamomile/pi-agent-kit.git
git fetch upstream updates
git switch --no-track -c my-change upstream/updates
# Make your change, run the checks below, and commit only intended files.
git push -u origin my-change
```

Use the [PR template](.github/pull_request_template.md) to explain the Summary,
Verification, and Risk. External contributors do not need to merge `main`,
synchronize release history, or perform releases.

Both `main` and `updates` require PRs; `updates` also requires passing validation. Maintainers fix and
verify review findings, or decline them with a reason, before resolving their
threads.

Eligible PRs targeting `updates` receive automatic Pullfrog reviews. PR content
is shared with that external review service; do not include credentials or
private data. Pullfrog only comments; it does not modify, approve, or merge PRs.
See the [review policy](.github/PULLFROG.md).

## Verification

```bash
python3 -B .github/scripts/check.py          # checks for files changed from updates
python3 -B .github/scripts/check.py --all    # every group
```

Python checks need Python 3.10+. The `pi-compaction-model` group needs the Bun
version from its `package.json` and `bun install --frozen-lockfile` in that
directory, which accesses the package registry. For behavior changes, add a
regression test. For skill wording changes, use the skill's behavior
evaluations where it has them.

Live model or web evaluations are opt-in, can disclose supplied content, and
consume provider usage; obtain authorization before running them. Do not
install repository changes into an active Pi environment merely to validate a
contribution.

Substantial additions or behavior changes should start with an issue. By contributing, you agree that your contribution is licensed under the repository's MIT License.
