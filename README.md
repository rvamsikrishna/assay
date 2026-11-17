# PR Review Workbench

A local, single-user pull request review assistant. See [PLAN.md](PLAN.md) for the design.

## Setup

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```powershell
uv sync
```

### Secrets

Secrets live in Windows Credential Manager (service name `prwb`), never in a file. Run the setup
command in a terminal and paste each value when asked; input is hidden.

```powershell
uv run prwb secrets setup --owner rvamsikrishna
uv run prwb secrets check
```

`setup` asks for three values:

| Secret | What to create |
|---|---|
| GitHub read-only token | Fine-grained token. Resource owner: the owner given with `--owner`. Repository access: only the repos to review. Repository permissions, all **read-only**: Contents, Pull requests, Issues, Checks, Commit statuses, Metadata. |
| GitHub write token | A **second** fine-grained token, same owner and repos. Repository permissions: Pull requests **read and write**, Metadata read. Used only when you press "post review". |
| Anthropic API key | From console.anthropic.com. Use a workspace with a spend limit. |

A fine-grained token covers one owner. Repos under another user or organisation need their own
pair: run `setup` again with that `--owner`.

Other commands:

```powershell
uv run prwb secrets status                              # what is stored, masked
uv run prwb secrets set github-read --owner <owner>     # set or replace one value
uv run prwb secrets delete github-write --owner <owner>
```

## Development checks

```powershell
uv run ruff check
uv run ruff format --check
uv run mypy
uv run pytest --cov
```
