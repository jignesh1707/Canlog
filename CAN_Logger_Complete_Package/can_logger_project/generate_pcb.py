"""
CAN Logger PCB Component Placement Script
==========================================
Run from KiCad's built-in scripting console:

  1. Open KiCad 7+ and open can_logger.kicad_pcb
  2. PCB Editor > Tools > Scripting Console
  3. Paste and run:
       exec(open(r"C:\\electronics-projects\\CAN Logger\\CAN_Logger_Complete_Package\\can_logger_project\\generate_pcb.py").read())

The script loads real footprints from your KiCad library installation,
places every component at a pre-calculated position, and saves the file.
After running: route traces with KiCad's interactive router or KiCad MCP.

Board: 130 x 100 mm | 2-Layer | 2oz Cu | 1.6mm FR4
"""

import os
import sys

try:
    import pcbnew
except ImportError:
    print("ERROR: pcbnew not available.")
    print("Run this script from KiCad's scripting console:")
    print("  PCB Editor > Tools > Scripting Console")
    sys.exit(1)

# ── Paths ──────────────────────────────────────────────────────────────────────

PCB_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "can_logger.kicad_pcb"
)

FP_SEARCH_DIRS = [
    r"C:\Program Files\KiCad\10.0\share\kicad\footprints",
    r"C:\Program Files\KiCad\9.0\share\kicad\footprints",
    r"C:\Program Files\KiCad\8.0\share\kicad\footprints",
    r"C:\Program Files\KiCad\7.0\share\kicad\footprints",
    "/usr/share/kicad/footprints",
    "/usr/local/share/kicad/footprints",
    "/Applications/KiCad/KiCad.app/Contents/SharedSupport/footprints",
]

def find_fp_root():
    for d in FP_SEARCH_DIRS:
        if os.path.isdir(d):
            return d
    try:
        candidate = pcbnew.GetKicadFootprintDirectory()
        if candidate and os.path.isdir(candidate):
            return candidate
    except Exception:
        pass
    return None

FP_ROOT = find_fp_root()
if FP_ROOT:
    print(f"Using footprint library root: {FP_ROOT}")
else:
    print("WARNING: KiCad footprint directory not found.")
    print("Components will be placed as empty footprints.")
    print("You can update footprints from libraries via:")
    print("  PCB Editor > Tools > Update Footprints from Library")

# ── Helpers ────────────────────────────────────────────────────────────────────

def mm(val):
    return pcbnew.FromMM(float(val))

def load_footprint(lib_name, fp_name):
    if FP_ROOT is None:
        return None
    lib_path = os.path.join(FP_ROOT, lib_name + ".pretty")
    if not os.path.isdir(lib_path):
        return None
    try:
        plugin = pcbnew.IO_MGR.PluginFind(pcbnew.IO_MGR.KICAD_SEXP)
        fp = plugin.FootprintLoad(lib_path, fp_name)
        return fp
    except Exception:
        return None

def place(board, lib, fp_name, ref, value, x_mm, y_mm, rot_deg=0, net_assignments=None):
    fp = load_footprint(lib, fp_name)
    if fp is None:
        fp = pcbnew.FOOTPRINT(board)
        print(f"  [WARN] {ref}: footprint {lib}:{fp_name} not found — placing empty stub")
    fp.SetReference(ref)
    fp.SetValue(value)
    fp.SetPosition(pcbnew.VECTOR2I(mm(x_mm), mm(y_mm)))
    fp.SetOrientationDegrees(rot_deg)

    if net_assignments:
        for pad_num, net_name in net_assignments.items():
            net = board.FindNet(net_name)
            if net is None:
                continue
            for pad in fp.Pads():
                if pad.GetNumber() == str(pad_num):
                    pad.SetNet(net)
                    break

    board.Add(fp)
    print(f"  OK  {ref:6s} ({value}) at ({x_mm:6.1f}, {y_mm:5.1f})  rot={rot_deg}")
    return fp

# ── Load or create board ───────────────────────────────────────────────────────

if os.path.exists(PCB_PATH):
    board = pcbnew.LoadBoard(PCB_PATH)
    print(f"Loaded existing board: {PCB_PATH}")
else:
    board = pcbnew.BOARD()
    print("Created new board (PCB file not found — will save fresh).")

# ── Ensure nets exist ──────────────────────────────────────────────────────────

NET_NAMES = [
    "VIN_24V", "+5V", "+3V3", "GND",
    "CANH", "CANL", "CAN_TX", "CAN_RX",
    "SPI_SCK", "SPI_MOSI", "SPI_MISO", "CAN_CS", "CAN_INT",
    "SD_SCK", "SD_MOSI", "SD_MISO", "SD_CS",
    "SIM_TX", "SIM_RX", "SIM_PWR_EN",
    "GPS_TX", "GPS_RX",
    "I2C_SDA", "I2C_SCL",
]

