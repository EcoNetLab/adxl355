import os
import time
import select
import threading
import csv

from collections import deque
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from flask import Flask, jsonify, render_template, send_file
from waitress import serve

# --------------------------------------------------
# Configuration
# --------------------------------------------------

IIO_DEV = Path("/sys/bus/iio/devices/iio:device0")
IIO_NODE = "/dev/iio:device0"

SAMPLE_RATE = 2000          # must match the sensor's sampling_frequency
WINDOW_SECONDS = 2
BUFFER_SIZE = SAMPLE_RATE * WINDOW_SECONDS
SPECTRUM_POINTS = 500       # max spectrum bins sent to the browser
SPECTRUM_MAX_HZ = 500       # upper frequency shown in the spectrum plot
BUCKET_S = 0.02             # chart bucket width in seconds (20 ms)
READ_SCANS = 100            # scans requested per read()

G = 9.80665

# One IIO scan: x, y, z (big-endian, 20 bits in 32, shifted by 4),
# 4 bytes padding, then a 64-bit little-endian timestamp in ns.
SCAN_DTYPE = np.dtype([("xyz", ">i4", 3), ("pad", "V4"), ("ts", "<i8")])
SCAN_SIZE = SCAN_DTYPE.itemsize          # 24 bytes
assert SCAN_SIZE == 24

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
RECORDINGS_DIR = os.path.join(BASE_DIR, "recordings")
os.makedirs(RECORDINGS_DIR, exist_ok=True)

app = Flask(__name__)

# Live buffers. All accelerations are in m/s² (IIO in_accel_scale).
timestamps = deque(maxlen=BUFFER_SIZE)
xs = deque(maxlen=BUFFER_SIZE)
ys = deque(maxlen=BUFFER_SIZE)
zs = deque(maxlen=BUFFER_SIZE)
totals = deque(maxlen=BUFFER_SIZE)       # vector magnitude sqrt(x²+y²+z²)

stats = {
    "samples": 0,
    "dropped": 0,
    "started": None,
    "error": None,
}

data_lock = threading.Lock()
stop_event = threading.Event()

# Recording state
recording_file = None
csv_writer = None
recording_path = None
recording_started_at = None


# --------------------------------------------------
# Recording controls
# --------------------------------------------------

def get_recording_status():
    return {
        "recording": recording_file is not None,
        "filename": (
            os.path.basename(recording_path)
            if recording_path else None
        ),
        "started_at": (
            recording_started_at.isoformat(timespec="seconds")
            if recording_started_at else None
        ),
    }


@app.route("/api/recording/status")
def recording_status():
    with data_lock:
        return jsonify(get_recording_status())


@app.route("/api/recording/start", methods=["POST"])
def start_recording():
    global recording_file, csv_writer
    global recording_path, recording_started_at

    with data_lock:
        if recording_file is not None:
            return jsonify({
                "error": "Recording is already active.",
                **get_recording_status(),
            }), 409

        recording_started_at = datetime.now().astimezone()

        stem = (
            "recording_"
            + recording_started_at.strftime("%Y-%m-%d_%H-%M-%S")
        )
        filename = stem + ".csv"
        recording_path = os.path.join(RECORDINGS_DIR, filename)

        # Avoid overwriting an existing recording.
        suffix = 1
        while os.path.exists(recording_path):
            filename = f"{stem}_{suffix}.csv"
            recording_path = os.path.join(RECORDINGS_DIR, filename)
            suffix += 1

        recording_file = open(
            recording_path,
            "w",
            newline="",
            encoding="utf-8",
        )

        csv_writer = csv.writer(recording_file)
        freqs = SPECTRUM_FREQS[SPECTRUM_FREQS <= SPECTRUM_MAX_HZ]
        header = (
            ["timestamp_utc"]
            + [f"total_{f:.0f}Hz" for f in freqs]
            + ["max_x_ms2", "max_y_ms2", "max_z_ms2", "max_total_ms2"]
        )
        csv_writer.writerow(header)
        recording_file.flush()

        return jsonify({
            "message": "Recording started.",
            **get_recording_status(),
        })


@app.route("/api/recording/stop", methods=["POST"])
def stop_recording():
    global recording_file, csv_writer

    with data_lock:
        if recording_file is None:
            return jsonify({
                "error": "No recording is active.",
                **get_recording_status(),
            }), 400
        f = recording_file
        recording_file = None
        csv_writer = None
        status = get_recording_status()

    f.flush()
    os.fsync(f.fileno())
    f.close()

    return jsonify({"message": "Recording stopped and saved.", **status})


