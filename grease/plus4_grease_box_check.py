# Plus4 Grease: is every QIDI Box on USB also in Klipper? (install --box-check)
#
# Klipper sometimes starts without a Box that's plugged in and switched on: SAVE_CONFIG and FIRMWARE_RESTART
# reset the Box's board too, and Klipper can read its config before the board is back on USB. A print
# started then heats, probes and scans for ten minutes, and stops with "Filament NOT present" because the
# Box never loaded anything (seen on a V2.1.1 Plus 4, 2026-12-23). PRINT_START calls _GREASE_BOX_CHECK before
# anything heats, which refuses such a print. GREASE_BOX_CHECK says how things stand.
#
# It only reads: the names in /dev/serial/by-id, and which Box boards Klipper has. If it can't read them it
# lets the print go. Installed into ~/klipper/klippy/extras by Plus4 Grease and loaded by
# [plus4_grease_box_check].
#
# This file may be distributed under the terms of the GNU GPLv3 license.
#
# The printer runs Python 3.7: keep it to 3.7 syntax.
import os
import re

BY_ID = "/dev/serial/by-id"
MAX_BOXES = 4
# usb-Klipper_QIDI_BOX_V1_1.1.1_<serial>-if00: one board per Box. The names carry serial numbers, so they're
# never logged or shown.
BOX_NAME = re.compile(r"QIDI_BOX", re.IGNORECASE)
INTERFACE = re.compile(r"-if\d+.*$")
FIX = ("Switch the printer off, check the Box is on, wait 10 seconds and switch the printer back on. "
       "GREASE_BOX_CHECK says when Klipper has the Box.")


def boxes_on_usb(folder=BY_ID):
    """How many Box boards Linux sees, or 0 if that can't be read (the folder is gone with no USB serial device)."""
    try:
        names = os.listdir(folder)
    except OSError:
        return 0
    return len({INTERFACE.sub("", name) for name in names if BOX_NAME.search(name)})


class BoxCheck:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.skip = False
        gcode = self.printer.lookup_object("gcode")
        gcode.register_command("GREASE_BOX_CHECK", self.cmd_GREASE_BOX_CHECK, desc=self.cmd_GREASE_BOX_CHECK_help)
        gcode.register_command("_GREASE_BOX_CHECK", self.cmd_print_check)

    def counts(self):
        """(Boxes on USB, Boxes Klipper has)."""
        loaded = sum(self.printer.lookup_object("mcu mcu_box%d" % box, None) is not None
                     for box in range(1, MAX_BOXES + 1))
        return boxes_on_usb(), loaded

    def problem(self):
        usb, loaded = self.counts()
        if usb <= loaded:
            return ""
        if loaded:
            return "%d Boxes are plugged in but Klipper only has %d." % (usb, loaded)
        return "The Box is plugged in but Klipper started without it."

    cmd_GREASE_BOX_CHECK_help = ("Say whether Klipper has every Box that's plugged in. SKIP=1 lets the next print "
                                 "start without the Box")

    def cmd_GREASE_BOX_CHECK(self, gcmd):
        self.skip = bool(gcmd.get_int("SKIP", 0, minval=0, maxval=1))
        problem = self.problem()
        if problem and self.skip:
            gcmd.respond_info(problem + " The next print starts anyway, so load the outside spool first.")
        elif problem:
            gcmd.respond_info(problem + " " + FIX)
        else:
            usb, loaded = self.counts()
            gcmd.respond_info("Klipper has the Box." if loaded == 1 else "Klipper has %d Boxes." % loaded if loaded
                              else "No Box is plugged in.")

    def cmd_print_check(self, gcmd):
        skip, self.skip = self.skip, False
        problem = self.problem()
        if problem and not skip:
            raise gcmd.error("Print not started: " + problem + " " + FIX
                             + " To print from the outside spool instead, send GREASE_BOX_CHECK SKIP=1 first.")

    def get_status(self, eventtime):
        usb, loaded = self.counts()
        return {"usb_boxes": usb, "klipper_boxes": loaded, "missing": usb > loaded}


def load_config(config):
    return BoxCheck(config)
