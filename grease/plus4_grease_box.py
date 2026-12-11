# Plus4 Grease: Box slot motor control for the QIDI Plus 4 (install --box-control).
#
# Advance, Retract and Respool for one QIDI Box slot at a time, with continuous motion, a controlled stop,
# a keepalive lease (the move stops if Fluidd stops checking in) and end-of-filament detection at the slot
# sensor. Installed into ~/klipper/klippy/extras by Plus4 Grease and loaded by [plus4_grease_box].
#
# Based on BubblePRINTS' "QIDI Box Control" V3.8 for the QIDI Plus 5 (box_stream_test.py), used under the
# GNU GPLv3 with its author's permission, and adapted to the Plus 4's Klipper (v0.12.0 from QIDI's PLUS4
# branch): its toolhead has note_kinematic_activity where newer Klipper has note_mcu_movequeue_activity,
# and the Box motors are "box_stepper slotN". The motion queueing follows Klipper's own force_move.py
# (Copyright (C) 2018-2019 Kevin O'Connor <kevin@koconnor.net>, GNU GPLv3).
#
# Steps are generated only from the toolhead's own step-generation pass (a step generator registered at
# connect), never from this module's loop. QIDI's Klipper already generates the Box motors' steps from
# that pass, and itersolve takes each flush time as its new start: a pass with an earlier time than this
# module's own call rewinds it, the next call re-sends steps already queued, and the Box MCU's
# stepcompress shuts Klipper down with "Invalid sequence" (seen on the first run, 2026-12-10).
#
# This file may be distributed under the terms of the GNU GPLv3 license.
#
# The printer runs Python 3.7: keep it to 3.7 syntax.
import logging
import math

import chelper

SLOTS = 16             # box_stepper slot0..slot15: up to four Boxes of four slots
# Seen on a V2.1.1 Plus 4 (docs/plus4-notes.md): positive DISTANCE feeds filament into the Box, the
# slot sensor's runout_button reads 0 with filament and 1 empty, box_extras.b_endstop_state reads 1 with
# the hub clear, and e_endstop_state 1 while filament is in the path to the toolhead.
ACCEL = 50.            # mm/s^2, start of a move (BubblePRINTS' value)
DECEL = 150.           # mm/s^2, end of a move and a controlled stop
MAX_SPEED = 250.       # mm/s, hard limit
MOVE_LIMIT = 1000.     # mm, Advance and Retract
RESPOOL_LIMIT = 200000.  # mm, a respool "until the end" runs at most this far
CONSOLE_LIMIT = 100.   # mm, GREASE_BOX_MOVE from the console (no lease, no Stop button)
LEASE = 4.             # s without a keepalive before a controlled stop
END_PERSIST = 0.10     # s the slot sensor must read empty before it counts
SEGMENT = 0.10         # s of motion queued per step
LEAD_HIGH = 0.45       # s of motion kept queued ahead of the motor
LEAD_FLOOR = 0.10      # s; less than this means the queue ran dry
KINDS = ("advance", "retract", "respool")