# --------------------------------------------------
# ADXL355 acquisition (IIO buffer, DRDY-triggered)
# --------------------------------------------------

def clock_offset_ns():
    """Offset to add to IIO timestamps to get Unix time in ns."""
    try:
        clock = (IIO_DEV / "current_timestamp_clock").read_text().strip()
    except OSError:
        clock = "monotonic"

    if clock == "realtime":
        return 0, clock
    if clock == "boottime":
        return time.time_ns() - time.clock_gettime_ns(time.CLOCK_BOOTTIME), clock
    return time.time_ns() - time.monotonic_ns(), clock


def decode(buf, scale, offset_ns):
    a = np.frombuffer(buf, dtype=SCAN_DTYPE)
    raw = (a["xyz"].astype(np.int32) >> 4) & 0xFFFFF
    raw = (raw ^ 0x80000) - 0x80000          # sign-extend from bit 19
    xyz = raw * scale                        # m/s²
    t_ns = a["ts"] + offset_ns               # kernel clock -> Unix time
    return t_ns, xyz


def acquisition_loop():
    try:
        scale = float((IIO_DEV / "in_accel_scale").read_text())
        fd = os.open(IIO_NODE, os.O_RDONLY)
    except OSError as exc:
        with data_lock:
            stats["error"] = f"Cannot open ADXL355: {exc}"
        return

    offset_ns, clock = clock_offset_ns()
    period_ns = 1e9 / SAMPLE_RATE

    pending = b""
    last_ts = None
    stats["started"] = time.monotonic()
    print(f"ADXL355 opened (timestamp clock: {clock}, scale: {scale})")

    try:
        while not stop_event.is_set():
            # Wake at least once a second so shutdown stays responsive.
            ready, _, _ = select.select([fd], [], [], 1.0)
            if not ready:
                continue

            pending += os.read(fd, SCAN_SIZE * READ_SCANS)
            n = len(pending) // SCAN_SIZE
            if n == 0:
                continue

            buf = pending[:n * SCAN_SIZE]
            pending = pending[n * SCAN_SIZE:]

            t_ns, xyz = decode(buf, scale, offset_ns)

            # Count missing samples from gaps in the timestamps.
            prev = t_ns[0] if last_ts is None else last_ts
            gaps = np.diff(t_ns, prepend=prev)
            missed = int(
                np.maximum(np.round(gaps / period_ns) - 1, 0).sum()
            )
            last_ts = t_ns[-1]

            t_s = (t_ns / 1e9).tolist()
            x = xyz[:, 0].tolist()
            y = xyz[:, 1].tolist()
            z = xyz[:, 2].tolist()
            total = np.linalg.norm(xyz, axis=1).tolist()

            with data_lock:
                timestamps.extend(t_s)
                xs.extend(x)
                ys.extend(y)
                zs.extend(z)
                totals.extend(total)
                stats["samples"] += n
                stats["dropped"] += missed
    except Exception as exc:
        with data_lock:
            stats["error"] = f"Acquisition stopped: {exc}"
        raise
    finally:
        os.close(fd)


# --------------------------------------------------
# Spectrum (shared by the live display and the recording)
# --------------------------------------------------

SPECTRUM_N = SAMPLE_RATE                           # 1 s window -> 1 Hz bins
SPECTRUM_WINDOW = np.hanning(SPECTRUM_N)
SPECTRUM_FREQS = np.fft.rfftfreq(SPECTRUM_N, 1.0 / SAMPLE_RATE)


def amplitude_spectrum(sig):
    """One-sided amplitude spectrum of the last SAMPLE_RATE samples of sig.

    Removes DC, applies a Hann window and scales so magnitudes are
    amplitudes in the signal's own units. Returns (demeaned signal,
    spectrum); frequencies are SPECTRUM_FREQS (exact integer Hz).
    """
    sig = np.asarray(sig, dtype=float)[-SPECTRUM_N:]
    sig = sig - sig.mean()                         # remove DC (gravity/offset)
    spec = (
        np.abs(np.fft.rfft(sig * SPECTRUM_WINDOW))
        * 2 / SPECTRUM_WINDOW.sum()
    )
    return sig, spec


