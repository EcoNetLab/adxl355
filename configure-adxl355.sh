#!/bin/bash

cd /sys/bus/iio/devices/iio:device0

# 0. Disable buffer and set time to real time
echo "Stop buffer"
echo 0 | sudo tee buffer/enable
echo ""
echo "Set water mark"
echo 100 | sudo tee buffer/watermark
echo ""
echo "Set clock to real time"
echo realtime | sudo tee current_timestamp_clock

# 1. Attach the trigger
echo ""
echo "Attach the trigger"
trigname=$(cat ../trigger0/name)
echo $trigname | sudo tee trigger/current_trigger
cat trigger/current_trigger     # check if correct

# 2. Enable the channels you want in the buffer
echo ""
echo "Enable buffer channels"
echo 1 | sudo tee scan_elements/in_accel_{x,y,z}_en
echo 1 | sudo tee scan_elements/in_timestamp_en

# 3. Sampling frequency
echo ""
echo "Set sampling frequency"
echo 2000 | sudo tee in_accel_sampling_frequency # 2000 ODR = 500Hz LPF corner

# 4. High pass filter to remove DC
echo ""
echo "Set high pass filter"
echo 4.940000 | sudo tee in_accel_filter_high_pass_3db_frequency # ~ 5Hz (HPF_CORNER code 001: 2.47e-3 × ODR)

# 5. Size the buffer and start capturing
echo ""
echo "Set the buffer size"
echo 4096 | sudo tee buffer/length
echo ""
echo "Enable the buffer"
echo 1 | sudo tee buffer/enable

# 6. Check sampling frequency
echo ""
echo "Sanity checks:"
a=$(awk '/adxl355_irq/{print $2+$3+$4+$5}' /proc/interrupts)
sleep 10
b=$(awk '/adxl355_irq/{print $2+$3+$4+$5}' /proc/interrupts)
echo "  - Approximate sampling frequency: $(( (b-a)/10 )) Hz"

