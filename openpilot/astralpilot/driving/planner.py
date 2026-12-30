"""How this car follows, stops and pulls away: comma's planner with more to it.

comma's planner takes the lowest of three requests: the MPC behind a lead, the cruise law up to the set speed, and the model's own. That stays, and so does
everything around it. What is added, in the order it happens:

  the MPC's request         mpc.py, gaps.py       shorter gaps at low speed
                            gap_hold.py           brakes early and evenly behind a slower lead, and holds the gap
                            roll_up.py            closes up behind a stopping car in one go
  the model's request       lead_follow.py        may be exceeded to close a gap,
                            open_road.py          to reach the set speed,
                            launch.py             and to pull away. None of that while the driver signals for a turn
  the lowest of the three   early_brake.py        a little more, sooner, behind a lead braking to a stop
                            stop_guard.py         never weaker than stopping with room takes
                            plan_brake.py         enough for a stop the model plans with no car ahead
                            soft_stop.py          eases off as the car comes to rest

A bad number in an input neither gets out of here nor stays in: see lowest() and reset_helpers().
"""
from collections import deque

import numpy as np
import openpilot.cereal.messaging as messaging
from opendbc.car.interfaces import ACCEL_MIN, ACCEL_MAX
from openpilot.astralpilot.driving.early_brake import EarlyBrake
from openpilot.astralpilot.driving.gap_hold import GapHold
from openpilot.astralpilot.driving.gaps import get_target_gap
from openpilot.astralpilot.driving.launch import Launch, get_launch_jerk
from openpilot.astralpilot.driving.lead_follow import lead_follow_allowance
from openpilot.astralpilot.driving.mpc import LongitudinalMpc
from openpilot.astralpilot.driving.open_road import DriverGo, OpenRoad
from openpilot.astralpilot.driving.plan_brake import PlanBrake
from openpilot.astralpilot.driving.roll_up import RollUp
from openpilot.astralpilot.driving.soft_stop import SoftStop
from openpilot.astralpilot.driving.steering import BLINKER_SPEED
from openpilot.astralpilot.driving.stop_guard import StopGuard
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.car.cruise import V_CRUISE_MAX, V_CRUISE_UNSET
from openpilot.selfdrive.controls.lib import longitudinal_planner as commas
from openpilot.selfdrive.controls.lib.drive_helpers import get_accel_from_plan, should_stop
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import LongitudinalPlanSource
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import T_IDXS as T_IDXS_MPC

FOLLOW_RATE = 1.5  # m/s^3: lead_follow.py goes by the camera's lead speed, which jumps from frame to frame
SIGNAL_RATE = 2.0  # share of the allowances per s, to none with one blinker on under BLINKER_SPEED, and back
BAD_FRAMES = 10  # this many frames with a bad number in 1 s and the plan is invalid: the driver gets an alert and the car back


def get_cruise_accel(v_cruise, v_ego, a_cruise, a_target, dt, a_min, jerk_up):
  """The cruise law's next request: comma's, but it may rise at jerk_up, and last frame's numbers count only if they are numbers."""
  last = [a for a in (a_cruise, a_target) if np.isfinite(a)] or [0.0]
  jerk = float(np.interp(v_ego, commas.J_CRUISE_BP, commas.J_CRUISE_VALS))
  wanted = np.clip(v_cruise - v_ego, a_min, ACCEL_MAX)
  return float(np.clip(wanted, min(last) - jerk * dt, last[0] + max(jerk, jerk_up) * dt))


