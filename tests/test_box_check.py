"""grease/plus4_grease_box_check.py: a print is refused while a Box is on USB but not in Klipper."""
import os
import shutil
import tempfile
import unittest

from grease import core, edits, edits_v160
from grease import plus4_grease_box_check as check
from test_grease import FakeKlipper, Printer, stock_text, stock_texts

try:
    import jinja2
except ImportError:
    jinja2 = None

BEACON = "usb-Beacon_Beacon_RevH_0000-if00"
BOX = "usb-Klipper_QIDI_BOX_V1_1.1.1_%s-if00"
FEATURE = [f for f in edits.FEATURES if f.id == "box_check"][0]


class CommandError(Exception):
    pass


class FakeGcmd(object):
    error = CommandError

    def __init__(self, **params):
        self.params = params
        self.replies = []

    def get_int(self, name, default=None, minval=None, maxval=None):
        return int(self.params.get(name, default))

    def respond_info(self, text):
        self.replies.append(text)


class FakePrinter(object):
    def __init__(self, boxes):
        self.commands = {}
        self.objects = {"gcode": self, "mcu": object(), "mcu U_1": object(), "mcu beacon": object()}
        for box in range(1, boxes + 1):
            self.objects["mcu mcu_box%d" % box] = object()

    def get_printer(self):
        return self

    def lookup_object(self, name, *default):
        return self.objects.get(name, *default) if default else self.objects[name]

    def register_command(self, name, func, desc=None):
        self.commands[name] = func


class BoxCheckTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="plus4-grease-by-id-")
        self.addCleanup(shutil.rmtree, self.folder, True)
        real = check.boxes_on_usb
        self.addCleanup(setattr, check, "boxes_on_usb", real)
        check.boxes_on_usb = lambda: real(self.folder)

    def printer(self, usb, loaded):
        for name in [BEACON] + [BOX % ("AAAA%d" % n) for n in range(usb)]:
            open(os.path.join(self.folder, name), "w").close()
        printer = FakePrinter(loaded)
        self.module = check.load_config(printer)
        return printer

    def start(self, printer):
        printer.commands["_GREASE_BOX_CHECK"](FakeGcmd())

    def ask(self, printer, **params):
        gcmd = FakeGcmd(**params)
        printer.commands["GREASE_BOX_CHECK"](gcmd)
        return gcmd.replies[0]

    def test_a_missing_box_refuses_the_print(self):
        printer = self.printer(usb=1, loaded=0)
        with self.assertRaises(CommandError) as caught:
            self.start(printer)
        message = str(caught.exception)
        self.assertIn("Print not started: The Box is plugged in but Klipper started without it.", message)
        self.assertIn("Switch the printer off", message)
        self.assertNotIn("\n", message)  # Moonraker can't pass on an error of several lines
        self.assertNotIn("AAAA", message)
        self.assertTrue(self.module.get_status(0.)["missing"])

    def test_the_second_of_two_boxes_missing(self):
        with self.assertRaisesRegex(CommandError, "2 Boxes are plugged in but Klipper only has 1"):
            self.start(self.printer(usb=2, loaded=1))

    def test_prints_start_otherwise(self):
        for usb, loaded in ((0, 0), (1, 1), (2, 2), (0, 1)):  # 0, 1: Klipper stops by itself for a lost Box
            self.start(self.printer(usb, loaded))
            for name in os.listdir(self.folder):
                os.remove(os.path.join(self.folder, name))

    def test_no_by_id_folder_lets_the_print_go(self):
        printer = self.printer(usb=1, loaded=0)
        shutil.rmtree(self.folder)
        self.start(printer)

    def test_a_board_with_two_interfaces_is_one_box(self):
        printer = self.printer(usb=1, loaded=1)
        open(os.path.join(self.folder, "usb-Klipper_QIDI_BOX_V1_1.1.1_AAAA0-if02-port0"), "w").close()
        self.start(printer)

    def test_skip_is_for_one_print(self):
        printer = self.printer(usb=1, loaded=0)
        self.assertIn("next print starts anyway", self.ask(printer, SKIP="1"))
        self.start(printer)
        self.assertRaises(CommandError, self.start, printer)

    def test_the_console_says_how_it_stands(self):
        self.assertIn("Klipper started without it. Switch the printer off", self.ask(self.printer(1, 0)))
        self.assertEqual(self.ask(self.printer(1, 1)), "Klipper has the Box.")
        self.assertEqual(self.ask(self.printer(1, 2)), "Klipper has 2 Boxes.")

    def test_no_box_at_all(self):
        self.assertEqual(self.ask(self.printer(0, 0)), "No Box is plugged in.")


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.printer = Printer()
        self.addCleanup(self.printer.cleanup)

    def test_in_and_out(self):
        paths = self.printer.paths
        core.install(paths, FakeKlipper(), self.printer.report)
        self.assertFalse(self.printer.has(edits.BOX_CHECK_MODULE))  # off unless asked
        klipper = FakeKlipper()
        core.install(paths, klipper, self.printer.report, options=["box-check"])
        self.assertEqual((klipper.service_restarts, klipper.restarts), (1, 0))
        self.assertIn("class BoxCheck", self.printer.text(edits.BOX_CHECK_MODULE))
        self.assertIn("[include plus4-grease-box-check.cfg]\n[include KAMP_Settings.cfg]\n",
                      self.printer.text("printer.cfg"))
        self.assertIn("    _GREASE_BOX_CHECK\n", self.printer.macro_text())
        core.uninstall(paths, FakeKlipper(), self.printer.report)
        for name in (edits.BOX_CHECK_MODULE, edits.BOX_CHECK_FILE):
            self.assertFalse(self.printer.has(name))
        for name in ("printer.cfg", "gcode_macro.cfg"):
            self.assertEqual(self.printer.text(name), stock_text(name))

    def test_beside_every_other_option_in_either_order(self):
        others = ["box-control", "box-dry", "board-fan"]
        for order in ([["box-check"], others], [others, ["box-check"]], [others + ["box-check"]]):
            printer = Printer()
            self.addCleanup(printer.cleanup)
            for options in order:
                core.install(printer.paths, FakeKlipper(), printer.report, options=options)
            applied = core.load_state(printer.paths)["applied"]
            self.assertLessEqual({"box_check", "box_control", "box_dry", "box_dry_print_start"}, set(applied))
            core.uninstall(printer.paths, FakeKlipper(), printer.report)
            for name in ("printer.cfg", "gcode_macro.cfg"):
                self.assertEqual(printer.text(name), stock_text(name))

    def test_not_on_1_6_0(self):
        self.assertNotIn("box_check", [f.id for f in edits_v160.FEATURES])

    @unittest.skipIf(jinja2 is None, "jinja2 not installed")
    def test_print_start_asks_before_anything_heats_or_moves(self):
        texts = stock_texts()
        core.apply_feature(texts, FEATURE)
        body = texts["gcode_macro.cfg"].split("[gcode_macro PRINT_START]\ngcode:\n")[1].split("\n[gcode_macro ")[0]
        # What Klipper's own gcode_macro.py builds.
        env = jinja2.Environment("{%", "%}", "{", "}")
        printer = {"toolhead": {"homed_axes": "xyz"},
                   "save_variables": {"variables": {"box_count": 0, "enable_box": 0}},
                   "plus4_grease_box_check": {"missing": True}}

        def lines():
            text = env.from_string(body).render(printer=printer, params={"BED": "100", "HOTEND": "250"})
            return [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
        got = lines()
        self.assertEqual(got[:got.index("_GREASE_BOX_CHECK")],
                         ["AUTOTUNE_SHAPERS", "TOOL_CHANGE_END", "DISABLE_ALL_SENSOR", "CLEAR_PAUSE"])
        del printer["plus4_grease_box_check"]  # the module gone: PRINT_START is QIDI's again
        self.assertEqual(lines(), [line for line in got if line != "_GREASE_BOX_CHECK"])


if __name__ == "__main__":
    unittest.main()
