# notes — Whiteboard Photo Organizer (Version 1)

`notes` files your Android camera photos of class whiteboards into subject folders using your class timetable, builds a clean compressed `class.pdf` per class, and backs everything up to Google Drive with `rclone copy`.

## Rules It Never Breaks
- **Read-only on Camera**: Never moves, edits, or deletes anything in `DCIM/Camera`.
- **No duplicates**: Tracks every filed and dropped photo by SHA-256 in SQLite. (Note: SHA-256 catches exact copies only, not recompressed WhatsApp forwards.)
- **Safe backup**: Uses `rclone copy` (never `rclone sync`), and marks items synced only on exit code `0`.
- **Safe removals**: Removing a filed copy only deletes inside `Uni/` and rebuilds (or removes) that class's `class.pdf`; origins in `DCIM/Camera` are untouched.

## Quick Start (Termux)
1. Install Termux from F-Droid, then run:
   ```bash
   pkg update && pkg upgrade -y
   pkg install -y python python-pillow rclone
   termux-setup-storage
   ```
2. Configure `rclone` with a remote named `gdrive` (`rclone config`).
3. Install `notes`:
   ```bash
   chmod +x install.sh
   ./install.sh
   ```
4. Set up your subjects and timetable — either in the browser (easiest, no terminal prompts):
   ```bash
   notes ui
   ```
   or in the terminal:
   ```bash
   notes setup
   ```
5. Check everything:
   ```bash
   notes doctor
   ```

