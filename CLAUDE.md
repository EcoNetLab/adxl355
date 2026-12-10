# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

Raspberry Pi web application for real-time visualization and CSV recording of ADXL355 triaxial accelerometer data. The sensor is accessed via Linux IIO kernel drivers over SPI; raw binary frames are read from `/dev/iio:device0`.

## Running the app

```bash
pip install -r requirements.txt
python app.py          # serves on http://0.0.0.0:8080
```

The app requires a live ADXL355 sensor with the IIO buffer configured and running (see README.md for the full hardware setup). On a machine without the sensor the acquisition thread will log an error but the web UI still loads.

## Architecture

### Data pipeline

```
/dev/iio:device0  →  acquisition_loop() [background thread]
                  →  deques (timestamps, xs, ys, zs)  [shared state, data_lock]
                  →  /api/data  →  browser (Chart.js, 10 Hz refresh)
                               →  analyse_axis()  (FFT peak + displacement)
                               →  decimate_minmax()  (min/max per 20 ms bucket)
```

**IIO scan format** (`SCAN_DTYPE`): 24-byte struct — 3 × big-endian int32 (XYZ raw, 20-bit value left-shifted by 4), 4 bytes padding, 1 × little-endian int64 timestamp in nanoseconds. The decode step arithmetic-shifts raw values right by 4 and sign-extends from bit 19.

**Timestamp clock**: The kernel may use `realtime`, `boottime`, or `monotonic`. `clock_offset_ns()` computes the offset needed to convert IIO timestamps to Unix epoch nanoseconds.

### Key constants (`app.py`)

| Constant | Value | Purpose |
|---|---|---|
| `SAMPLE_RATE` | 1000 Hz | Must match `in_accel_sampling_frequency` on the device |
| `WINDOW_SECONDS` | 10 s | Rolling deque size |
| `BUCKET_S` | 0.02 s | Chart decimation bucket width (20 ms → ~500 buckets/window) |
| `READ_SCANS` | 100 | Scans requested per `os.read()` call |

### Recording

Start/stop via `/api/recording/start` and `/api/recording/stop` (POST). CSV columns: `timestamp_utc, x_m_s2, y_m_s2, z_m_s2`. Files are written to `recordings/` next to `app.py`. An `fsync` is issued roughly once per second during active recording. Download via `/download`.

### Files

- `app.py` — Flask app, acquisition thread, signal analysis, all REST endpoints
- `read.py` — Standalone minimal reader script (not used by the web app)
- `templates/index.html` — Single-page UI: Chart.js line chart + analysis table + recording controls; polls `/api/data` every 100 ms and `/api/recording/status` every 1 s
