# ProPrint: ICC-accurate printing for the Canon PRO-10S

A replacement for Canon Print Studio Pro. Start it with:

```
./proprint.sh
```

It opens in your browser at http://127.0.0.1:8765 and is only reachable from this Mac. `./proprint.sh photo.tif` opens with that image already loaded.

## As a Mac app

```
packaging/build.sh 1.0.0
```

builds `dist/ProPrint.app` and `dist/ProPrint-1.0.0.dmg`. Open the DMG and drag ProPrint to Applications. The app contains Python and every library it needs; the only other requirement is the Canon PRO-10S driver. It runs on macOS 14 or later, on the processor type it was built on (Apple silicon or Intel).

- It has its own window, opens photos dropped on its Dock icon or through Finder's *Open With*, and warns if you quit before a print has reached the macOS queue.
- It uses port 18765, so it can run next to `./proprint.sh`. Presets and settings saved in the browser version are separate from the app's.
- The server log is `~/Library/Logs/ProPrint.log`.
- The build is signed ad-hoc. On another Mac, macOS blocks the first start: allow it under System Settings → Privacy & Security → *Open Anyway*. To avoid that, build with `SIGN_ID="Developer ID Application: …"` and notarize the DMG (needs a paid Apple Developer account; not tested yet).

Every push to `main` also builds the app on GitHub (Apple silicon) and publishes it under [Releases](https://github.com/Vegtory/canon-proprint/releases), with the commits since the previous release as release notes. The version is `SERIES` in `.github/workflows/release.yml` plus the run number. Put `[skip ci]` in a commit message to push without a release.

## Usage

The window is the paper. The panel on the right has three sections, top to bottom, and the Print button stays at the bottom.

1. **Open a photo**: drop it anywhere on the window, click the empty page, or press ⌘O. JPEG, TIFF (8/16-bit), PNG, HEIC, PSD, RAW and WebP all work; anything macOS can open will load.
2. **Paper**: media type, paper size, then **Borders**: *Standard*, *Borderless* or *30 mm art*. Only options the PRO-10S driver accepts for that media can be clicked. Fine-art, matte-art and canvas media allow only 30 mm art margins; all photo papers allow borderless (measured with the driver). Quality levels the driver doesn't honour are greyed out. Feed switches to the right slot when you change media.
   **Custom size…** (bottom of the paper list) takes any width × length the driver allows (89–355.6 mm wide, 127–675.9 mm long, read from the PPD); **Save…** keeps it in the list under a name, **Remove** takes it out. Custom sizes have standard margins only. The driver's real limit depends on width and length together (330 × 500 mm prints, 330 × 600 mm is refused with Canon code 0096), so ProPrint asks the driver as soon as you enter a size. Fine-art, matte-art and canvas media can't use custom sizes: the driver refuses every custom size for them (warning 008805), because they need the 30 mm Art Paper sizes.
3. **Colour**: printer profile (Canon's own for the paper, any profile in `~/Library/ColorSync/Profiles` / `/Library/ColorSync/Profiles`, or *No colour management* for profiling targets), rendering intent, black point compensation.
   The pills above the page control the preview only, never the print: **Soft proof** (P) switches it on and off, **Paper white** shows the paper colour and real black density (absolute colorimetric proof), and **Gamut warning** (G) paints colours the paper cannot reach magenta.
4. **Size & position**:
   - **Fit**, **Fill**, **Custom** or **Native** (the photo's own ppi × scale). W × H always show the real print size; typing either switches to Custom. Unlock the padlock and type a different W × H: the photo is cropped to those proportions.
   - The line under it shows the effective ppi (green ≥ 240, amber, red < 150).
   - **Orientation**: Auto (turn to match the paper), Upright, or Turned 90°.
   - **Position**: a 9-point anchor (e.g. top-centre for a photo with space below) plus a mm shift from that anchor. Dragging the photo snaps to the anchor (hold ⌥ to stop snapping).
   - **Margins**: one value or **Per side** (T/R/B/L), e.g. a wider bottom margin for a signature.
   - Blue labels on the page show the distance from each paper edge to the photo in mm.
5. **Crop** (C, or the toolbar under the page): drag the box or draw a new one; ratio presets Free, Original, Paper, 1:1, 3:2, 4:3, 5:4, 7:5, 16:9, ⇄ to swap orientation. ↵ or double-click applies, esc cancels.
6. **Presets** (top bar): save the current paper, colour, margin and resolution settings under a name ("Platinum A4 – HFA") and get them back in one click. The current preset is ticked.
7. **Test** writes the exact printer raster to the Desktop and checks it against the Canon driver without printing. **Print** (⌘P) sends it; set copies with the stepper.
8. **Progress and errors**: after Print, a panel above the button follows the job through *Check → Render → Send → Print*. While it renders you see the stage and a bar. In the queue you see the CUPS job state, the sheet number for several copies, and the time left, estimated from the last print with the same paper size, quality and resolution. Printer problems the PRO-10S reports (out of paper, jam, cover open, ink empty, Canon warning codes, offline) appear in plain language as they happen. The panel offers **Cancel print** and, if the macOS queue stopped after an error, **Resume**. A reloaded window picks up the running job again. The line under it shows the printer's state and alerts at all times, with small ink-level bars (hover for percentages).

Every change can be undone with ⌘Z (⇧⌘Z redoes). Press ? for all shortcuts: F fit, ⇧F fill, 0 centre, R orientation, arrows nudge 1 mm (⇧ 10 mm, ⌥ 0.1 mm), +/− or scroll to resize.
9. **Maintenance** (top bar, or *Maintenance…* next to the ink levels): **Nozzle check**, **Cleaning** and **Deep cleaning**, sent to the printer exactly as Canon's IJ Printer Utility does. Each one runs in the same progress panel. After a nozzle check the panel asks whether the pattern looks complete and offers the next step. That is a cleaning first, a second cleaning if needed, then deep cleaning after two cleanings that didn't help, and after that the 24-hour rest Canon recommends. The sheet shows when each was last done.

## How it works (and why the colour is right)

Print Studio Pro wasn't decompiled. Inspecting the installer and the installed Canon driver showed how it hands jobs to the driver, and ProPrint does the same with open tools:

- **Colour conversion** runs in this app: source profile (embedded, or sRGB if none) → printer ICC, in 16-bit, using LittleCMS with high-precision transforms.
- **Driver colour correction is switched off.** Canon's raster filter (`Raster2CanonIJS`) reads `AP_ColorMatchingMode=AP_ApplicationColorMatching`, the "application manages colour" flag Print Studio Pro and Photoshop set. ProPrint always sends it.
- **macOS ColorSync can't add a second conversion.** ProPrint writes the 16-bit RGB CUPS raster itself and sends it straight to Canon's filter. The raster header is generated by macOS's own `cupsfilter` for the chosen paper size, so geometry and margins match the driver exactly.
- **Media and quality come from the driver.** The media type, quality and the matching Canon `ProfileID` (paper calibration key) are set the way the Canon dialog does it.
- **Settings are checked before printing.** Each job's settings first run through Canon's filter on a tiny test page. Invalid combinations are caught before any paper is used.

Maintenance uses Canon's own CUPS command filter (`Command2CanonIJ`). Run offline with its output captured, it shows what each command sends: `CIJUtilityNozzleCheck` → `@TESTPRINT=NOZZLECHECK`, `CIJUtilityCleaning` → `@CLEANING=1ALL`, `CIJUtilityDeepCleaning` → `@CLEANING=2ALL`. The filter also knows *system cleaning* (`@CLEANING=4ALL`, very heavy on ink) and print head alignment. ProPrint leaves those out: alignment needs parameters whose format isn't known.

Facts measured from the driver, also in `proprint/canon.py`:

- Invalid media/quality pairs don't raise an error. The driver silently switches to a different print mode, so the UI only offers valid ones.
- Fine-art media, Premium Matte, Canvas and "Other Glossy (wide margins)" need the 30 mm **Art Paper** page sizes. Otherwise the driver stops with warning 008805. They default to the manual feed slot.

## Making your own profiles

Choose **"No colour management (print profiling target)"** to send a target's RGB values to the printer unchanged. Use the same media type and quality you will print with later. That is the same "no colour management" path used to build the third-party profiles.

## Files

- `proprint/lcms.py`: LittleCMS 2 binding (16-bit, BPC, soft proof, paper-white proof, gamut alarm)
- `proprint/render.py`: image loading via macOS `sips`, layout, resampling, raster writer
- `proprint/cups.py`: printer discovery, PPD parsing, raster header, driver check, `lp` submission, job/printer status over IPP (`ipptool`), cancel/resume, maintenance commands
- `proprint/canon.py`: PRO-10S media / quality / profile tables
- `proprint/job.py`: turns UI settings into a job
- `proprint/app.py`, `templates/index.html`: the UI
- `packaging/`: the Mac app: native window (`main.swift`), server entry point (`backend.py`), build script

Requirements (for `./proprint.sh`): macOS with the Canon IJ PRO-10S driver installed, Homebrew `little-cms2` (or Pillow's bundled copy), Python 3. On first start `proprint.sh` creates `.venv` with Pillow, NumPy, tifffile and Flask.
