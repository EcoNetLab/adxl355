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
