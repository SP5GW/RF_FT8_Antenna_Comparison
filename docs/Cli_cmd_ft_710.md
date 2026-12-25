# Close WSJT-X before executing

# Open COM9 (CAT-2, 4800 baud, 8N1)
$port = [System.IO.Ports.SerialPort]::new("COM9",4800,"None",8,"One")
$port.Open()
$port.IsOpen

# Read current preamplifier setting
$port.Write("PA0;")
Start-Sleep -Milliseconds 300
$port.ReadExisting()

# Set preamplifier to IPO
# PA00; = IPO (OFF)
# PA01; = AMP1
# PA02; = AMP2
$port.Write("PA00;")

# Verify new setting
$port.Write("PA0;")
Start-Sleep -Milliseconds 300
$port.ReadExisting()

# Release COM9
$port.Close()

# Restart WSJT-X




# Close WSJT-X before executing

# Open COM9 (CAT-2, 4800 baud, 8N1)
$port = [System.IO.Ports.SerialPort]::new("COM9",4800,"None",8,"One")
$port.Open()
$port.IsOpen

# Read current attenuation
$port.Write("RA0;")
Start-Sleep -Milliseconds 300
$port.ReadExisting()

# Set RF attenuation
# RA00; = OFF (0 dB)
# RA01; = 6 dB
# RA02; = 12 dB
# RA03; = 18 dB
$port.Write("RA01;")

# Verify new setting
$port.Write("RA0;")
Start-Sleep -Milliseconds 300
$port.ReadExisting()

# Release COM9
$port.Close()

# Restart WSJT-X


