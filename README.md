# BuzzBuzz

A fast, tiny autoclicker for Windows, made with Roblox Bedwars in mind. It is built to stay smooth on low-end PCs: about 10 MB, almost no RAM or CPU while idle, and clicks never stutter when your FPS drops.

<!-- Add a screenshot: upload screenshot.png to this repo, then delete this line and the line below's comment marks -->
<!-- ![BuzzBuzz](screenshot.png) -->

## Features

- **Hold, Toggle, or Both** activation: hold the key to click, or press once to start and stop
- **Any key, mouse button, or key combo as a keybind**, like `Shift + T` or `Ctrl + D`, including mouse side buttons
- **Live clicks-per-second readout** with a speed graph, plus speed variation, start delay, double click, and click limits
- **Emergency stop key**
- **Only click while Roblox is focused** (optional)
- **Presets and share codes**: copy your setup as a short code and send it to a friend (keybinds are not included)
- Dark and light theme

## Download

Get `BuzzBuzz.exe` from the [Releases](../../releases) page. No installer needed, just run it.

## How to use

1. Open BuzzBuzz and pick your speed.
2. Choose a mode, click a keybind box, then press the key, mouse button, or combo you want (hold them together, then let go).
3. Switch to your game and use your keybind.

Your settings are saved in `%APPDATA%\BuzzBuzz`. Delete that folder to reset everything.

## Antivirus / SmartScreen warning?

Autoclickers work by watching your keys and sending clicks, which is exactly what some antivirus tools look for, so BuzzBuzz can get flagged by mistake (a false positive). What you can do:

- BuzzBuzz is open source. Everything it does is in `BuzzBuzz.py`, and it makes no network connections.
- The release exe is built automatically by GitHub from this source code.
- Compare your download with the SHA-256 hash on the release page. In PowerShell: `Get-FileHash .\BuzzBuzz.exe`
- If you'd rather not trust the exe, build it yourself (below).
- Windows SmartScreen: click **More info**, then **Run anyway**.

## Build it yourself

You need Python 3.10+ on Windows. Run `build.bat`. The exe appears in `dist\`.

## Disclaimer

BuzzBuzz is not affiliated with or endorsed by Roblox. Third-party tools can break a game's rules, so use it at your own risk.

## License

MIT
