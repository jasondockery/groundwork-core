# Shared docs

Current shared operational guidance lives in [AI tools and remote access](ai-tools-and-remote-access.md), [Rex](rex.md), [local model workflows](local-models.md), [Tailscale](tailscale.md), [Syncthing shared folders](syncthing.md), [Clipboard over Tailscale SSH](clipboard.md), [History purge](history-purge.md), [Brave](browser.md), [cliamp](cliamp.md), [commit identity](commit-identity.md), [credential redaction](credential-redaction.md), [machine-layer resource watch](resource-watch.md), and [disk cleanup](disk-cleanup.md). The [Syncthing decision](decisions/syncthing-shared-folders.md) records why that default was chosen. The [Brave decision](decisions/default-browser-brave.md) records why Brave is the default browser. The [cliamp decision](decisions/cliamp-provider-defaults.md) records why Groundwork sets no cliamp provider config in cliamp v3. The [worktree decision](decisions/worktree-conventions.md) records where manual agent lanes live. Each environment repo adds its own install and OS-specific steps. Keep shared security policy here, referenced rather than copied.

The learning curriculum stays at the original [Groundwork site](https://jasondockery.github.io/groundwork/) for now. The imported HTML pages below are historical reference from the initial split, not the current learner navigation.

The HTML still has the original site menu. Menu links to pages that are not in this directory, such as setup, tmux keys, the shell, and Homebrew, go to the original [Groundwork site](https://jasondockery.github.io/groundwork/). They are not copied here.

| Here | Lives in the environment repo |
|---|---|
| Why, the path, practice, agent supervision, learning tracks, T3 Code/Herdr/Tailscale guidance | Install, chezmoi, bootstrap |
| AI tool pages and the knowledge-base habit | Shell, tmux, Neovim, and Git as that environment configures them |
| Glossary and resource list | macOS desktop, keyboard, apps |
| | Omarchy decisions, trackpad, keyd, upstream bugs |

`command-line.html` is the Unix foundation. It still mentions Groundwork commands in places. The keys and the installer are not the point of that page.