def vector_spectrum(x, y, z):
    """Combined amplitude spectrum of the three axes, sqrt(Sx² + Sy² + Sz²).

    Each axis is analysed separately and the amplitudes are combined per
    frequency. A sine of amplitude A at f on any axis gives A at f. (The
    spectrum of the magnitude sqrt(x²+y²+z²) would not: with gravity
    removed by the sensor's high-pass filter, a single-axis sine becomes
    a rectified sine whose main component is at 2f.)
    """
    specs = [amplitude_spectrum(a)[1] for a in (x, y, z)]
    return np.sqrt(sum(sp ** 2 for sp in specs))


# --------------------------------------------------
# Recording analysis (1-second windows written to CSV)
# --------------------------------------------------

def recording_analysis_loop():
    """Every 1 s, compute the combined x/y/z spectrum and peak
    accelerations for the most recent 1-second window and append one row
    to the active recording file. Uses the same spectrum as the live view."""
    n = SPECTRUM_N

    while not stop_event.wait(1.0):
        with data_lock:
            if csv_writer is None or len(totals) < n:
                continue
            x_win = np.array(xs)[-n:]
            y_win = np.array(ys)[-n:]
            z_win = np.array(zs)[-n:]
            total_win = np.array(totals)[-n:]
            t_last = timestamps[-1]

        timestamp_utc = (
            datetime.fromtimestamp(t_last, tz=timezone.utc)
            .strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        )

        spec = vector_spectrum(x_win, y_win, z_win)
        spec_total = spec[SPECTRUM_FREQS <= SPECTRUM_MAX_HZ]

        # Peak |acceleration| per axis after removing DC (gravity/offset).
        max_x = float(np.max(np.abs(x_win - x_win.mean())))
        max_y = float(np.max(np.abs(y_win - y_win.mean())))
        max_z = float(np.max(np.abs(z_win - z_win.mean())))
        max_total = float(np.max(total_win))

        row = (
            [timestamp_utc]
            + spec_total.tolist()
            + [max_x, max_y, max_z, max_total]
        )

        with data_lock:
            if csv_writer is not None:
                csv_writer.writerow(row)
                recording_file.flush()
                os.fsync(recording_file.fileno())


# --------------------------------------------------
# Signal analysis (runs on the full-rate data)
# --------------------------------------------------