for name in NET_NAMES:
    if board.FindNet(name) is None:
        net = pcbnew.NETINFO_ITEM(board, name)
        board.Add(net)

# ── Place components ────────────────────────────────────────────────────────────
# Coordinate system: (0,0) = top-left, X right, Y down (mm)
#
# Layout zones (130x100mm board):
#   Power section:      X  0-45  Y  0-40
#   CAN + MCP2515:      X 45-90  Y  0-40
#   ESP32 centre:       X 65-110 Y 40-80
#   Right-side modules: X 90-130 Y  0-80
#   Connectors/LEDs:    Y 80-100 full width

print("\n--- Placing components ---")

# F1: 3A Blade Fuse (5x20mm PTH fuseholder)
place(board, "Fuse", "Fuse_BelFuse-5ST_Horizontal",
      "F1", "3A Fuse", 12, 20)

# U5: LM2596-5V switching regulator (D2PAK / TO-263-5)
place(board, "Package_TO_SOT_SMD", "TO-263-5_TabPin3",
      "U5", "LM2596-5V 3A", 30, 20)

# C2: 1000uF/35V input bulk electrolytic (10mm dia, 5mm pitch)
place(board, "Capacitor_THT", "CP_Radial_D10.0mm_P5.00mm",
      "C2", "1000uF/35V", 17, 33)

# C3: 470uF/16V output electrolytic (8mm dia, 3.5mm pitch)
place(board, "Capacitor_THT", "CP_Radial_D8.0mm_P3.50mm",
      "C3", "470uF/16V", 40, 33)

# U6: AMS1117-3.3V LDO regulator (SOT-223-3, TabPin2)
place(board, "Package_TO_SOT_SMD", "SOT-223-3_TabPin2",
      "U6", "AMS1117-3.3V", 57, 20)

# C4: 10uF 0805 (AMS1117 input bypass)
place(board, "Capacitor_SMD", "C_0805_2012Metric",
      "C4", "10uF 0805", 52, 30)

# C5: 22uF 0805 (AMS1117 output bypass)
place(board, "Capacitor_SMD", "C_0805_2012Metric",
      "C5", "22uF 0805", 63, 30)

# J1: OBD-II/J1939 DB9 Male connector (PCB right-angle mount)
place(board, "Connector_Dsub",
      "DSUB-9_Male_Horizontal_P2.77x2.84mm_EdgePinOffset7.70mm_Housed_MountingHolesOffset9.12mm",
      "J1", "OBD-II / J1939 DB9", 12, 65)

# U2: TJA1050 CAN transceiver (SOIC-8)
place(board, "Package_SO", "SOIC-8_3.9x4.9mm_P1.27mm",
      "U2", "TJA1050", 42, 55)

# R1: 120R CAN bus termination resistor (0805)
place(board, "Resistor_SMD", "R_0805_2012Metric",
      "R1", "120R", 54, 50)

# U3: MCP2515 CAN controller (SOIC-18W 7.5mm wide)
place(board, "Package_SO", "SOIC-18W_7.5x11.6mm_P1.27mm",
      "U3", "MCP2515-I/SO", 67, 55)

# Y1: 8MHz crystal (HC49-U vertical THT)
place(board, "Crystal", "Crystal_HC49-U_Vertical",
      "Y1", "8MHz Crystal", 78, 50)

# C1: 100nF 0805 decoupling cap for MCP2515 VDD
place(board, "Capacitor_SMD", "C_0805_2012Metric",
      "C1", "100nF 0805", 78, 62)

# U4: ESP32-WROOM-32 module (centre of board)
place(board, "RF_Module", "ESP32-WROOM-32",
      "U4", "ESP32-WROOM-32", 100, 52)

# U7: SIM7600E 4G module — 8-pin 2.54mm vertical header
place(board, "Connector_PinHeader_2.54mm", "PinHeader_1x08_P2.54mm_Vertical",
      "U7", "SIM7600E-H 4G", 120, 28)

# C6: 1000uF/10V bulk capacitor for SIM7600E power surge (10mm dia)
place(board, "Capacitor_THT", "CP_Radial_D10.0mm_P5.00mm",
      "C6", "1000uF/10V", 112, 40)

# U8: NEO-6M GPS module — 4-pin 2.54mm vertical header
place(board, "Connector_PinHeader_2.54mm", "PinHeader_1x04_P2.54mm_Vertical",
      "U8", "u-blox NEO-6M GPS", 120, 56)

