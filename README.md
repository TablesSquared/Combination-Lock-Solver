# BruteLock

Windows tool that clicks a game's on-screen keypad through every combination, with resume and pixel-based success detection.

## 1. Installation & Setup

Requires Windows and Python 3.10+.

```bash
git clone https://github.com/TablesSquared/BruteLock.git
cd BruteLock
pip install PySide6-Essentials pynput
python game_combination_mapper.py
```

```
BruteLock/
├── game_combination_mapper.py   # the app
├── layout.json                  # created by "Save layout"
└── checkpoint.json              # created automatically while running
```

Optional exe:

```bash
pip install pyinstaller
pyinstaller --onefile --noconsole game_combination_mapper.py
```

## 2. Operation

1. Click **Show / reset overlays**. Drag each dot onto its matching game button (`1`-`9`, `0`).
2. Tick the optional dots as needed: **OK** (confirm button), **R** (reset button), **W** (watch pixel).
3. Success detection: place the **W** dot on something that changes when the code is right, then click **Capture baseline**.
4. Set **Combination length** and the delays.
5. Optional: add custom codes to try first, or import a `.txt` (space, comma or newline separated).
6. Optional: tick **Advanced** to open the Advanced tab and define your own symbol set (emojis, letters, multi-character tokens). The list order is the search order.
7. Click **Save layout** so the dot positions load next time.
8. Click **Run test cycle** with a known code to check the clicking.
9. Move this window off the game area, then press **F6**.

| Key | Action |
|-----|--------|
| F6 | Run |
| F7 | Stop (saves checkpoint) |
| F8 | Kill |
| Mouse to top-left corner (0,0) | Fail-safe stop |

The app resumes from the last checkpoint on the next run. Use **Clear checkpoint** to start over.

## 3. How It Works & Debugging

```
per attempt:
  [Reset x N] -> [Digit clicks] -> [Confirm] -> [Scan W pixel]
                                                    |
                                    changed > tolerance -> HIT, stop
                                    unchanged           -> next code

order: custom codes -> full search (symbols ^ length)
```

- Codes are tried in symbol-list order, and progress is saved to `checkpoint.json` every 2 s.
- A checkpoint only resumes if the length and symbol set match; otherwise clear it.
- Codes not in the active symbol set are skipped on import.

| Problem | Fix |
|---------|-----|
| Clicks miss buttons | Re-place the dots, then **Save layout** |
| False HIT or no HIT | Recapture the baseline, or adjust **Tolerance** and **Settle** |
| Game misses clicks | Raise **Move settle**, **Click hold time** or the delays |
| "Window in the way" | Move the app off the game area |
| "Checkpoint mismatch" | Click **Clear checkpoint** |
| Won't stop | F8, or move the mouse to (0,0) |