def analyse_vector(x, y, z):
    """x, y, z in m/s².

    Returns the dominant frequency, the peak displacement at that
    frequency and the combined amplitude spectrum (frequencies in Hz,
    magnitudes in m/s²).
    """
    spec = vector_spectrum(x, y, z)
    freqs = SPECTRUM_FREQS

    result = {
        "frequency": None,
        "disp_mm": None,
        "spectrum": None,
    }

    # Keep only 0..SPECTRUM_MAX_HZ, reduced to at most SPECTRUM_POINTS
    # bins for the browser. Max-pooling keeps narrow peaks visible.
    plot = freqs <= SPECTRUM_MAX_HZ
    pf, ps = freqs[plot], spec[plot]
    step = max(1, len(pf) // SPECTRUM_POINTS)
    m = (len(pf) // step) * step
    result["spectrum"] = {
        "frequencies": pf[:m].reshape(-1, step)[:, 0].tolist(),
        "magnitudes": ps[:m].reshape(-1, step).max(axis=1).tolist(),
    }

    valid = (freqs >= 5) & (freqs <= 500)
    if not valid.any():
        return result

    k = int(np.argmax(np.where(valid, spec, 0)))
    f = float(freqs[k])

    if f > 0:
        # Displacement amplitude of the sinusoid at f: A / (2πf)².
        amplitude = float(spec[k])                       # m/s²
        result["frequency"] = float(f)
        result["disp_mm"] = float(
            amplitude / (2 * np.pi * f) ** 2 * 1000
        )
    return result


# --------------------------------------------------
# Chart decimation: fixed time buckets, min/max per bucket
# --------------------------------------------------

def decimate_minmax(t, arrays):
    """Min/max per fixed, absolute-time bucket. Stable between refreshes."""
    if len(t) < 2:
        return [], [[] for _ in arrays]

    ids = np.floor(t / BUCKET_S).astype(np.int64)
    starts = np.flatnonzero(np.diff(ids, prepend=ids[0] - 1))

    # Drop the newest bucket: it is still filling, so its min/max change.
    if len(starts) > 1:
        cut = starts[-1]
        arrays = [a[:cut] for a in arrays]
        starts = starts[:-1]

    centers = ids[starts] * BUCKET_S + BUCKET_S / 2
    out_t = np.empty(2 * len(starts))
    out_t[0::2] = centers - BUCKET_S / 4
    out_t[1::2] = centers + BUCKET_S / 4

    out = []
    for a in arrays:
        v = np.empty(2 * len(starts))
        v[0::2] = np.minimum.reduceat(a, starts)
        v[1::2] = np.maximum.reduceat(a, starts)
        out.append(v.tolist())
    return out_t.tolist(), out


# --------------------------------------------------
# Web interface and APIs
# --------------------------------------------------

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/data")
def get_data():
    with data_lock:
        t = np.array(timestamps)
        x = np.array(xs)
        y = np.array(ys)
        z = np.array(zs)
        total = np.array(totals)

    # Window starts on a bucket boundary so the oldest bucket is stable.
    cutoff = (np.floor((time.time() - WINDOW_SECONDS) / BUCKET_S) + 1) * BUCKET_S
    mask = t >= cutoff
    t, x, y, z = t[mask], x[mask], y[mask], z[mask]

    analysis = None
    if len(t) >= SPECTRUM_N:
        analysis = analyse_vector(x, y, z)
        analysis["extreme_ms2"] = {
            ax: float(v.min() if abs(v.min()) > abs(v.max()) else v.max())
            for ax, v in zip("xyz", [x, y, z])
        }
        analysis["total_max_ms2"] = float(total[mask].max())

    plot_t, (px, py, pz) = decimate_minmax(t, [x, y, z])

    # Full-rate samples of the last second (the spectrum's window), for
    # plotting the waveform. Times are relative to the newest sample;
    # rounding (1 µs, 1e-6 m/s², below one LSB) keeps the JSON small.
    raw = None
    if len(t):
        n = SPECTRUM_N
        raw = {
            "t": np.round(t[-n:] - t[-1], 6).tolist(),
            "x": np.round(x[-n:], 6).tolist(),
            "y": np.round(y[-n:], 6).tolist(),
            "z": np.round(z[-n:], 6).tolist(),
        }

    return jsonify({
        "timestamps": plot_t,
        "x": px,
        "y": py,
        "z": pz,
        "raw": raw,
        "analysis": analysis,
        "sample_rate": SAMPLE_RATE,
    })


@app.route("/api/stats")
def get_stats():
    with data_lock:
        elapsed = (
            time.monotonic() - stats["started"]
            if stats["started"] else 0
        )
        return jsonify({
            "samples": stats["samples"],
            "dropped": stats["dropped"],
            "measured_rate_hz": stats["samples"] / elapsed if elapsed else 0,
            "error": stats["error"],
        })


# --------------------------------------------------
# Download current or most recent recording
# --------------------------------------------------

@app.route("/download")
def download_recording():
    with data_lock:
        if recording_path is None:
            return jsonify({
                "error": "Start a recording before downloading."
            }), 400

        # Include all samples written up to this moment.
        if recording_file is not None:
            recording_file.flush()

        path = recording_path

    # Stream from disk instead of loading the whole file into memory.
    return send_file(
        path,
        mimetype="text/csv",
        as_attachment=True,
        download_name=os.path.basename(path),
    )


# --------------------------------------------------
# Main
# --------------------------------------------------

if __name__ == "__main__":

    acquisition_thread = threading.Thread(
        target=acquisition_loop,
        daemon=True,
    )
    acquisition_thread.start()

    analysis_thread = threading.Thread(
        target=recording_analysis_loop,
        daemon=True,
    )
    analysis_thread.start()

    print("Starting Device Viewer...")
    print("Listening on http://0.0.0.0:8080")

    try:
        serve(
            app,
            host="0.0.0.0",
            port=8080,
            threads=4,
        )

    except KeyboardInterrupt:
        print("Shutting down Device Viewer...")

    finally:
        stop_event.set()
        acquisition_thread.join(timeout=2)
        analysis_thread.join(timeout=2)

        with data_lock:
            if recording_file is not None:
                recording_file.flush()
                os.fsync(recording_file.fileno())
                recording_file.close()