class LongitudinalPlanner(commas.LongitudinalPlanner):
  mpc: LongitudinalMpc

  def __init__(self, CP, init_v=0.0, init_a=0.0, dt=DT_MDL):
    super().__init__(CP, init_v, init_a, dt)
    self.mpc = LongitudinalMpc(dt=dt)
    self.cruise_sm = messaging.SubMaster(['astralpilotCruise'])  # apart: without it the plan is as good
    self.driver_go = DriverGo(dt)
    self.open_road = OpenRoad(dt)
    self.launch = Launch(dt)
    self.gap_hold = GapHold(dt)
    self.roll_up = RollUp(dt)
    self.early_brake = EarlyBrake(dt)
    self.stop_guard = StopGuard(dt)
    self.plan_brake = PlanBrake(dt)
    self.soft_stop = SoftStop(dt)
    self.follow_allowance = 0.0
    self.allowed = 1.0  # share of what may be added to the model's request
    self.a_mpc_start = init_a  # where the MPC goes on from
    self.last_request = init_a  # the lowest of the three, before the helpers that brake more
    self.last_stop = False
    self.bad_frames = deque(maxlen=2 * BAD_FRAMES)  # they may come and go

  def helpers(self):
    """Each with what it carries from frame to frame."""
    return ((self.accel_boost, self.accel_boost.plan_ahead_filter.x + self.accel_boost.bias_filter.x), (self.curve_speed, self.curve_speed.accel_offset),
            (self.open_road, self.open_road.allowance), (self.launch, self.launch.allowance), (self.gap_hold, self.gap_hold.offset + self.gap_hold.above),
            (self.roll_up, self.roll_up.lift), (self.early_brake, self.early_brake.extra), (self.stop_guard, self.stop_guard.brake),
            (self.plan_brake, self.plan_brake.x + self.plan_brake.extra), (self.soft_stop, self.soft_stop.finish))

  def reset_helpers(self, only_bad=False):
    """only_bad: just the ones that kept a bad number, and no other. stop_guard.py may be what is braking now."""
    for helper, kept in self.helpers():
      if not only_bad or not np.isfinite(kept):
        helper.reset()
    if not only_bad or not np.isfinite(self.follow_allowance):
      self.follow_allowance = 0.0

  def lowest(self, candidates):
    """The lowest request, and its source. In min() a NaN hides the others; the last request stands in for a bad one, so while it lasts the request can only
    fall, and after BAD_FRAMES the driver is told (publish)."""
    bad = not np.isfinite([accel for accel, _ in candidates]).all()
    self.bad_frames.append(bad)
    if bad:
      if sum(self.bad_frames) in (1, BAD_FRAMES):
        cloudlog.error(f"longitudinal plan: bad number, {sum(self.bad_frames)} in the last second")
      candidates = [(accel if np.isfinite(accel) else self.last_request, source) for accel, source in candidates]
    return min(candidates, key=lambda c: c[0])

  def update(self, sm):
    CS, model = sm['carState'], sm['modelV2']
    leads = (sm['radarState'].leadOne, sm['radarState'].leadTwo)
    lead = leads[0]
    personality = sm['selfdriveState'].personality
    force_decel = sm['controlsState'].forceDecel
    v_ego = CS.vEgo
    v_cruise = min(CS.vCruise, V_CRUISE_MAX) * CV.KPH_TO_MS
    v_cruise_initialized = CS.vCruise != V_CRUISE_UNSET
    self.cruise_sm.update(0)
    go = self.driver_go.update(sm['selfdriveState'].enabled and v_cruise_initialized, v_cruise, v_ego, self.cruise_sm['astralpilotCruise'].byMap) and \
         not force_decel
    a_cruise_min = commas.A_CRUISE_MIN
    if force_decel:
      v_cruise = 0.0
      a_cruise_min = commas.A_FORCE_DECEL_MIN

    # Start over from what the car does while not engaged, or while the driver controls the speed
    reset_state = sm['controlsState'].longControlState == LongCtrlState.off or not v_cruise_initialized
    if reset_state:
      self.v_desired_filter.x = v_ego
      self.output_a_target = float(np.clip(np.nan_to_num(CS.aEgo), ACCEL_MIN, ACCEL_MAX))
      self.a_cruise = self.a_mpc_start = self.last_request = self.output_a_target
      self.reset_helpers()

    # Prevent divergence, smooth in current v_ego
    self.v_desired_filter.x = max(0.0, self.v_desired_filter.update(v_ego))
    v_desired = self.v_desired_filter.x

    # ***** the MPC *****
    # No change cost when the driver is controlling the speed, or at a standstill
    self.mpc.set_weights(not (reset_state or CS.standstill), personality=personality, v_rel=lead.vLead - v_ego if lead.present else 0.0,
                         gap=lead.dRel if lead.present else None, v_ego=v_ego)
    self.mpc.set_cur_state(v_desired, self.a_mpc_start)
    self.mpc.update(model, sm['radarState'], personality=personality)
    self.v_desired_trajectory = np.interp(commas.CONTROL_N_T_IDX, T_IDXS_MPC, self.mpc.v_solution)
    self.a_desired_trajectory = np.interp(commas.CONTROL_N_T_IDX, T_IDXS_MPC, self.mpc.a_solution)
    self.j_desired_trajectory = np.interp(commas.CONTROL_N_T_IDX, T_IDXS_MPC[:-1], self.mpc.j_solution)

    self.fcw = self.mpc.crash_cnt > 2 and not CS.standstill
    if self.fcw:
      cloudlog.info("FCW triggered")

    a_mpc = get_accel_from_plan(self.v_desired_trajectory, self.a_desired_trajectory, commas.CONTROL_N_T_IDX,
                                action_t=self.CP.longitudinalActuatorDelay + DT_MDL)
    mpc_should_stop = should_stop(v_ego, a_mpc)

    # ***** the model *****
    curve_offset = self.curve_speed.update(model, sm['vehicleParameters'].roll)
    a_model = self.accel_boost.update(sm, model.action.desiredAcceleration + curve_offset, curve_offset)

    # ***** the cruise law *****
    a_cruise = get_cruise_accel(v_cruise, v_desired, self.a_cruise, self.output_a_target, self.dt, a_cruise_min, get_launch_jerk(personality, v_desired))
    if np.isfinite(a_cruise):
      self.a_cruise = a_cruise

    # one plan alone doesn't let go of a stop: the car would lurch against its brakes and stand again
    stop = bool(mpc_should_stop or should_stop(v_ego, self.a_cruise) or model.action.shouldStop)
    self.output_should_stop, self.last_stop = stop or self.last_stop, stop

    # ***** what is allowed over the model's request, and what the MPC's becomes *****
    follow = lead_follow_allowance(personality, lead, v_ego, a_model, model.action.shouldStop, curve_offset, CS.steeringAngleDeg)
    self.follow_allowance = float(np.clip(follow, self.follow_allowance - FOLLOW_RATE * self.dt, self.follow_allowance + FOLLOW_RATE * self.dt))
    # Turning off the road, the car ahead goes on and leaves the picture: to them that is a road that has become free. The model knows about the turn
    signals = CS.leftBlinker != CS.rightBlinker and v_ego < BLINKER_SPEED
    self.allowed = float(np.clip(self.allowed + (-SIGNAL_RATE if signals else SIGNAL_RATE) * self.dt, 0.0, 1.0))
    a_model += self.allowed * max(self.follow_allowance,
                                  self.open_road.update(personality, model, lead, v_ego, model.action.desiredAcceleration, curve_offset, go),
                                  self.launch.update(personality, model, v_ego, curve_offset, CS.steeringAngleDeg))
    a_mpc = self.gap_hold.update(personality, leads, v_ego, get_target_gap(personality, v_ego), a_mpc)
    a_mpc = self.roll_up.update(personality, leads, v_ego, a_mpc)
    if self.mpc.failed:
      a_mpc = float('nan')

    request, self.mpc.source = self.lowest([(a_mpc, self.mpc.source), (self.a_cruise, LongitudinalPlanSource.cruise), (a_model, LongitudinalPlanSource.e2e)])
    self.last_request = float(request)

    # ***** and only ever more braking from here on *****
    request = self.early_brake.update(lead, v_ego, request)
    a_guard = self.stop_guard.update(leads, v_ego)
    if a_guard is not None and a_guard < request:
      request, self.mpc.source = a_guard, LongitudinalPlanSource.lead0
    a_plan = self.plan_brake.update(model, leads, v_ego, request)
    if a_plan < request:
      request, self.mpc.source = a_plan, LongitudinalPlanSource.e2e
    # but for the last few mph of a stop. The MPC goes on from the request before that: started from the eased one, it would ask for more and less in turns
    self.a_mpc_start = float(np.clip(request, ACCEL_MIN, ACCEL_MAX))
    if not force_decel:
      request = self.soft_stop.update(leads, v_ego, CS.aEgo, CS.standstill, request, self.plan_brake.left)

    # Save starting point for next iteration
    a_prev = self.output_a_target
    self.reset_helpers(only_bad=True)
    if not np.isfinite(self.a_mpc_start):
      self.a_mpc_start = min(self.last_request, float(a_prev))
    if not np.isfinite(request):
      request = self.a_mpc_start
    self.output_a_target = float(np.clip(request, ACCEL_MIN, ACCEL_MAX))
    self.v_desired_filter.x = self.v_desired_filter.x + self.dt * (self.output_a_target + a_prev) / 2.0

  def is_valid(self, sm):
    return super().is_valid(sm) and sum(self.bad_frames) < BAD_FRAMES