# U9: DS3231 RTC module — 4-pin 2.54mm vertical header
place(board, "Connector_PinHeader_2.54mm", "PinHeader_1x04_P2.54mm_Vertical",
      "U9", "DS3231 RTC", 120, 70)

# R2: 4K7 0805 — I2C SDA pull-up
place(board, "Resistor_SMD", "R_0805_2012Metric",
      "R2", "4K7 SDA", 113, 65)

# R3: 4K7 0805 — I2C SCL pull-up
place(board, "Resistor_SMD", "R_0805_2012Metric",
      "R3", "4K7 SCL", 113, 70)

# J2: Micro SD card slot — 6-pin 2.54mm vertical header (placeholder)
place(board, "Connector_PinHeader_2.54mm", "PinHeader_1x06_P2.54mm_Vertical",
      "J2", "Micro SD Slot", 100, 82)

# D1 / R4: Power LED green + current-limit resistor
place(board, "LED_SMD", "LED_0805_2012Metric",
      "D1", "LED Green PWR", 84, 80)
place(board, "Resistor_SMD", "R_0805_2012Metric",
      "R4", "470R", 78, 80)

# D2 / R5: CAN activity LED blue
place(board, "LED_SMD", "LED_0805_2012Metric",
      "D2", "LED Blue CAN", 84, 85)
place(board, "Resistor_SMD", "R_0805_2012Metric",
      "R5", "470R", 78, 85)

# D3 / R6: 4G status LED red
place(board, "LED_SMD", "LED_0805_2012Metric",
      "D3", "LED Red 4G", 84, 90)
place(board, "Resistor_SMD", "R_0805_2012Metric",
      "R6", "470R", 78, 90)

# J3: USB-UART programming header — 4-pin 2.54mm
place(board, "Connector_PinHeader_2.54mm", "PinHeader_1x04_P2.54mm_Vertical",
      "J3", "PROG USB-UART", 52, 90)

# J4: Nano SIM card slot — 4-pin 2.54mm (placeholder header; swap for real SIM holder)
place(board, "Connector_PinHeader_2.54mm", "PinHeader_1x04_P2.54mm_Vertical",
      "J4", "Nano SIM Slot", 22, 90)

# J5: SMA 4G antenna connector (edge mount, right side)
place(board, "Connector_Coaxial", "SMA_Molex_73251-1153_Vertical",
      "J5", "4G Antenna SMA", 127, 22)

# J6: SMA GPS antenna connector (edge mount, right side)
place(board, "Connector_Coaxial", "SMA_Molex_73251-1153_Vertical",
      "J6", "GPS Antenna SMA", 127, 60)

# ── GND flood fill on B.Cu ────────────────────────────────────────────────────

gnd_net = board.FindNet("GND")
if gnd_net:
    zone = pcbnew.ZONE(board)
    zone.SetLayer(pcbnew.B_Cu)
    zone.SetNet(gnd_net)
    zone.SetIsRuleArea(False)
    zone.SetDoNotAllowVias(False)
    zone.SetDoNotAllowTracks(False)

    outline = pcbnew.SHAPE_LINE_CHAIN()
    for (x, y) in [(1, 1), (129, 1), (129, 99), (1, 99)]:
        outline.Append(mm(x), mm(y))
    outline.SetClosed(True)
    zone.AddPolygon(outline)
    zone.SetMinThickness(mm(0.25))
    zone.SetThermalReliefGap(mm(0.5))
    zone.SetThermalReliefSpokeWidth(mm(0.5))
    board.Add(zone)

    filler = pcbnew.ZONE_FILLER(board)
    filler.Fill(board.Zones())
    print("\nGND copper fill added to B.Cu")
else:
    print("\nWARN: GND net not found — skipping copper fill")

# ── Save ──────────────────────────────────────────────────────────────────────

board.Save(PCB_PATH)
print(f"\nSaved: {PCB_PATH}")
print()
print("Next steps:")
print("  1. PCB Editor > Edit > Update PCB from Schematic")
print("     (links net connectivity from the .kicad_sch file)")
print("  2. PCB Editor > Inspect > Design Rules Checker — fix any DRC errors")
print("  3. Route traces:")
print("     Option A: Route > Interactive Router (manual)")
print("     Option B: Use KiCad MCP for AI-assisted routing")
print("  4. File > Fabrication Outputs > Gerbers to generate Gerbers/")
print()
print("Track width guide (already set in net classes):")
print("  Power (+5V, GND, VIN): 1.0 mm")
print("  CAN bus (CANH/CANL):   0.5 mm")
print("  SPI / UART signals:    0.25 mm")
