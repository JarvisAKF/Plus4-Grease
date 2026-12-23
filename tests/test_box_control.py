"""grease/plus4_grease_box.py against a simulated Klipper: checks, motion queueing, stops."""
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))


class FakeTrapq(object):
    def __init__(self):
        self.segments = []  # (start, accel_t, cruise_t, decel_t, start_pos, direction, start_v, cruise_v, accel)

    def position(self, when):
        """Distance moved by time when (signed)."""
        pos = 0.
        for start, a_t, c_t, d_t, x0, axis, v0, cv, acc in self.segments:
            if when <= start:
                continue
            t = min(when - start, a_t + c_t + d_t)
            if a_t:
                d = v0 * t + 0.5 * acc * t * t
            elif c_t:
                d = v0 * t
            else:
                d = v0 * t - 0.5 * acc * t * t
            pos = x0 + axis * d
        return pos


class FakeLib(object):
    def __init__(self):
        self.trapqs = []

    def trapq_alloc(self):
        self.trapqs.append(FakeTrapq())
        return self.trapqs[-1]

    def trapq_free(self, _):
        pass

    def cartesian_stepper_alloc(self, axis):
        return ("kin", axis)

    def free(self, _):
        pass

    def trapq_append(self, tq, start, a_t, c_t, d_t, x, y, z, ax, ay, az, start_v, cruise_v, accel):
        tq.segments.append((start, a_t, c_t, d_t, x, ax, start_v, cruise_v, accel))

    def trapq_finalize_moves(self, tq, a, b):
        pass


LIB = FakeLib()


class FakeFfi(object):
    @staticmethod
    def gc(obj, _):
        return obj


sys.modules["chelper"] = types.SimpleNamespace(get_ffi=lambda: (FakeFfi(), LIB))
from grease import plus4_grease_box as box  # noqa: E402


class CommandError(Exception):
    pass


class FakeReactor(object):
    NEVER = 9e99

    def __init__(self):
        self.t = 100.
        self.hooks = []
        self.callbacks = []

    def monotonic(self):
        return self.t

    def pause(self, waketime):
        self.t = max(self.t, waketime)
        for hook in list(self.hooks):
            hook(self.t)
        return self.t

    def register_callback(self, callback):
        self.callbacks.append(callback)


class FakeMcu(object):
    def __init__(self, reactor):
        self.reactor = reactor

    def estimated_print_time(self, eventtime):
        return eventtime


class FakeToolhead(object):
    def __init__(self, reactor):
        self.reactor = reactor
        self.mcu = FakeMcu(reactor)
        self.print_time = 0.
        self.step_gen_time = 0.
        self.kin_flush_delay = 0.02
        self.step_generators = []

    def register_step_generator(self, handler):
        self.step_generators.append(handler)

    def _flush(self, when):
        for sg in self.step_generators:
            sg(when)

    def get_last_move_time(self):
        self.print_time = max(self.print_time, self.reactor.t + 0.25)
        return self.print_time

    def _advance_move_time(self, when):
        # As Klipper's: step generators run up to print_time less the kinematic flush delay.
        self.print_time = max(self.print_time, when)
        self._flush(self.print_time - self.kin_flush_delay)

    def note_kinematic_activity(self, when, set_step_gen_time=False):
        if set_step_gen_time:
            self.step_gen_time = max(self.step_gen_time, when)

    def flush_step_generation(self):
        self._flush(self.step_gen_time)

    def wait_moves(self):
        if self.print_time > self.reactor.t:
            self.reactor.pause(self.print_time)


class FakeStepper(object):
    def __init__(self, name):
        self.name = name
        self.trapq, self.kin = "toolhead-trapq", "extruder-kin"
        self.generated = 0.
        self.last_flush = 0.

    def set_stepper_kinematics(self, kin):
        old, self.kin = self.kin, kin
        return old

    def set_trapq(self, tq):
        old, self.trapq = self.trapq, tq
        return old

    def set_position(self, coord):
        pass

    def generate_steps(self, when):
        # itersolve takes each flush time as its new start: going back and then forward again re-sends steps
        # already queued, which the Box MCU's stepcompress rejects ("Invalid sequence").
        if when < self.generated and isinstance(self.trapq, FakeTrapq):
            raise RuntimeError("stepcompress: Invalid sequence")
        if isinstance(self.trapq, FakeTrapq):
            self.generated = max(self.generated, when)
        self.last_flush = when


