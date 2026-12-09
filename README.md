# Forum Watches for calibre

[Инструкция на русском](README.ru.md) · [Download the plugin](https://github.com/RikCost/calibre-forum-watches/releases/latest)

Forum Watches checks watched threads on [Questionable Questing](https://forum.questionablequesting.com/), [SpaceBattles](https://forums.spacebattles.com/) and [Sufficient Velocity](https://forums.sufficientvelocity.com/). It detects new threadmarks and passes selected works to [FanFicFare](https://github.com/JimmXinu/FanFicFare) for EPUB downloads and updates.

## Requirements

- calibre 8.0 or later, with FanFicFare installed and enabled.
- An account on each forum you want to check. The public release was tested on Windows with calibre Portable 9.20 and FanFicFare 4.63.

## Install

1. Download **Forum Watches.zip** from [Releases](https://github.com/RikCost/calibre-forum-watches/releases/latest).
2. In calibre, open **Preferences → Plugins → Load plugin from file** and select the ZIP.
3. Add **Watches** to the toolbar if prompted, then restart calibre.

## Use

Open **Watches** to see results and the live log. Use the arrow beside the toolbar button to open the command menu.

| Command | What it does |
| --- | --- |
| **Collect links** | Reads only Watches pages for one forum or all three. Send links to FanFicFare as soon as the collection finishes. |
| **Check threadmarks** | Checks one forum or all three. The first check records existing threadmarks. Subsequent checks show new threadmarks and newly watched works. |
| **Resume check** | Continues unfinished checks for the selected forum or all forums. Progress is saved locally, including after a stop or HTTP 429. If the forum asks the plugin to wait, the log shows when it can resume. |
| **Download updates** | Sends works with new threadmarks and newly watched works to FanFicFare. |
| **Download missing works** | For the selected forums, sends links missing from the current library, including threads whose threadmarks have yet to be checked. Review the list in FanFicFare if you also watch discussion threads. |
| **Update library books** | Asks FanFicFare to update existing EPUBs whose identifiers point to one of the three forums, including works outside Watches. |
| **About Forum Watches** | Opens a summary of the commands. |

Use the **Forum sign-in** tab to sign in manually. Automatic sign-in uses `username` and `password` from the corresponding forum section of FanFicFare’s `personal.ini`. If a forum requests two-factor authentication or a browser check, finish signing in manually.

The interface and log use Russian when calibre is set to Russian and English for other calibre languages. The plugin keeps forum sessions and scan progress in the local calibre configuration. Keep `personal.ini`, browser data and private watch lists out of public bug reports.

## Build from source

```sh
python scripts/build.py
```

The script writes `dist/Forum Watches.zip`. The archive contains the plugin entry point, import marker and resources at the ZIP root, as described in the [calibre plugin guide](https://manual.calibre-ebook.com/creating_plugins.html). Install it through **Load plugin from file** or run `calibre-customize -a "dist/Forum Watches.zip"`.

## License

[GNU General Public License, version 3 or later](LICENSE).
