The Raspberry interface with the ADXL355 using the IIO drivers.
In a default installation all drivers should already be installed.
Otherwise, the drivers for the SPI (`adxl355_spi.c`) must be installed manually.
See ... for the installation of the SPI drivers.

If all drivers are present, raw data from the accelerometer are accessible reading the files `/sys/bus/iio/devices/iio:device0`:

 - `in_accel_x_raw`
 - `in_accel_y_raw`
 - `in_accel_z_raw`

The file `in_accel_scale` gives the scale of the raw acceleration output, in multiples of *g*.

# Set up the ADXL355 interface

## ADXL overlay

In `/boot/firmware/overlays/adxl355-spi-overlay.dts`:
```
/dts-v1/;
/plugin/;

/ {
    compatible = "brcm,bcm2835";

    fragment@0 {
        target = <&spi0>;
        __overlay__ {
            status = "okay";
            #address-cells = <1>;
            #size-cells = <0>;

            adxl355@0 {
                compatible = "adi,adxl355";
                reg = <0>;
                spi-max-frequency = <5000000>;
                interrupt-parent = <&gpio>;
                interrupts = <27 1>;        /* 1 = IRQ_TYPE_EDGE_RISING */
                interrupt-names = "DRDY";
            };
        };
    };
};
```
Then compile with `sudo dtc -@ -I dts -O dtb -o /boot/firmware/overlays/adxl355-spi-overlay.dtbo /boot/firmware/overlays/adxl355-spi-overlay.dts`

## Configuration

The best way to read accelerometer data is to set a trigger, which sends a signal to the DRDY pin and tells the raspberry to hold the data into a buffer and read it every 4.096 seconds.
The accelerometer needs to be configured at every reboot.
`configure-adxl355.sh` runs the configuration, set the trigger and buffer, and performs some sanity checks.

# Recordings

Recordings are started and stopped from the web interface and saved as CSV files in `recordings/`, named `recording_YYYY-MM-DD_HH-MM-SS.csv` (with `_1`, `_2`, … appended if that name already exists).

## Columns

Each row summarises one window of data:

| Column | Unit | Meaning |
|---|---|---|
| `timestamp_utc` | ISO 8601, UTC, ms | Timestamp of the **last** sample in the window |
| `total_0Hz` … `total_500Hz` | m/s² | Combined amplitude spectrum of the three axes, √(Sx²+Sy²+Sz²), one column per 1 Hz (see below) |
| `max_x_ms2`, `max_y_ms2`, `max_z_ms2` | m/s² | Peak \|acceleration\| per axis, after subtracting the axis mean over the window |
| `max_total_ms2` | m/s² | Peak total acceleration in the window |

## Analysis window

- Each row is computed from the **last 2000 samples**, i.e. 1 second at 2000 Hz.
- The timestamp marks the **end** of the window: a row stamped `12:00:02.137Z` covers approximately `12:00:01.137`–`12:00:02.137`.
- Timestamps are not aligned to whole seconds.
- A new row is written about once per second. The interval is slightly longer than 1 s (the loop waits 1 s after finishing each row), so a few milliseconds of data between consecutive windows are not analysed, and timestamps drift slowly over a long recording.
- If the sensor drops samples, the 2000-sample window spans slightly more than 1 second.

## Spectrum

- FFT over exactly 2000 samples, so frequency bins are exactly 1 Hz apart (0, 1, 2 … 500 Hz). There is no zero-padding and no interpolation.
- Each axis is analysed separately: the mean is removed and a Hann window is applied. Magnitudes are scaled so that a sine of amplitude A m/s² reads as A at its frequency.
- The three axis spectra are combined per frequency as √(Sx²+Sy²+Sz²). A sine on any one axis therefore appears at its own frequency with its own amplitude; vibration on several axes at the same frequency combines into the amplitude of the overall motion.
- The combined value ignores phase between axes. It equals the peak acceleration at that frequency only when the axes move in phase (motion along a straight line). For elliptical motion the true peak lies between combined/√2 and combined, e.g. x = 0.3 cos, y = 0.4 sin gives 0.5 although the peak is 0.4; for circular motion it overstates the peak by √2. It is always the correct energy measure: (combined)²/2 is the mean-square acceleration at that frequency, independent of how the sensor is mounted. The displacement in the web interface inherits the same limit.
- The spectrum is deliberately **not** computed from the magnitude √(x²+y²+z²): with gravity removed by the sensor's high-pass filter, the magnitude of a single-axis sine is a rectified sine, whose main component is at twice the true frequency.
- A tone falling between two bins is split across them and reads up to ~15% low.
- Frequency labels assume the sensor runs at exactly 2000 Hz; a deviation in the real sampling rate shifts all frequencies proportionally.
- The spectrum in the CSV is identical to the one shown live in the web interface.
- Older recordings are not directly comparable:
  - up to and including commit `75e7808`: spectrum of the magnitude √(x²+y²+z²), values about half as large, non-zero `total_0Hz`;
  - from `9f74020` up to and including `611d098`: spectrum of the magnitude √(x²+y²+z²). A vibration along a single axis appears at **twice** its true frequency.

# Web interface

- **Spectrum**: the combined x/y/z spectrum described above, 0–500 Hz.
- **Signal analysis table**: dominant frequency (largest spectrum peak between 5 and 500 Hz), peak acceleration per axis, peak total acceleration, and the displacement amplitude at the dominant frequency, A / (2πf)², with A the spectrum amplitude at that frequency.
- **Waveform**: the raw x/y/z samples, with two views:
  - **Window**: the last 20 ms, 50 ms, 100 ms or 1 s. Individual samples are marked as dots when there are few enough to see.
  - **Triggered**: three periods starting at a rising zero crossing, like an oscilloscope, so the trace stays still between refreshes. It triggers on the shown axis with the largest peak-to-peak value and measures the period from zero crossings over the last second. A dashed least-squares sine fit is drawn over the data, and the deviation from it (RMS of data − fit, relative to the fitted sine's RMS) is shown in %. If the signal has no clear, steady period (zero-crossing intervals varying by more than 10%), it falls back to the last 50 ms.
  - The axes can be shown or hidden individually. The y-axis is symmetric, at ±1.1 × the largest |value| shown.
- At 2000 Hz there are 40 samples per period at 50 Hz but only 10 at 200 Hz, and the sensor's ~500 Hz low-pass filter removes higher harmonics. Above ~100 Hz the waveform shape is therefore hard to judge; use the spectrum (harmonics at 2f, 3f …) instead.