def label(slot):
    """QIDI's name for a slot: 0 is 1A, 5 is 2B."""
    return "%d%s" % (slot // 4 + 1, "ABCD"[slot % 4])


class BoxControl:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object("gcode")
        self.max_speed = config.getfloat("max_speed", MAX_SPEED, above=0., maxval=MAX_SPEED)
        self.active = False
        self.pending = None
        self.session = 0
        self.lease = 0.
        self.stop_requested = False
        self.kind = ""
        self.slot = -1
        self.outcome = "idle"
        self.message = ""
        self.moved = 0.
        self.velocity = 0.
        self.slots = 0
        self.gen_stepper = None   # the Box motor being moved, while its steps come from our trapq
        self.registered = False
        self.printer.register_event_handler("klippy:connect", self._connect)
        self.gcode.register_command("GREASE_BOX_MOVE", self.cmd_GREASE_BOX_MOVE,
                                    desc=self.cmd_GREASE_BOX_MOVE_help)
        self.gcode.register_command("_GREASE_BOX_RUN", self.cmd_GREASE_BOX_RUN)
        webhooks = self.printer.lookup_object("webhooks")
        webhooks.register_endpoint("plus4_grease_box/start", self.handle_start)
        webhooks.register_endpoint("plus4_grease_box/keepalive", self.handle_keepalive)
        webhooks.register_endpoint("plus4_grease_box/stop", self.handle_stop)

    def _connect(self):
        toolhead = self.printer.lookup_object("toolhead")
        if hasattr(toolhead, "register_step_generator") and not self.registered:
            toolhead.register_step_generator(self._generate_steps)
            self.registered = True
        self.slots = 0
        while (self.slots < SLOTS
               and self.printer.lookup_object("box_stepper slot%d" % self.slots, None) is not None):
            self.slots += 1

    # ------------------------------------------------------------ sensors
    def _status(self, name, eventtime):
        obj = self.printer.lookup_object(name, None)
        if obj is None:
            return None
        try:
            return obj.get_status(eventtime)
        except Exception:
            return None

    def slot_filament(self, slot, eventtime):
        """True with filament at the slot sensor, False empty, None unknown."""
        status = self._status("box_stepper slot%d" % slot, eventtime)
        value = status.get("runout_button") if status else None
        if value in (0, 1):
            return value == 0
        return None

    def path(self, eventtime):
        """Filament at the hub and in the path to the toolhead: True, False, or None unknown."""
        box = self._status("box_extras", eventtime) or {}
        hub, head = box.get("b_endstop_state"), box.get("e_endstop_state")
        return {"hub": (hub == 0) if hub in (0, 1) else None,
                "head": (head == 1) if head in (0, 1) else None}

    def loaded_slot(self, eventtime):
        """The slot QIDI has loaded to the toolhead, as slotN, or None."""
        box = self._status("box_extras", eventtime) or {}
        saved = (self._status("save_variables", eventtime) or {}).get("variables", {})
        names = set()
        if box.get("loaded_slot"):
            names.add(box["loaded_slot"])
        if box.get("e_endstop_state") == 1 and saved.get("slot_sync"):
            names.add(saved["slot_sync"])
        return names

    # ------------------------------------------------------------ checks
    def check_idle(self, error):
        now = self.reactor.monotonic()
        if self.printer.get_state_message()[1] != "ready":
            raise error("Klipper isn't ready")
        stats = self._status("print_stats", now) or {}
        if stats.get("state") in ("printing", "paused"):
            raise error("Not while a print is running or paused")
        if (self._status("virtual_sdcard", now) or {}).get("is_active"):
            raise error("Not while a print is running")
        if (self._status("pause_resume", now) or {}).get("is_paused"):
            raise error("Not while a print is paused")
        if self.printer.lookup_object("force_move", None) is None:
            raise error("Klipper's [force_move] isn't loaded")

    def plan(self, kind, slot, distance, speed, error, full=False, limit=None):
        """Checks a move and returns its signed distance (positive feeds into the Box)."""
        now = self.reactor.monotonic()
        if kind not in KINDS:
            raise error("Unknown move: %s" % kind)
        if slot not in range(self.slots):
            raise error("No Box slot %d here (slots 0 to %d)" % (slot, self.slots - 1))
        if not (math.isfinite(speed) and 0. < speed <= self.max_speed):
            raise error("Speed must be above 0 and at most %g mm/s" % self.max_speed)
        if kind == "respool" and full:
            distance = RESPOOL_LIMIT
        if not math.isfinite(distance) or distance <= 0.:
            raise error("Distance must be above 0 mm")
        top = limit or (RESPOOL_LIMIT if kind == "respool" else MOVE_LIMIT)
        if distance > top:
            raise error("Distance must be at most %g mm" % top)
        name = "slot%d" % slot
        if name in self.loaded_slot(now):
            raise error("Slot %s is loaded to the toolhead: unload it first" % label(slot))
        present = self.slot_filament(slot, now)
        if present is None:
            raise error("Slot %s's sensor can't be read" % label(slot))
        if not present:
            raise error("No filament at slot %s's sensor" % label(slot))
        if kind == "advance":
            path = self.path(now)
            if path["hub"] is None or path["head"] is None:
                raise error("The Box's hub and toolhead sensors can't be read")
            if path["hub"] or path["head"]:
                raise error("Filament is already at the hub or in the toolhead path")
            return distance
        return -distance

    # ------------------------------------------------------------ webhooks
    def handle_start(self, web_request):
        error = web_request.error
        if self.active or self.pending:
            raise error("A Box move is already running")
        self.check_idle(error)
        kind = web_request.get_str("kind")
        slot = web_request.get_int("slot")
        speed = web_request.get_float("speed")
        full = bool(web_request.get_int("full", 0))
        distance = web_request.get_float("distance", 0.)
        signed = self.plan(kind, slot, distance, speed, error, full)
        self.session += 1
        session = self.session
        self.pending = (kind, slot, signed, speed)
        self.lease = self.reactor.monotonic()
        self._reset(kind, slot, "starting")

        def run(eventtime):
            if self.pending is None or self.session != session:
                return
            try:
                self.gcode.run_script("_GREASE_BOX_RUN SESSION=%d" % session)
            except Exception as e:
                if self.session == session:
                    self.pending = None
                    self.outcome, self.message = "refused", str(e)
                logging.exception("plus4_grease_box: start failed")
        web_request.send({"session": session})
        self.reactor.register_callback(run)

    def handle_keepalive(self, web_request):
        session = web_request.get_int("session")
        ok = (session == self.session and (self.pending is not None or self.active)
              and not self.stop_requested)
        if ok:
            self.lease = self.reactor.monotonic()
        web_request.send({"accepted": ok})

    def handle_stop(self, web_request):
        if self.pending is not None:
            self.pending = None
            self.outcome = "stopped"
        if self.active:
            self.stop_requested = True
        web_request.send({"active": self.active})

    # ------------------------------------------------------------ G-code
    cmd_GREASE_BOX_MOVE_help = ("Move one Box slot motor: SLOT=0-15 (0 is 1A) DISTANCE=mm (positive feeds into the Box, "
                                "at most %g mm) SPEED=mm/s" % CONSOLE_LIMIT)

    def cmd_GREASE_BOX_MOVE(self, gcmd):
        if self.active or self.pending:
            raise gcmd.error("A Box move is already running")
        self.check_idle(gcmd.error)
        slot = gcmd.get_int("SLOT")
        distance = gcmd.get_float("DISTANCE")
        speed = gcmd.get_float("SPEED", 20.)
        kind = "advance" if distance > 0 else "retract"
        signed = self.plan(kind, slot, abs(distance), speed, gcmd.error, limit=CONSOLE_LIMIT)
        self._reset(kind, slot, "running")
        self.move(slot, signed, speed, kind, gcmd.error, leased=False)
        gcmd.respond_info("Box slot %s: %s, %.1f mm. %s" % (label(slot), self.outcome, self.moved, self.message))

    def cmd_GREASE_BOX_RUN(self, gcmd):
        session = gcmd.get_int("SESSION")
        if self.pending is None or session != self.session:
            raise gcmd.error("Box move cancelled")
        kind, slot, signed, speed = self.pending
        self.pending = None
        if self.reactor.monotonic() - self.lease > LEASE:
            self.outcome, self.message = "stopped", "Fluidd stopped checking in before the move started"
            return
        self.check_idle(gcmd.error)
        self.plan(kind, slot, abs(signed), speed, gcmd.error, limit=abs(signed))
        self.move(slot, signed, speed, kind, gcmd.error, leased=True)

    # ------------------------------------------------------------ motion
    def _reset(self, kind, slot, outcome):
        self.kind, self.slot, self.outcome = kind, slot, outcome
        self.message = ""
        self.moved = self.velocity = 0.
        self.stop_requested = False

    def _generate_steps(self, flush_time):
        stepper = self.gen_stepper
        if stepper is not None:
            stepper.generate_steps(flush_time)

    def _phases(self, distance, speed):
        """[duration, acceleration] for a trapezoid move of |distance| at speed."""
        dist = abs(distance)
        peak = min(speed, math.sqrt(2. * dist / (1. / ACCEL + 1. / DECEL)))
        ramp, brake = peak / ACCEL, peak / DECEL
        cruise = max(0., dist - 0.5 * peak * (ramp + brake)) / peak
        return [p for p in ([ramp, ACCEL], [cruise, 0.], [brake, -DECEL]) if p[0] > 1e-6]

    def move(self, slot, distance, speed, kind, error, leased):
        toolhead = self.printer.lookup_object("toolhead")
        force_move = self.printer.lookup_object("force_move")
        stepper = force_move.steppers.get("box_stepper slot%d" % slot)
        if stepper is None:
            raise error("Box motor box_stepper slot%d not found" % slot)
        if not self.registered:
            raise error("This Klipper's toolhead has no register_step_generator: Box control can't run here")
        for name in ("_advance_move_time", "note_kinematic_activity", "flush_step_generation",
                     "get_last_move_time", "wait_moves"):
            if not hasattr(toolhead, name):
                raise error("This Klipper's toolhead has no %s: Box control can't run here" % name)
        ffi_main, ffi_lib = chelper.get_ffi()
        trapq = ffi_main.gc(ffi_lib.trapq_alloc(), ffi_lib.trapq_free)
        kin = ffi_main.gc(ffi_lib.cartesian_stepper_alloc(b"x"), ffi_lib.free)
        direction = 1. if distance > 0 else -1.
        phases = self._phases(distance, speed)
        watch_end = direction < 0          # Retract and Respool stop once the slot sensor is clear
        watch_hub = direction > 0          # Advance stops once filament reaches the hub
        self.active = True
        self.outcome = "running"
        end_seen = hub_seen = False
        try:
            toolhead.wait_moves()
            was_enabled = force_move._force_enable(stepper)
            toolhead.flush_step_generation()
            prev_kin = stepper.set_stepper_kinematics(kin)
            prev_trapq = stepper.set_trapq(trapq)
            stepper.set_position((0., 0., 0.))
            self.gen_stepper = stepper
            tail = toolhead.get_last_move_time()
            x = v = 0.
            empty_since = None
            stopping = False
            next_check = 0.
            while phases:
                now = self.reactor.monotonic()
                if self.printer.get_state_message()[1] != "ready":
                    raise RuntimeError("Klipper stopped during a Box move")
                if now >= next_check and not self.stop_requested:
                    next_check = now + 0.05
                    if watch_end:
                        present = self.slot_filament(slot, now)
                        if present is None:
                            self._stop("Slot sensor can't be read: stopping")
                        elif present:
                            empty_since = None
                        elif empty_since is None:
                            empty_since = now
                        elif now - empty_since >= END_PERSIST:
                            end_seen = True
                            self._stop("Slot sensor clear: stopping")
                    if watch_hub and not self.stop_requested:
                        hub = self.path(now)["hub"]
                        if hub is None:
                            self._stop("Hub sensor can't be read: stopping")
                        elif hub:
                            hub_seen = True
                            self._stop("Filament reached the hub: stopping")
                    if leased and not self.stop_requested and now - self.lease > LEASE:
                        self._stop("Fluidd stopped checking in: stopping")
                if self.stop_requested and not stopping:
                    stopping = True
                    self.outcome = "stopping"
                    phases = [[v / DECEL, -DECEL]] if v > 0. else []
                    if not phases:
                        break
                est = toolhead.mcu.estimated_print_time(now)
                lead = tail - est
                if x and lead < LEAD_FLOOR:
                    raise RuntimeError("Box motion queue ran dry (%.3f s ahead)" % lead)
                if lead >= LEAD_HIGH:
                    self.reactor.pause(now + 0.02)
                    continue
                duration = min(SEGMENT, phases[0][0])
                accel = phases[0][1]
                target = max(0., v + accel * duration)
                if accel > 0.:
                    times, cruise_v = (duration, 0., 0.), target
                elif accel < 0.:
                    times, cruise_v = (0., 0., duration), v
                else:
                    times, cruise_v = (0., duration, 0.), v
                ffi_lib.trapq_append(trapq, tail, times[0], times[1], times[2], x, 0., 0.,
                                     direction, 0., 0., v, cruise_v, abs(accel))
                x += direction * (v + target) * duration / 2.
                tail += duration
                v = target
                toolhead.note_kinematic_activity(tail, set_step_gen_time=True)
                toolhead._advance_move_time(tail)
                self.moved, self.velocity = abs(x), v
                phases[0][0] -= duration
                if phases[0][0] < 1e-6:
                    phases.pop(0)
            toolhead.wait_moves()
            if self.printer.get_state_message()[1] != "ready":
                raise RuntimeError("Klipper stopped during a Box move")
            toolhead.flush_step_generation()
            self.gen_stepper = None
            ffi_lib.trapq_finalize_moves(trapq, tail + 99999.9, tail + 99999.9)
            stepper.set_trapq(prev_trapq)
            stepper.set_stepper_kinematics(prev_kin)
            force_move._restore_enable(stepper, was_enabled)
            self.velocity = 0.
            if end_seen:
                self.outcome = "filament_end"
                self.message = "Slot sensor clear after %.0f mm" % self.moved
            elif hub_seen:
                self.outcome = "hub"
                self.message = "Filament at the hub after %.0f mm" % self.moved
            elif self.stop_requested:
                self.outcome = "stopped"
            else:
                self.outcome = "done"
                if kind == "respool":
                    self.message = "Wound %.0f mm; the slot sensor still sees filament" % self.moved
            logging.info("plus4_grease_box: slot%d %s %s, %.1f mm", slot, kind, self.outcome, self.moved)
        except Exception:
            self.gen_stepper = None
            self.outcome = "fault"
            logging.exception("plus4_grease_box: motion fault")
            self.printer.invoke_shutdown("Plus4 Grease Box control: motion fault (see klippy.log)")
            raise
        finally:
            self.active = False

    def _stop(self, message):
        self.stop_requested = True
        self.message = message

    def get_status(self, eventtime):
        path = self.path(eventtime)
        return {
            "active": self.active,
            "pending": self.pending is not None,
            "session": self.session,
            "kind": self.kind,
            "slot": self.slot,
            "outcome": self.outcome,
            "message": self.message,
            "moved": round(self.moved, 1),
            "velocity": round(self.velocity, 1),
            "stop_requested": self.stop_requested,
            "slots": self.slots,
            "slot_filament": [self.slot_filament(i, eventtime) for i in range(self.slots)],
            "hub": path["hub"],
            "head": path["head"],
            "max_speed": self.max_speed,
            "move_limit": MOVE_LIMIT,
        }


def load_config(config):
    return BoxControl(config)
