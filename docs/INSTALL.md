# Installing Assay

Assay reviews GitHub pull requests with Claude on your own machine. You paste a PR link and get
an assessment, findings on the diff and draft comments. Nothing is posted to GitHub until you
press **Post**. It runs locally as a small web app in your browser; your code, tokens and data
stay on your computer.

You need two files: this guide and `assay-<version>-py3-none-any.whl`. The same wheel works on
Windows, macOS and Linux.

## 1. Install what Assay needs

- **uv**, which installs Assay and the Python it runs on:
  - Windows (PowerShell): `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
  - macOS and Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh`

  Then open a new terminal, so `uv` is on your PATH.
- **git** 2.31 or newer. On macOS, `xcode-select --install` provides it.
- **A Claude model**, one of:
  - [Claude Code](https://claude.com/claude-code), installed and signed in once with `claude`
    (uses your own Claude plan), or
  - an Anthropic API key from console.anthropic.com.
- Optional: the [GitHub CLI](https://cli.github.com/) (`gh`) 2.40 or newer, so you don't have to
  create GitHub tokens (step 4).
- Optional: Docker, only for the Probing feature.

## 2. Install Assay

In the folder that holds the wheel:

```
uv tool install ./assay-<version>-py3-none-any.whl
```

The first install downloads Python 3.12 and Assay's libraries, so it needs internet access.
If `assay` is then not found, run `uv tool update-shell` and open a new terminal.

## 3. Start it

```
assay serve
```

This opens http://127.0.0.1:8765/ in your browser. Keep the terminal open while you use it;
press Ctrl+C to stop. Use `assay serve --port 8780` if 8765 is taken.

## 4. Connect GitHub and Claude

In the app, open **Settings**:

- **Credentials:** connect each GitHub owner (user or organisation) whose PRs you review.
  - With the GitHub CLI: **Add → Use GitHub CLI** and pick one of your gh accounts. Assay asks
    gh for the token when it needs it and never stores it.
  - Or with tokens: a fine-grained token with read-only access (Contents, Pull requests,
    Issues, Actions, Commit statuses, Metadata), and, only if you want to post reviews, a
    second token with Pull requests read and write.
  - Press **Test** to check each one.
- **Model:** choose **My Claude Code**, or enter an Anthropic API key, and press **Test**.

Tokens and keys go into your OS credential store (Windows Credential Manager, the macOS
Keychain, or the Secret Service on Linux), never into a file.

## Updating

Install the newer wheel over the old one. Your data and settings are kept, and the database is
upgraded (after a backup) the next time Assay starts:

```
uv tool install --force ./assay-<new version>-py3-none-any.whl
```

## Where your data lives

The database, git mirrors of the repositories you review, and logs:

| OS | Folder |
|---|---|
| Windows | `%LOCALAPPDATA%\assay` |
| macOS | `~/Library/Application Support/assay` |
| Linux | `$XDG_DATA_HOME/assay`, by default `~/.local/share/assay` |

Set the `ASSAY_DATA_DIR` environment variable to use another folder.

## Uninstalling

```
uv tool uninstall assay
```

This removes the app but leaves your data folder and stored credentials. Delete the folder
above to remove the data, and remove the `assay` entries from your credential store (or in
**Settings → Credentials** before you uninstall).

## If something goes wrong

- **Linux without a desktop (servers, WSL):** there is usually no credential store, so saving
  a token or key fails. Use the GitHub CLI and Claude Code options instead, which store nothing.
- **"address already in use":** another program uses 8765; start with `--port`.
- **Install fails while downloading:** a company proxy may block PyPI. Ask whoever sent you
  Assay for an offline bundle.
