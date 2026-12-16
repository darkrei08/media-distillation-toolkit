# Contributing to media-distillation-toolkit

Same policy across every repository of mine, so a contributor learns it once. `README.md` says what this repository is; this file says how a change gets accepted.

## Before you start

- Open an issue before non-trivial work: new behaviour, configuration, install step, public or runtime integration, architecture. Docs-only typo fixes and narrowly scoped obvious bug fixes may go straight to a pull request; ask in an issue when unsure.
- One pull request carries one coherent change. Rebase on current `master` before review.
- Branch from `master` and name the branch `type/short-description` (`feat/`, `fix/`, `docs/`, `chore/`, `refactor/`).

```bash
git switch -c <type>/<short-description> origin/master
```

## Validation gate

Run the whole gate before opening or updating a pull request, including docs-only changes:

```bash
git diff --check
```

Rules that keep the result honest:

- A check that fails for a reason your change did not cause is named in the pull request with its evidence, never reported as passing and never dropped from the command.
- `.gitattributes` stores every text file as LF and keeps `*.ps1`, `*.cmd` and `*.bat` at CRLF, so a Linux, macOS or Windows checkout sees the same bytes. Do not bypass it, and do not commit a file whose line endings your editor changed.

## Pull requests

Record in the pull request description the problem, the solution, the linked issue, the commands you ran with their results, and any configuration or compatibility impact.

- State pending validation explicitly. Do not describe unchecked work as verified.
- Update the documentation the change makes stale in the same pull request.
- Commit messages say what changed and why; Conventional Commits subjects are welcome, not mandatory.

## What a good change looks like

- The smallest diff that fully solves the problem. No speculative options, wrappers or "for later" code.
- Existing behaviour is preserved unless the issue says otherwise.
- New non-trivial logic (a branch, a loop, a parser, a path resolver) leaves at least one small test or an assert-based self-check. A shortcut with a known limit gets a `shortcut:` comment naming the limit and when to upgrade.
- Behaviour claims come with the command that proves them.

## Release ownership

Maintainers own merging. Contributors must not create tags or releases.
