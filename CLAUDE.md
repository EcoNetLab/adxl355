# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

Raspberry Pi web application for real-time vibration analysis and CSV recording of ADXL355 triaxial accelerometer data. The sensor is accessed via Linux IIO kernel drivers over SPI; raw binary frames are read from `/dev/iio:device0`. The UI shows the combined x/y/z amplitude spectrum, a raw x/y/z waveform chart (window or oscilloscope-style triggered view) and a summary table (dominant frequency, displacement, peak accelerations).

## Running the app

```bash
./configure-adxl355.sh   # once per boot: trigger, channels, 2000 Hz ODR, ~5 Hz HPF, buffer enable
pip install -r requirements.txt
python app.py            # waitress, serves on http://0.0.0.0:8080
```

The app requires a live ADXL355 with the IIO buffer configured and running (see README.md for the device-tree overlay). On a machine without the sensor the acquisition thread stores an error in `stats["error"]` (visible at `/api/stats`) but the web UI still loads.

## Architecture

### Threads and data flow

```
/dev/iio:device0 → acquisition_loop()        [thread]
                 → deques: timestamps, xs, ys, zs, totals   [shared, guarded by data_lock]
                 ├→ recording_analysis_loop() [thread, every 1 s] → CSV row (if recording)
                 └→ GET /api/data → analyse_vector() + raw last-second x/y/z → browser (every 2 s)
```

`totals` is the vector magnitude `sqrt(x²+y²+z²)` per sample, used only for the peak-total values. All accelerations are in m/s² (`in_accel_scale`).

**IIO scan format** (`SCAN_DTYPE`): 24-byte struct — 3 × big-endian int32 (XYZ raw, 20-bit value left-shifted by 4), 4 bytes padding, 1 × little-endian int64 timestamp in ns. `decode()` shifts right by 4 and sign-extends from bit 19. Dropped samples are counted from timestamp gaps.

**Timestamp clock**: `configure-adxl355.sh` sets `realtime`, but `clock_offset_ns()` also handles `boottime`/`monotonic` by computing the offset to Unix epoch.

### Signal analysis

- **`amplitude_spectrum(sig)`** is the single FFT implementation. It takes the last `SPECTRUM_N` (= `SAMPLE_RATE`, 1 s) samples, so bins are exactly 1 Hz (`SPECTRUM_FREQS`, no interpolation). It removes the mean, applies a Hann window and scales by `2 / window.sum()`, so a sine of amplitude A reads as A m/s². Don't add a second FFT path.
- **`vector_spectrum(x, y, z)`** = √(Sx²+Sy²+Sz²) of the per-axis spectra. It is used by both the live view and the recording, so their values agree. **Never take the spectrum of the magnitude `totals`**: the sensor's high-pass filter removes gravity, so |a| of a single-axis sine is a rectified sine and its peak is at 2f.
- **Live (`analyse_vector`)**: needs at least `SPECTRUM_N` samples. It cuts the spectrum at `SPECTRUM_MAX_HZ` and max-pools to at most `SPECTRUM_POINTS` bins. The dominant frequency is the largest peak in 5–500 Hz; displacement = A / (2πf)² in mm, with A the spectrum amplitude at that peak.
- **Recording (`recording_analysis_loop`)**: once per second, writes the same spectrum (0–`SPECTRUM_MAX_HZ`) plus peak |acceleration| per axis (after subtracting each axis's mean) and the peak total.

### Key constants (`app.py`)

| Constant | Value | Purpose |
|---|---|---|
| `SAMPLE_RATE` | 2000 Hz | Must match `in_accel_sampling_frequency` set by `configure-adxl355.sh` |
| `WINDOW_SECONDS` | 2 s | Rolling deque length and `/api/data` window |
| `SPECTRUM_POINTS` | 500 | Max spectrum bins sent to the browser |
| `SPECTRUM_MAX_HZ` | 500 Hz | Upper frequency shown/recorded (ODR 2000 → 500 Hz LPF corner) |
| `BUCKET_S` | 0.02 s | Time-series decimation bucket width |
| `READ_SCANS` | 100 | Scans requested per `os.read()` (matches buffer watermark) |

### Recording

Start/stop via `POST /api/recording/start` and `/api/recording/stop`; status at `/api/recording/status`. Files go to `recordings/` (created at startup, git-ignored), named `recording_YYYY-MM-DD_HH-MM-SS[_N].csv`.

One row per second, not per sample. Columns: `timestamp_utc`, `total_0Hz` … `total_500Hz` (spectrum amplitudes in m/s²), `max_x_ms2`, `max_y_ms2`, `max_z_ms2`, `max_total_ms2`. Each row is flushed and `fsync`ed. `/download` serves the current or most recent recording.

### Endpoints

| Route | Purpose |
|---|---|
| `/` | UI |
| `/api/data` | Analysis (spectrum, frequency, disp_mm, extreme_ms2, total_max_ms2); `raw`: full-rate x/y/z of the last `SPECTRUM_N` samples (1 s), `t` relative to the newest sample, rounded to 1e-6 (~100 KB per response); `timestamps`/`x`/`y`/`z`: 2 s min/max-decimated series (currently unused by the UI) |
| `/api/stats` | Sample count, dropped samples, measured rate, acquisition error |
| `/api/recording/{start,stop,status}` | Recording control |
| `/download` | CSV download |

### Files

- `app.py` — Flask app, acquisition and recording threads, signal analysis, all endpoints
- `templates/index.html` — Single-page UI: Chart.js spectrum bar chart, x/y/z waveform line chart from the full-rate `raw` samples, with a Window view (20 ms–1 s) and a Triggered view (3 periods from a rising zero crossing, period measured from zero crossings in JS, least-squares sine fit and % deviation; falls back to 50 ms if intervals vary >10%). Axis checkboxes; symmetric y-axis at ±1.1 × the largest |value| shown, analysis table and recording controls. Both charts and the table update from one `/api/data` poll every 2 s; `/api/recording/status` is polled every 1 s
- `configure-adxl355.sh` — IIO setup to run after every reboot (needs sudo); also prints the measured interrupt rate
- `README.md` — Hardware/overlay setup
