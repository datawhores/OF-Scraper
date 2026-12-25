<div align="center">

<img src="media/icon.png" alt="OF-Scraper" width="140">

# OF-Scraper

**Download what you're subscribed to on OnlyFans and Fansly, from the command line.**

[![Latest release](https://img.shields.io/github/v/release/datawhores/OF-Scraper?label=release&color=00a8e8)](https://github.com/datawhores/OF-Scraper/releases/latest)
[![PyPI](https://img.shields.io/pypi/v/ofscraper?label=pypi&color=3776ab)](https://pypi.org/project/ofscraper/)
[![Python 3.11 to 3.15](https://img.shields.io/badge/python-3.11%20%E2%80%93%203.15-3776ab?logo=python&logoColor=white)](#-install)
[![codecov](https://codecov.io/gh/datawhores/OF-Scraper/branch/main/graph/badge.svg?token=U1F1PQ7LGM)](https://codecov.io/gh/datawhores/OF-Scraper)
[![Discord](https://img.shields.io/badge/discord-join-5865f2?logo=discord&logoColor=white)](https://discord.gg/wN7uxEVHRK)

[Install](#-install) · [Docs](https://cloakedkeys.gitbook.io/ofsc) · [Help](#-help) · [Releases](https://github.com/datawhores/OF-Scraper/releases) · [Discord](https://discord.gg/wN7uxEVHRK) · [Support](#-support)

</div>

---

> [!IMPORTANT]
> **OF-Scraper can't bypass paywalls.** You need a subscription to a creator, free or paid, and you can only download what your account can already see.

![OF-Scraper in a terminal](https://user-images.githubusercontent.com/67020411/227816586-fb685959-cd3f-45af-adea-14773b7154f9.png)

## ✨ Features

| | |
|---|---|
| 📥 **Downloads** | Posts, messages, stories, highlights, purchases, streams and labels. Resumes where it stopped, even after an IP change. |
| 🔐 **DRM video** | Protected videos download and decrypt, with ffmpeg 6, 7 and 8+. |
| 🌐 **Fansly** | Posts, messages, purchases, labels and livestream recording, alongside OnlyFans. |
| 🔎 **Filters** | Choose exactly what to download by date, type, length, size, price, text and more. |
| 🗂️ **Check table** | Browse a creator's media, pick what you want, and download only that. |
| ❤️ **Bulk actions** | Like or unlike posts in bulk. |
| 🐳 **Runs anywhere** | PyPI, Windows/macOS/Linux builds, or Docker, with a daemon mode for scheduled runs. |

## 📦 Install

OF-Scraper is on PyPI as **`ofscraper`**.

```
uv tool install ofscraper
```

<details>
<summary><b>Other ways to install, update or switch</b></summary>

**Requirements:** Python 3.11 to 3.15, and ffmpeg 6 or newer for DRM-protected videos.

**pipx or pip**

```
pipx install ofscraper
pip install ofscraper
```

**Update**

```
uv tool upgrade ofscraper
pipx upgrade ofscraper
pip install -U ofscraper
```

**Updating from 3.14.7 or older:** use the update command above. Your config, auth and databases are used as they are.

**Have `ofscraper-community` installed?** It's the same code, published as a separate package by the [OF-Scraper-Community](https://github.com/cloakedkeys/OF-Scraper-Community) fork. Both install the same `ofscraper` command, so keep only one. To switch, uninstall it first (`uv tool uninstall ofscraper-community`, `pipx uninstall ofscraper-community` or `pip uninstall ofscraper-community`), then install `ofscraper`.

**Without Python:** download the Windows, macOS or Linux build from the [latest release](https://github.com/datawhores/OF-Scraper/releases/latest). A Docker image is also available.

</details>

## 🚀 Getting started

Run `ofscraper` and follow the prompts. The first run asks for your auth details and creates a config file in `~/.config/ofscraper/`. The quickest way to log in is **Log In With Chrome** (or Edge, Brave, Firefox and others you have installed): it opens a browser window, you log in to OnlyFans and close the window, and the details are saved for you.

📖 **[Read the docs](https://cloakedkeys.gitbook.io/ofsc)** for setup, auth, config options and commands. Every command, option and setting is also listed in the [reference](reference/README.md). Docs for 3.14 and earlier are [here](https://of-scraper.gitbook.io/of-scraper).

## 🆘 Help

<details>
<summary><b>Auth keeps failing</b></summary>

- Copy `sess`, `auth_id`, `x-bc` and `user_agent` again from the browser you're logged in with. They stop working when you log out, and `user_agent` must match that browser exactly.
- Make sure you're on the latest release. The auth check says why it failed: a logged-out session, an unusable dynamic rule, or a network error.
- If one dynamic rule keeps failing, try another with `dynamic-mode-default` in your config.

</details>

<details>
<summary><b>Protected videos stay as <code>.part</code> files</b></summary>

- Set up `cdm_options` in your config. See the [CDM guide](https://cloakedkeys.gitbook.io/ofsc/setup/cdm-options).
- Install ffmpeg 6 or newer and put its full path in `binary_options` → `ffmpeg`.

</details>

<details>
<summary><b>Keep the livestream watcher running (Docker or Linux)</b></summary>

`--live-watch` keeps running, so start it once and let Docker or systemd restart it. A cron job would start another copy each time. Log in first: with `--auth-fail` it quits instead of asking when the login doesn't work.

**Docker Compose:** use this `command` in the service, and add the other lines:

```yaml
    command: ["ofscraper", "--live-watch", "--auth-fail", "--no-rich", "-p", "normal"]
    restart: unless-stopped
    stop_grace_period: 1m # time to finish saving a recording
```

**Linux with systemd:** save this as `~/.config/systemd/user/ofscraper-watch.service`, with the path `which ofscraper` gives, then run the commands under it:

```ini
[Unit]
Description=OF-Scraper watcher

[Service]
ExecStart=%h/.local/bin/ofscraper --live-watch --auth-fail --no-rich -p normal
Restart=always
RestartSec=60
# a failed login needs you
RestartPreventExitStatus=3
KillMode=mixed

[Install]
WantedBy=default.target
```

```sh
systemctl --user daemon-reload
systemctl --user enable --now ofscraper-watch
loginctl enable-linger   # keeps it running after you log out
```

Add `--download-new creator_a,creator_b` to also download those creators' new posts as they appear, or `--daemon 180` with your usual options for a full scrape every 3 hours beside it.

</details>

<details>
<summary><b>Migrating from DIGITALCRIMINALS' script</b></summary>

OF-Scraper is built to make the move easy. See the [Migration Guide](MIGRATION.md).

</details>

<details>
<summary><b>Reporting a bug or asking for a feature</b></summary>

- Open an [issue](https://github.com/datawhores/OF-Scraper/issues), or ask in the [Discord](https://discord.gg/wN7uxEVHRK).
- Bug reports need a log (run with `--log debug`) and your config. Reports without them will be closed.
- Feature requests are welcome as issues or in [Discord Suggestions](https://discord.com/channels/1093562233612673097/1094440464091975780).
- For a private report, open a ticket in the Discord ticket channel. Only you and the admins can see it.

</details>

<details>
<summary><b>Can I make it slower, to be easier on my account?</b></summary>

Set `OFSC_CAREFUL=true` before running. The scraper then makes fewer requests at once, waits longer between them, reads one page at a time and downloads at most 2 files at once. Scans take noticeably longer.

Some people have been asked by OnlyFans to verify their account after downloading a lot. Nobody outside OnlyFans knows what causes that, so it isn't known whether this setting helps. `--after`, or incremental downloads, also cuts the number of requests, because older posts aren't read again.

| Setting | Normally | With `OFSC_CAREFUL` |
|---|---|---|
| `OFSC_API_REQ_SEM_MAX`: requests at once | 12 | 2 |
| `OFSC_REASONABLE_MAX_PAGE`: parts a scan is split into | 50 | 1 |
| `OFSC_REASONABLE_MAX_PAGE_MESSAGES`: the same for messages | 80 | 1 |
| `OFSC_SESSION_MIN_SLEEP`: seconds between requests | 0.5 | 3 |
| `OFSC_RATE_LIMIT_NUM_TRIES`: tries when OnlyFans says to slow down | 8 | 3 |
| `performance_options.download_sems`: downloads at once | 6 | 2 at most |

Each can also be set by itself, and your own value is then used with `OFSC_CAREFUL` too. To allow more downloads at once with it, set `MAXFILE_SEMAPHORE`.

</details>

## 📜 About

OF-Scraper started as a fork of the original onlyfans-scraper. With support from the community and steady updates, the code has been largely rewritten since. Some changes are listed in [CHANGES.md](CHANGES.md); the rest are in the commit history and the [release notes](https://github.com/datawhores/OF-Scraper/releases).

## 💖 Support

If OF-Scraper is useful to you, you can support its development:

<a href="https://www.buymeacoffee.com/datawhores"><img src="https://www.buymeacoffee.com/assets/img/custom_images/orange_img.png" alt="Buy Me A Coffee" height="41"></a>

<table>
  <tr>
    <th>BTC</th>
    <th>ETH</th>
  </tr>
  <tr>
    <td><a href="https://raw.githubusercontent.com/datawhores/OF-Scraper/main/donate/btc"><img src="https://github.com/datawhores/OF-Scraper/assets/67020411/c96d0c22-b015-4ffc-b09e-6f246ae10fba" alt="BTC address" height="100"></a></td>
    <td><a href="https://raw.githubusercontent.com/datawhores/OF-Scraper/main/donate/eth"><img src="https://github.com/datawhores/OF-Scraper/assets/67020411/d9df33e9-a8ac-4574-91dd-1cb5a20f7201" alt="ETH address" height="100"></a></td>
  </tr>
</table>

## ⚖️ Disclaimers

1. This tool isn't affiliated, associated or partnered with OnlyFans or Fansly in any way, and isn't authorized, endorsed or sponsored by them. All OnlyFans trademarks belong to Fenix International Limited.
2. This is a theoretical program for educational purposes only. It may or may not work. If you use it, you accept full responsibility and indemnify the creator, hosts, contributors and everyone else involved from any and all responsibility.