class FakeForceMove(object):
    def __init__(self, steppers):
        self.steppers = {s.name: s for s in steppers}
        self.restored = []

    def _force_enable(self, stepper):
        return False

    def _restore_enable(self, stepper, was):
        self.restored.append((stepper.name, was))


class Obj(object):
    def __init__(self, status):
        self.status = status

    def get_status(self, eventtime):
        return self.status() if callable(self.status) else self.status


class FakeGcmd(object):
    error = CommandError

    def __init__(self, params):
        self.params = params
        self.replies = []

    def get_int(self, name, default=None):
        return int(self.params.get(name, default))

    def get_float(self, name, default=None):
        return float(self.params.get(name, default))

    def respond_info(self, text):
        self.replies.append(text)


class FakeGcode(object):
    def __init__(self):
        self.commands = {}

    def register_command(self, name, handler, desc=None):
        self.commands[name] = handler

    def run_script(self, script):
        name, _, rest = script.partition(" ")
        params = dict(p.split("=") for p in rest.split())
        self.commands[name](FakeGcmd(params))


class FakeRequest(object):
    error = CommandError

    def __init__(self, **params):
        self.params = params
        self.sent = None

    def get_str(self, name, default=None):
        return str(self.params.get(name, default))

    def get_int(self, name, default=None):
        return int(self.params.get(name, default))

    def get_float(self, name, default=None):
        return float(self.params.get(name, default))

    def send(self, data):
        self.sent = data


class FakeWebhooks(object):
    def __init__(self):
        self.endpoints = {}

    def register_endpoint(self, path, callback):
        self.endpoints[path] = callback


class FakePrinter(object):
    def __init__(self):
        self.reactor = FakeReactor()
        self.gcode = FakeGcode()
        self.webhooks = FakeWebhooks()
        self.toolhead = FakeToolhead(self.reactor)
        self.steppers = [FakeStepper("box_stepper slot%d" % i) for i in range(4)]
        self.force_move = FakeForceMove(self.steppers)
        self.shutdown = None
        self.state = "standby"
        self.loaded = "slot16"
        self.hub = 1          # b_endstop_state: 1 clear
        self.head = 0         # e_endstop_state: 0 clear
        # runout_button per slot: 0 filament, 1 empty. A callable gets the slot's wound distance.
        self.sensor = [0, 0, 0, 1]
        self.handlers = {}
        self.objects = {
            "gcode": self.gcode, "webhooks": self.webhooks, "toolhead": self.toolhead,
            "force_move": self.force_move,
            "print_stats": Obj(lambda: {"state": self.state}),
            "virtual_sdcard": Obj({"is_active": False}),
            "pause_resume": Obj({"is_paused": False}),
            "box_extras": Obj(lambda: {"loaded_slot": self.loaded, "b_endstop_state": self.hub,
                                       "e_endstop_state": self.head}),
            "save_variables": Obj({"variables": {"slot_sync": "slot-1"}}),
        }
        for i in range(4):
            self.objects["box_stepper slot%d" % i] = Obj(self._runout(i))

    def _runout(self, slot):
        def status():
            value = self.sensor[slot]
            if callable(value):
                tq = self.steppers[slot].trapq
                moved = tq.position(self.reactor.t) if isinstance(tq, FakeTrapq) else 0.
                value = value(moved)
            return {"runout_button": value, "rfid_state": 0}
        return status

    def get_reactor(self):
        return self.reactor

    def lookup_object(self, name, default=Exception):
        if name in self.objects:
            return self.objects[name]
        if default is Exception:
            raise KeyError(name)
        return default

    def register_event_handler(self, event, handler):
        self.handlers[event] = handler

    def get_state_message(self):
        return ("", "shutdown" if self.shutdown else "ready")

    def invoke_shutdown(self, message):
        self.shutdown = message


class FakeConfig(object):
    def __init__(self, printer):
        self.printer = printer

    def get_printer(self):
        return self.printer

    def getfloat(self, name, default, above=None, maxval=None):
        return default


def make():
    printer = FakePrinter()
    # QIDI's Klipper generates the Box motors' steps from the toolhead's pass too (seen on the printer).
    for stepper in printer.steppers:
        printer.toolhead.register_step_generator(stepper.generate_steps)
    control = box.load_config(FakeConfig(printer))
    printer.handlers["klippy:connect"]()
    printer.objects["plus4_grease_box"] = control
    return printer, control


