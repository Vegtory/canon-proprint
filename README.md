# ProPrint

A Mac app for printing photos on the Canon PIXMA PRO-10S with accurate ICC colour. It replaces Canon's Print Studio Pro.

![The ProPrint window: page preview on the left, paper, colour and size settings on the right](docs/screenshot.png)

## Install

You need an Apple silicon Mac with macOS 14 or later, and the Canon PRO-10S driver installed. Other printers are not supported.

1. Download the DMG from [Releases](https://github.com/Vegtory/canon-proprint/releases/latest) and drag ProPrint to Applications.
2. Open it. The app isn't notarized, so macOS blocks the first start. Allow it under System Settings → Privacy & Security → *Open Anyway*.

On an Intel Mac, [run it from source](#run-from-source).

## Features

- Opens JPEG, TIFF (8/16-bit), PNG, HEIC, PSD, WebP and RAW
- Converts colour in 16-bit with Canon's, a paper maker's or your own ICC profile, with a choice of rendering intent and black point compensation
- Soft proof, paper white simulation and gamut warning
- Only offers paper, quality and border combinations the driver accepts, including borderless, 30 mm art margins and custom sizes
- Exact print size, position and margins in mm, plus cropping
- Presets for paper and colour settings
- Print progress, ink levels and printer errors in plain language
- Nozzle check, cleaning and deep cleaning

Press `?` in the app for keyboard shortcuts.

**Test** checks a job against the Canon driver and saves the raster to your Desktop without printing.

To print a profiling target, set the printer profile to *No colour management*. Use the same media type and quality you will print with later.

## How it works

ProPrint converts the photo to the printer profile with LittleCMS and writes a 16-bit CUPS raster. The raster goes straight to Canon's own driver filter with the driver's colour correction turned off, so colour is converted only once. Before each print, the settings run through that filter on a small test page to catch invalid combinations before any paper is used.

## Run from source

Requires Python 3 and the Canon driver. Installing `little-cms2` with Homebrew is optional; without it, ProPrint uses the copy bundled with Pillow.

```sh
git clone https://github.com/Vegtory/canon-proprint.git
cd canon-proprint
./proprint.sh             # or: ./proprint.sh photo.tif
```

The first run creates a `.venv` with the dependencies. ProPrint then opens in your browser at http://127.0.0.1:8765, reachable only from your Mac.

To build the app and DMG into `dist/`, for the processor type of your Mac:

```sh
packaging/build.sh 1.0.0
```

Every push to `main` publishes a release. Put `[skip ci]` in the commit message to skip it.

## License

[MIT](LICENSE). ProPrint is an independent project, not affiliated with Canon.