## Daily Workflow (~1 minute)
1. Run `notes` (or `notes 2026-12-24` to catch up on an older day).
2. Review the numbered list:
   - `-1,4` — drop photos 1 and 4 (remembered so they won't appear again)
   - `2=PHY` — change photo 2's subject to `PHY`
   - `3-6=CAL` — change photos 3 through 6 to `CAL`
   - `o 2` — open photo 2 in your phone gallery (`termux-open`)
   - `Enter` — confirm, copy, build `class.pdf`, and back up
   - `q` — quit without making any changes

## Web UI (`notes ui`)
Run a local web interface on Linux or Termux (binds to `127.0.0.1` only, opens your browser):
```bash
notes ui 2026-12-24
notes ui --port 8765 --no-open --dry-run
```
The interface uses a calm sidebar on desktop (and a responsive top bar on mobile) with inline SVG icons and zero external CDNs.

`notes ui` starts even with **no `config.toml`** and walks you through a guided **3-step first-run wizard**:
1. **Folders** — pick your camera and notes folders with the built-in **Browse...** folder picker (shows how many photos are inside, plus **+ Create Folder** to make a new folder on the spot) and live path checks
2. **Subjects & Classes** — add your subjects and weekly class times
3. **Finish** — live health check, then open the Inbox

Technical paths and tuning options stay tucked under **Advanced Options** with safe defaults. **Preview Mode (Dry-Run)** is in Settings and shows a warning banner while active.

If an older `config.toml` has a broken path (for example `timetable_path = "."`, `dcim_dir = "."`, or a file/folder swapped by mistake), `notes ui` does not crash: it prints a notice, repairs those fields to safe defaults in memory, and opens **Settings → Folders & Preferences** so you can review and click **Save Settings**. The interactive `notes setup` wizard also refuses `.`, `..`, and file paths in folder fields. Other CLI commands still reject a broken config with a clear error.

Internal file paths (`ledger.db`, `queue.json`, `timetable.toml`) stay collapsed under **Advanced Options** so normal setup only asks for your Camera folder and Uni folder.

The daily UI has five sections:
- **1. Inbox** — plain-English subject badges, one-tap class buttons for unknown photos, bulk selection hidden until needed, skipped-photo restore, and clickable pills for past dates with unsorted photos
- **2. My Notes** — a hierarchical explorer: **Semester → Subject → Folder (Class Boards / Drive Files / Assignments / Other) → Date**. Open `class.pdf`, use **+ Add More Here** to append photos to an older class date, change subjects and **Save Subject Moves**, **Remove** a filed copy inside `Uni/` (rebuilds `class.pdf`), **Undo Last Filing**, and view batch history
- **3. PDF Studio** — combine selected subjects, a date range, and/or hand-picked photos into one study PDF. Add an optional **Title**, a **Typed Cover Note** for page 1, and full date divider headings; files are saved into `Uni/<Semester>/Exports/` and listed under Previously Exported PDFs
- **4. Add Files** — multi-file drag & drop / picker, or **Browse Device Folders for Files...** to pick files already on the device without typing paths. Set Subject, Date, and Folder (`Drive Material`, `Assignment`, `Other`, or `Class Board`); class uploads automatically rebuild `class.pdf`. If no subjects exist yet, the app guides you to Settings instead of showing empty dropdowns
- **5. Settings** — **Timetable & Subjects** (weekly semester/summer slots plus dated cancel/move/makeup overrides with overlap checks), **Folders & Preferences** (all paths via folder browser, grace window, PDF quality, Preview Mode), and **Backup & Health** (status cards, live Doctor checks, manual backup)

Dates are shown in a dyslexia-friendly long format everywhere (`Thursday, 24 December 2026`, or `24 December 2026` where space is tight), including PDF Studio divider pages.

Stop it with **Quit App** in the sidebar or `Ctrl+C` in the terminal.

## All Version 1 Commands
- `notes` — file today's camera photos
- `notes 2026-12-24` — file photos from a specific date
- `notes ui [YYYY-MM-DD] [--port 8765] [--no-open] [--dry-run]` — local web GUI
- `notes setup` — interactive wizard for config, subjects, and folders
- `notes doctor` — checks storage, Pillow, `rclone`, and timetable overlaps
- `notes undo` — reverses the last local filing (warns that Drive copies stay)
- `notes fix 2026-12-24` — move already-filed photos to another subject and rebuild PDFs
- `notes add file.pdf CAL [--date 2026-12-24] [--type drive|assignment|other|class]` — add teacher files or friends' photos
- `notes status` — pending uploads, unsorted photos, last backup, storage used
- Add `--dry-run` to `notes`, `setup`, `undo`, `fix`, or `add` to preview without writing.

## Timetable Overrides & Summer Switch
Use **Settings → Timetable & Subjects** in `notes ui`, or edit `~/.config/notes/timetable.toml` under `[[overrides]]` to `cancel`, `move`, or add a `makeup` class for a specific date without touching your weekly slots.
Subject codes must be 1–16 uppercase letters, digits, `_`, or `-` (for example `CAL`, `PHY`, `CS101`).
To switch between semester and summer schedules, change **Active Schedule** in **Settings → Folders & Preferences**, or edit `active_term = "summer"` in `~/.config/notes/config.toml`.

## If Something Breaks
| Problem | Fix |
| :--- | :--- |
| `notes: command not found` | Run `chmod +x install.sh && ./install.sh`. On Linux add `export PATH="$HOME/.local/bin:$PATH"` to your shell profile. |
| `Config points to a folder` / `[Errno 21]` or a path error | Open `notes ui`: broken file-path fields are auto-repaired and **Settings → Folders & Preferences** opens for review. Click **Save Settings**. Or delete `~/.config/notes/config.toml` (your `Uni/` notes stay safe) and reopen `notes ui`. |
| Camera folder shows "No permission" (Android) | Run `termux-setup-storage` and allow access. |
| Backup offline/failed | Local files and PDFs are already saved. When online, use **Settings → Backup & Health → Back Up to Google Drive Now**, or re-run `rclone config reconnect gdrive:`. |
| Photos not matching a class | Pick the subject on the photo card, or add a dated override under **Settings → Timetable & Subjects → Special Date Overrides**. For photos with no EXIF time, use **Add Files**. |
| Wrongly skipped a photo | In **Inbox** on that date, expand **Skipped photos on this date** and click **Restore**. |
| Need a folder that doesn't exist yet | In any **Browse...** / folder picker, type a name in the **+ Create Folder** box and create it in place. |
| Removed the wrong filed copy | Original camera photos are never deleted. Re-add it from **Inbox** (if not yet skipped) or use **Add Files** / **+ Add More Here**. |
| Port 8765 already in use | Click **Quit App** in the old window or run `notes ui --port 8766`. |
| Corrupted config/ledger, want a fresh start | Delete `~/.config/notes/config.toml` (your `Uni/` PDFs and `DCIM/Camera` are safe) and reopen `notes ui`. |