def segments(printer, slot):
    return printer.steppers[slot].trapq.segments if isinstance(printer.steppers[slot].trapq, FakeTrapq) else \
        LIB.trapqs[-1].segments


class UpdateTests(unittest.TestCase):
    def test_install_updates_the_0_16_0_module(self):
        import subprocess
        from grease import core, edits
        feature = [f for f in edits.FEATURES if f.id == "box_control"][0]
        try:
            old = subprocess.run(["git", "-C", os.path.join(HERE, ".."), "show", "79f9fd2:grease/plus4_grease_box.py"],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True).stdout.decode("utf-8")
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("needs the git history (0.16.0's module)")
        cfg = dict(feature.files)[edits.BOX_CONTROL_FILE]
        edit = feature.edits[0]
        texts = {edits.BOX_CONTROL_MODULE: old, edits.BOX_CONTROL_FILE: cfg, edit.file: edit.replace}
        self.assertEqual(core.feature_status(texts, feature), "update")
        texts[edits.BOX_CONTROL_MODULE] = dict(feature.files)[edits.BOX_CONTROL_MODULE]
        self.assertEqual(core.feature_status(texts, feature), "applied")
        # 0.16.0 and 0.16.1 wrote the config file with CRLF line endings: install updates it too.
        texts[edits.BOX_CONTROL_FILE] = cfg.replace("\n", "\r\n")
        self.assertEqual(core.feature_status(texts, feature), "update")

    def test_files_have_unix_line_endings(self):
        from grease import edits
        feature = [f for f in edits.FEATURES if f.id == "box_control"][0]
        for name, text in feature.files:
            self.assertNotIn("\r", text, name)

    def test_the_include_applies_on_v2_1_1_and_1_7_1_and_not_in_the_1_6_0_list(self):
        from grease import core, edits, edits_v160
        feature = [f for f in edits.FEATURES if f.id == "box_control"][0]
        stock = os.path.join(HERE, "..", "stock")
        for version in ("plus4-2.1.1", "plus4-1.7.1"):
            with open(os.path.join(stock, version, "printer.cfg"), encoding="utf-8", newline="") as handle:
                text = handle.read()
            self.assertEqual(core.feature_status({"printer.cfg": text}, feature._replace(files=())), "available",
                             version)
        self.assertNotIn("box_control", [f.id for f in edits_v160.FEATURES])
        # The owner's printer.cfg as 0.16.0 and 0.16.1 installed it.
        installed = ("[force_move]\nenable_force_move : True\n\n# Plus4 Grease (--box-control): Box slot motor "
                     "control.\n[include plus4-grease-box-control.cfg]\n\n[print_stats_manager]\n")
        self.assertEqual(core.feature_status({"printer.cfg": installed}, feature._replace(files=())), "applied")

