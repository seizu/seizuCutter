<p align="center">
  <img src="docs/logo.svg" alt="SeizuCutter" width="460">
</p>

<p align="center">
  Turn your Bambu Lab printer into a vinyl cutter with a drag knife.
</p>

<p align="center">
  <a href="https://youtu.be/kgBC5nVcAjs"><img src="https://img.youtube.com/vi/kgBC5nVcAjs/maxresdefault.jpg" alt="SeizuCutter explainer video" width="640"></a><br>
  <sub><a href="https://youtu.be/kgBC5nVcAjs">Watch the explainer video</a></sub>
</p>

<p align="center">
  <b>Windows:</b> <a href="https://github.com/seizu/seizuCutter/releases/latest">download the installer</a> (<code>SeizuCutter-&lt;version&gt;-setup_win.exe</code>) &nbsp;·&nbsp; <b>macOS / Linux:</b> see <a href="#installation">Installation</a>
</p>

## What it does

SeizuCutter is a desktop app that drives a Bambu Lab printer as a cutting plotter. A cutter attachment with a spring loaded drag knife holder is mounted on the print head. You load an SVG file (or a flat STL), place the motif on the bed and cut it.

Everything runs from SeizuCutter over your local network: calibration, jogging, starting and monitoring the job. You do not need Bambu Studio, the Bambu cloud or the Bambu app. Intended materials are vinyl and plotter foil (kiss cut), heat transfer vinyl (HTV), paper and card, and stencil film (Mylar).

While cutting, the printer does not heat and does not extrude. The Bambu start routines (purging, nozzle wipe, filament cut) do not run.

<p align="center">
  <img src="docs/seizuCutterUI.jpg" alt="SeizuCutter user interface with bed preview, placement and camera" width="800">
</p>

Features:

- SVG and flat STL import, placement on the bed with a live preview
- Guided calibration: homing without the cutter, Z calibration on the material, knife offset, soft limits
- Material profiles with speeds, preload, passes, overcut, knife offset and corner handling
- Phone remote control in your home network for calibration and jogging (QR code, no app needed)
- Printer camera view (P1 built in, X1 via ffmpeg)
- Several printer profiles, each with its own calibration
- Built-in simulator to try everything without a printer
- User interface in English, German and Spanish

## Hardware

The cutter attachment is on MakerWorld:

**[SeizuCutter cutter attachment on MakerWorld](https://makerworld.com/en/models/3564112)**

It is a remix of [UMTS (Universal Modular Tool System) by Falu Mendy](https://makerworld.com/en/models/2029113) and holds a standard Roland style drag knife holder.

The print files (STL and 3MF) are also in this repository, sorted by printer model, in the [models](models) folder.

## Supported printers and status

The app is built for printers with a 256 x 256 mm bed: X1 Carbon, X1E, P1S and P1P. In the app they appear as the models X1 and P1.

| Printer | Status |
|---|---|
| P1S | Tested on the real printer (firmware 01.10.00.00), released |
| P1P | Uses the P1 profile, not tested separately |
| P2S | Not tested. Print files are in [models/P2S](models/P2S), the app has no P2S profile yet |
| X1 Carbon, X1E | Locked as "hardware test pending" until the hardware test is done |
| A1, A1 mini | Placeholders, locked, a dedicated cutter attachment is still needed |

As long as a model is locked, SeizuCutter sends no movement to the real printer. The camera and the simulator still work. If you own an X1 and want to help, the hardware test is described in [docs/hardware-test.md](docs/hardware-test.md). After the test you release your printer in the settings yourself, no code change is needed.

| Operating system | Status |
|---|---|
| Windows 10 / 11 | Tested |
| macOS | Tested |
| Linux | Tested (Linux Mint, Ubuntu 24.04 base) |

## Requirements

- The printer is in **LAN mode** and **Developer Mode** is switched on (printer display, settings, network). Both are mandatory. Without Developer Mode, firmware 01.08 and newer accepts the commands but executes nothing.
- An SD card in the printer.
- Computer and printer in the same network.
- The printer's IP address, serial number and access code (all shown on the printer display).
- Tip: reserve a fixed IP address for the printer in your router (DHCP reservation), so the address does not change after a restart.
- Optional: ffmpeg, only for the X1 camera. The P1 camera needs nothing extra.

You do **not** need to install Python yourself. SeizuCutter uses [uv](https://docs.astral.sh/uv/), which downloads the right Python version and all packages on the first start.

## Installation

### Windows: installer

Download `SeizuCutter-<version>-setup_win.exe` from the [latest release](https://github.com/seizu/seizuCutter/releases/latest) and run it. By default SeizuCutter is installed for your user only, without admin rights. You can choose another folder or an installation for all users. The installer creates a Start menu entry and, if you like, a desktop icon. To update, run the installer of the new version. Your settings are kept.

The release also has a portable ZIP (`SeizuCutter-<version>-windows.zip`). Unpack it anywhere and double-click `seizucutter.exe`.

The installer and the program are not signed. On the first start Windows may show "Windows protected your PC". Click **More info**, then **Run anyway**. SeizuCutter needs the Microsoft WebView2 runtime, which Windows 10 and 11 usually have already.

### macOS, Linux, or Windows without installer

This way runs SeizuCutter from the source code and always works with the newest state on GitHub.


1. Download the project: on GitHub click **Code**, then **Download ZIP**, and unpack the ZIP to a folder of your choice.
2. Start SeizuCutter:
   - **Windows:** double-click `start-windows.bat`.
   - **macOS / Linux:** open a terminal in the unpacked folder and run `sh start.sh`.

On the first start the script installs uv if it is missing, then uv downloads Python and all packages. This takes a few minutes once. Every later start is quick. To start SeizuCutter again, run the same script.

If Windows shows "Windows protected your PC" for the `.bat` file, click **More info**, then **Run anyway**.

### Installing uv by hand

If you prefer to install uv yourself (or the script could not do it):

**Windows** (Command Prompt or PowerShell):

```
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

or with winget:

```
winget install --id=astral-sh.uv -e
```

**macOS and Linux:**

```
curl -LsSf https://astral.sh/uv/install.sh | sh
```

On macOS, Homebrew works too: `brew install uv`.

Close and reopen the terminal afterwards so that the `uv` command is found. Then, in the project folder:

```
uv run seizucutter
```

### Linux notes

On Linux the app window uses Qt, which uv installs together with the other packages. Qt needs a few system libraries that some distributions lack. On Debian, Ubuntu and Linux Mint, `start.sh` checks them and offers to install missing ones with `sudo apt-get install`. To install them yourself:

```
sudo apt install libxcb-cursor0 libegl1 libxkbcommon-x11-0
```

### For advanced users: install as a command

With git installed you can install SeizuCutter as a command without downloading the ZIP:

```
uv tool install git+https://github.com/seizu/seizuCutter
seizucutter
```

Update later with `uv tool upgrade seizucutter`.

## Try it without a printer

The simulator accepts all commands, reports plausible states and progress and moves nothing. You can go through the whole interface, the calibration and a job start with it.

- Windows: `start-windows.bat --simulate`
- macOS / Linux: `sh start.sh --simulate`
- or in the project folder: `uv run seizucutter --simulate`

## First run on the real printer

Keep your hand on the emergency switch for every movement (see [Safety](#safety)).

1. **Printer profile:** tab *Settings*, section printer: enter a name, the model (P1 for P1S and P1P), the printer IP, serial number and access code, then *Save* and *Connect*.
2. **Cutting mat:** put the cutting mat on the bed before homing. The nozzle probes the mat, so Z0 is the mat surface.
3. **Homing without cutter:** tab *Calibration*, *Homing without cutter*. Remove the cutter first. Homing only runs without the cutter, because the nozzle probes the bed and the knife tip sits lower than the nozzle.
4. **Mount the cutter** without switching the printer off and without pushing the head by hand. Otherwise the reference is lost.
5. **Check your setup:** tab *Settings*, *Knife below nozzle* (default 40 mm) and *Spring travel* (default 10 mm).
6. **Z calibration:** put the material you want to cut on the mat, start *Z calibration*, confirm *Cutter mounted* and *Material is in place*, then lower the knife with *Knife down* in small steps until it touches the material. A sheet of paper between knife and material works well as a feeler gauge.
7. **Knife offset (optional):** the P1 default is X -26.6 mm, Y -35.3 mm, measured on a P1S. If your cuts are shifted, use *Cut offset cross* and then *Measure offset*, the app guides you through it.
8. **Limits (optional):** *Determine limits* is only needed after changes to the attachment. On the P1S the defaults fit.
9. **First cut:** tab *File*, *Open file* (a small 20 x 20 mm square is a good start), then tab *Cut*, choose the material, check the preview and press *Start cutting*. Confirm the questions and read the safety notice.

Instead of starting the steps one by one, *Calibrate step by step* in the *Calibration* tab guides you through what is missing.

The printer loses its reference after every power off, and also after about 20 minutes without movement (it switches the motors off). SeizuCutter notices this and asks for a new homing. The setting *Keep the printer's motors on* prevents the switch off with a tiny movement every 15 minutes.

## Phone remote control

You can calibrate and jog from your phone in your home network, handy when the printer is not next to the computer.

1. Tab *Calibration*, section *Phone remote control*, click *Switch on*. A QR code appears.
2. Scan it with a phone in the same Wi-Fi.
3. On Windows the firewall asks on the first start. Allow access in **private networks** only.

If the phone cannot reach the page, open *Phone cannot reach the PC?* below the QR code in the app. It explains the firewall and network settings. The remote uses port 8765 without HTTPS, so use it only in your home network and switch it off afterwards.

## Safety

- A real emergency stop is only possible in hardware. Put an emergency switch or a switchable power strip in the printer's power line, within reach. Do not run any movement on the real printer without it.
- The *Emergency stop* button in SeizuCutter sends `stop`, never `pause`. On the P1S, pause moves the head to the filament cutter lever, which must never be triggered with the cutter mounted. That is why there is no pause button.
- After an emergency stop SeizuCutter lowers the bed to the maintenance height and moves the head to the park position.
- The cut runs on its own on the printer. If the connection drops or SeizuCutter crashes, only the printer display or the power switch can stop it. SeizuCutter shows a red banner when the connection is lost.
- Never home the printer with the cutter mounted.

## Configuration files

Printer profiles, settings, materials and calibration are stored in the configuration folder:

- Windows: `%LOCALAPPDATA%\seizucutter`
- macOS: `~/Library/Application Support/seizucutter`
- Linux: `~/.config/seizucutter`

The environment variable `SEIZUCUTTER_CONFIG_DIR` changes the folder. The access code is stored in plain text in `printers.json`, the app never shows it.

### Log file

SeizuCutter writes its log, including errors, to `seizucutter.log`. If you report a problem, please attach this file.

- Windows: `%LOCALAPPDATA%\seizucutter\Logs`
- macOS: `~/Library/Logs/seizucutter`
- Linux: `~/.local/state/seizucutter/log`

The file is limited to 1 MB, the three previous files are kept as `seizucutter.log.1` to `.3`. The environment variable `SEIZUCUTTER_LOG_DIR` changes the folder.

## Development

Run from source:

```
uv run seizucutter --simulate
```

Hardware test tool (steps and options):

```
uv run python tools/hardware_test.py --help
```

With `--dry-run` you can look at the payloads of a step without a printer.

New languages: add `src/seizucutter/ui/web/i18n/<code>.json` with all keys of `en.json` and the key `lang.name` for the display name. The language then appears in the selection automatically.

### Windows package

Releases are built by GitHub Actions ([.github/workflows/release.yml](.github/workflows/release.yml)). Set the new version in `src/seizucutter/__init__.py`, commit, then push a tag with the same version, for example `git tag v0.9.2` and `git push origin v0.9.2`. The workflow builds the installer and the portable ZIP and attaches both to a new release. The tag must match the version in `__init__.py`, otherwise the build stops.

To build locally, from the project folder:

```
uv run --extra dev pyinstaller packaging\seizucutter.spec
```

The result is in `dist\seizucutter` (a folder with `seizucutter.exe`, no console window). For the installer, install [Inno Setup 6](https://jrsoftware.org/isinfo.php) and run:

```
iscc -DAppVersion=0.9.2 packaging\seizucutter.iss
```

The program icon is `packaging/seizucutter.ico`, made from `packaging/seizucutter_icon.png`.

## Credits

- Cutter attachment: remix of [UMTS (Universal Modular Tool System) by Falu Mendy](https://makerworld.com/en/models/2029113)
- SeizuCutter cutter attachment: [MakerWorld](https://makerworld.com/en/models/3564112)
- Software built with [Claude Code](https://claude.com/claude-code) support

## Disclaimer

You use SeizuCutter, the cutter attachment and this documentation entirely at your own risk. The software moves a real machine with a sharp blade. You are responsible for your printer, your setup and your own safety. The authors accept no liability for damage to printers, attachments, materials or other property, or for injuries, data loss or any other harm, whether caused by the software, by errors in it or by its use.

Using SeizuCutter requires LAN mode and Developer Mode on your printer and runs the printer outside of its intended use. This may affect your warranty.

SeizuCutter is an independent project. It is not affiliated with, endorsed by or supported by Bambu Lab. Bambu Lab and all printer model names are trademarks of their respective owners.

## License

[MIT license](LICENSE)
