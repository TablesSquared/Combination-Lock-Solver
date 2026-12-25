# Combination Lock Solver

Brute-forces on-screen combination locks in video games, trying my educated guesses before searching everything else. I built this to open in-game keypads without typing in each code by hand.

## Overview

The app (window title "Game Combination Mapper") is a single script, `BruteLock.py`. I place a marker dot over each button of the lock, and it then clicks through the codes:

1. The custom codes (the educated guesses) that I typed or imported, in list order.
2. Every combination of the chosen length, in symbol order.

It can stop by itself when a chosen pixel changes colour, and it saves its position so a long run can be resumed. It does not generate guesses of its own.

## Requirements

- Windows (it sends mouse input and reads pixels through the Win32 API)
- Python 3.10 or newer
- Packages: `PySide6-Essentials`, `pynput` (in `requirements.txt`)

## Setup

```powershell
git clone https://github.com/TablesSquared/Combination-Lock-Solver.git
cd Combination-Lock-Solver
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python BruteLock.py
```

The repo includes my own `layout.json` and `checkpoint.json`. The dots therefore load at my screen positions, and the first run stops with "Checkpoint mismatch". Before using it, press **Clear checkpoint**, drag the dots into place and press **Save layout**.

## Operation

1. Press **Show / reset overlays** and drag each dot onto its button (`1`–`9`, `0`).
2. Tick **Confirm button (OK dot)** and **Reset button before each attempt (R dot)** only if the lock has them, and place those dots.
3. For automatic stopping, tick **Stop when watched pixel changes (W dot)**, place the W dot on something that changes when the lock opens, and press **Capture baseline**.
4. Set the **Combination length** and add any guesses (**Add** or **Import .txt**, separated by spaces, commas or new lines).
5. Press **Save layout**.
6. Enter a code under **Debug — run one cycle** and press **Run test cycle** to check the clicking.
7. Move the window away from the dots, then press **F6**.

| Key | Action |
|---|---|
| F6 | Run |
| F7 | Stop and save the checkpoint |
| F8 | Quit immediately (without a final save) |
| Mouse held at the top-left corner (0, 0) | Fail-safe stop, checked once per attempt (without a final save) |

For locks that use letters or other symbols, tick **Advanced (custom symbol set)** and edit the list on the **Advanced** tab. List order is search order.

### Settings

| Setting | Default | Range |
|---|---|---|
| Combination length | 8 | 1–9 |
| Delay between digits | 100 ms | 0–60000 ms |
| Delay between stages | 100 ms | 0–60000 ms |
| Move settle before click | 50 ms | 0–1000 ms |
| Click hold time | 30 ms | 0–1000 ms |
| Reset press attempts | 1 | 1–10 |
| Start countdown | 3 s | 0–60 s |
| Tolerance (per RGB channel) | 30 | 0–255 |
| Settle (before the pixel check) | 30 ms | 0–5000 ms |

## Architecture

```
BruteLock.py       the app
layout.json        dot positions, symbol set and baseline colour
checkpoint.json    progress; saved about every 2 s during the full search
requirements.txt
```

Each attempt is: reset, digits, confirm, pixel check. A change must still be there 100 ms later to count as a success.

## Debugging

| Problem | Fix |
|---|---|
| Clicks miss the buttons | Re-place the dots, then **Save layout** |
| Game misses clicks | Raise **Move settle**, **Click hold time** or the delays |
| False success, or success not detected | Capture the baseline again, or adjust **Tolerance** and **Settle** |
| "Window in the way" | Move the app off the dots |
| "Checkpoint mismatch" | The length or symbol set has changed; press **Clear checkpoint** |

## Limitations

- The search space grows quickly: 8 digits is 100,000,000 codes, which is not practical to finish at clicking speed. Good guesses or a shorter length matter.
- Once the custom codes have been completed, a resumed run skips them, including any added since; clear the checkpoint to run them again.
- Without the W dot it cannot tell that the lock has opened.
- Keep the game window still and visible, and do not use the mouse during a run.
- Some games may ignore simulated input or forbid automation; check the rules before using it, especially online.
- There are no automated tests. For this README I checked that the script compiles; I did not run it against a game.