class RestartTests(unittest.TestCase):
    """An install that writes a Klipper module restarts the klipper service: Klipper's RESTART keeps running
    the module it imported at start (0.16.0's, on the owner's printer, after 0.16.1 was installed)."""

    class Klipper(object):
        def __init__(self):
            self.calls = []

        def process_id(self):
            return 7

        def wait_ready(self, before=None):
            self.calls.append(("wait_ready", before))
            return True

        def restart_and_wait(self):
            self.calls.append(("restart",))
            return True

    def runner(self, ok):
        import subprocess
        def run(command, **kwargs):
            self.commands.append(command)
            return subprocess.CompletedProcess(command, 0 if ok else 1, stdout="" if ok else "denied")
        return run

    def setUp(self):
        self.commands, self.lines = [], []

    def test_box_control_writes_a_module(self):
        from grease import core, edits
        self.assertTrue(core.loads_modules([f for f in edits.FEATURES if f.id == "box_control"]))
        self.assertFalse(core.loads_modules([f for f in edits.FEATURES if f.id not in ("box_control", "box_check")]))

    def test_a_module_restarts_the_service(self):
        from grease import core
        klipper = self.Klipper()
        self.assertTrue(core.restart_klipper(klipper, self.lines.append, self.runner(True), modules=True))
        self.assertEqual(self.commands, [["sudo", "systemctl", "restart", "klipper"]])
        self.assertEqual(klipper.calls, [("wait_ready", 7)])

    def test_without_the_service_it_falls_back_to_restart_and_says_so(self):
        from grease import core
        klipper = self.Klipper()
        self.assertTrue(core.restart_klipper(klipper, self.lines.append, self.runner(False), modules=True))
        self.assertEqual(klipper.calls, [("restart",)])
        self.assertIn("next power-up", self.lines[0])

    def test_config_only_changes_use_restart(self):
        from grease import core
        klipper = self.Klipper()
        core.restart_klipper(klipper, self.lines.append, self.runner(True), modules=False)
        self.assertEqual((self.commands, klipper.calls), ([], [("restart",)]))

    def test_wait_ready_ignores_the_old_process(self):
        from grease import klipper as kl
        answers = iter([("ready", 7), ("unknown", None), ("ready", 8)])
        now = [0.]
        k = kl.Klipper(sleep=lambda s: now.__setitem__(0, now[0] + s), clock=lambda: now[0])
        current = {}

        def get(path):
            state, pid = current["v"]
            return {"state": state, "process_id": pid}

        def state():
            current["v"] = next(answers)
            return current["v"][0]
        k._get, k.state = get, state
        self.assertTrue(k.wait_ready(before=7))
        self.assertEqual(current["v"], ("ready", 8))


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.printer, self.control = make()

    def start(self, **params):
        request = FakeRequest(**params)
        self.printer.webhooks.endpoints["plus4_grease_box/start"](request)
        return request

    def refused(self, text, **params):
        with self.assertRaises(CommandError) as caught:
            self.start(**params)
        self.assertIn(text, str(caught.exception))

    def test_finds_the_four_slots(self):
        self.assertEqual(self.control.slots, 4)
        self.assertEqual(box.label(0), "1A")
        self.assertEqual(box.label(5), "2B")

    def test_not_while_printing_or_paused(self):
        for state in ("printing", "paused"):
            self.printer.state = state
            self.refused("print", kind="retract", slot=0, distance=10, speed=20)

    def test_not_the_loaded_slot(self):
        self.printer.loaded = "slot0"
        self.refused("1A is loaded to the toolhead", kind="retract", slot=0, distance=10, speed=20)

    def test_the_slot_synced_while_filament_is_in_the_toolhead_path_counts_as_loaded(self):
        self.printer.head = 1
        self.printer.objects["save_variables"] = Obj({"variables": {"slot_sync": "slot2"}})
        self.refused("1C is loaded", kind="respool", slot=2, distance=10, speed=20)

    def test_needs_filament_at_the_slot_sensor(self):
        self.refused("No filament at slot 1D", kind="retract", slot=3, distance=10, speed=20)

    def test_advance_needs_a_clear_hub_and_toolhead_path(self):
        self.printer.hub = 0
        self.refused("already at the hub", kind="advance", slot=0, distance=10, speed=20)

    def test_limits(self):
        self.refused("at most 250", kind="advance", slot=0, distance=10, speed=300)
        self.refused("at most 1000", kind="advance", slot=0, distance=1001, speed=20)
        self.refused("No Box slot 4", kind="advance", slot=4, distance=10, speed=20)
        self.refused("Unknown move", kind="spin", slot=0, distance=10, speed=20)
        self.refused("above 0 mm", kind="retract", slot=0, distance=0, speed=20)

    def test_one_move_at_a_time(self):
        self.start(kind="retract", slot=0, distance=10, speed=20)
        self.refused("already running", kind="retract", slot=1, distance=10, speed=20)

    def test_console_moves_are_short(self):
        with self.assertRaises(CommandError):
            self.printer.gcode.run_script("GREASE_BOX_MOVE SLOT=0 DISTANCE=150 SPEED=20")


class MotionTests(unittest.TestCase):
    def setUp(self):
        self.printer, self.control = make()

    def run_leased(self, keepalive=True, **params):
        request = FakeRequest(**params)
        self.printer.webhooks.endpoints["plus4_grease_box/start"](request)
        session = request.sent["session"]
        if keepalive:
            def ping(now):
                self.printer.webhooks.endpoints["plus4_grease_box/keepalive"](FakeRequest(session=session))
            self.printer.reactor.hooks.append(ping)
        for callback in self.printer.reactor.callbacks:
            callback(self.printer.reactor.t)
        return self.control.get_status(self.printer.reactor.t)

    def check_profile(self, segs, speed):
        v = 0.
        for start, a_t, c_t, d_t, x0, axis, v0, cv, acc in segs:
            self.assertAlmostEqual(v0, v, places=6)
            self.assertLessEqual(cv, speed + 1e-9)
            v = v0 + acc * a_t - acc * d_t
            self.assertGreaterEqual(v, -1e-9)
        self.assertAlmostEqual(v, 0., places=6)
        for (s1, a1, c1, d1, *_), (s2, *_) in zip(segs, segs[1:]):
            self.assertAlmostEqual(s1 + a1 + c1 + d1, s2, places=9)

    def test_advance_moves_the_distance_and_puts_things_back(self):
        status = self.run_leased(kind="advance", slot=0, distance=50, speed=20)
        self.assertEqual(status["outcome"], "done")
        segs = segments(self.printer, 0)
        self.assertAlmostEqual(LIB.trapqs[-1].position(1e9), 50., places=6)
        self.check_profile(segs, 20.)
        stepper = self.printer.steppers[0]
        last = segs[-1]
        self.assertGreaterEqual(stepper.generated, last[0] + last[1] + last[2] + last[3] - 1e-9)  # every step sent
        self.assertEqual((stepper.trapq, stepper.kin), ("toolhead-trapq", "extruder-kin"))
        self.assertEqual(self.printer.force_move.restored, [("box_stepper slot0", False)])
        self.assertIsNone(self.printer.shutdown)

    def test_retract_is_negative(self):
        self.run_leased(kind="retract", slot=1, distance=30, speed=20)
        self.assertAlmostEqual(LIB.trapqs[-1].position(1e9), -30., places=6)

    def test_respool_stops_once_the_slot_sensor_is_clear(self):
        self.printer.sensor[0] = lambda moved: 1 if moved <= -300. else 0
        status = self.run_leased(kind="respool", slot=0, full=1, speed=100)
        self.assertEqual(status["outcome"], "filament_end")
        wound = -LIB.trapqs[-1].position(1e9)
        self.assertGreater(wound, 300.)
        self.assertLess(wound, 300. + 100. * (box.LEAD_HIGH + box.END_PERSIST + 0.1) + 100. ** 2 / (2 * box.DECEL))
        self.check_profile(segments(self.printer, 0), 100.)

    def test_advance_stops_at_the_hub(self):
        def hub(now):
            if LIB.trapqs[-1].position(now) >= 80.:
                self.printer.hub = 0
        self.printer.reactor.hooks.append(hub)
        status = self.run_leased(kind="advance", slot=2, distance=500, speed=50)
        self.assertEqual(status["outcome"], "hub")
        self.assertLess(LIB.trapqs[-1].position(1e9), 150.)

    def test_no_keepalive_stops_it(self):
        status = self.run_leased(keepalive=False, kind="respool", slot=0, distance=5000, speed=50)
        self.assertEqual(status["outcome"], "stopped")
        self.assertIn("stopped checking in", status["message"])
        self.assertLess(-LIB.trapqs[-1].position(1e9), 50. * (box.LEASE + 1.))
        self.check_profile(segments(self.printer, 0), 50.)

    def test_stop_decelerates(self):
        def stop(now):
            if -LIB.trapqs[-1].position(now) >= 200.:
                self.printer.webhooks.endpoints["plus4_grease_box/stop"](FakeRequest())
        self.printer.reactor.hooks.append(stop)
        status = self.run_leased(kind="respool", slot=0, distance=5000, speed=150)
        self.assertEqual(status["outcome"], "stopped")
        self.assertLess(-LIB.trapqs[-1].position(1e9), 200. + 150. * 0.6 + 150. ** 2 / (2 * box.DECEL))
        self.check_profile(segments(self.printer, 0), 150.)

    def test_console_move(self):
        gcmd = FakeGcmd({"SLOT": "0", "DISTANCE": "5", "SPEED": "10"})
        self.printer.gcode.commands["GREASE_BOX_MOVE"](gcmd)
        self.assertAlmostEqual(LIB.trapqs[-1].position(1e9), 5., places=6)
        self.assertIn("Box slot 1A: done, 5.0 mm", gcmd.replies[0])


if __name__ == "__main__":
    unittest.main()
