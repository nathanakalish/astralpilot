"""A light pull to the middle of the lane.

The model steers a path of its own and hardly minds where in the lane that is: what it asks for damps a drift, but barely answers an offset. Hands-off, this car
wandered 20 cm (standard deviation) on straights and ran 27 cm to the inside of curves (one time in ten 60 cm), which is a tire about on the line. The car does
make what the model asks for, so there is nothing to tune in the steering controller.

So this adds a small curvature toward the middle of the two lane lines: K times the offset the car would have LOOKAHEAD_T from now at its present drift. That is
far below what a bend takes, it is slow to come and go, and it is only there with both lines seen well, one lane's width, no lane change or blinker, and the
driver's hands off the wheel.

And whatever the lane's width, even with the other line gone, the car is pushed off a line that comes closer to its middle than EDGE. On a wide on-ramp, which
has no middle to aim for, its tires would ride the inside line.

On top of that it calms the car at speed. The model answers to a picture, and the wheel takes its time: half a second goes by until something is done about a
drift, and what has been asked for meanwhile is asked for again. So the car weaves, a little too far one way and then the other. But what the wheel does already
is known at once, by its angle. DAMPING times that, less what the road's own bend takes, comes off the request.

LaneCentering switches all of it. Without it the model alone picks the car's place in the lane, as comma has it.
"""
import numpy as np

from openpilot.cereal import log
from openpilot.common.realtime import DT_MDL

FAST_BP = [13.0, 18.0]  # m/s: over these the pull changes to the one for the highway, and the damping comes in
K = [0.25, 0.35]  # m/s^2 per m
LOOKAHEAD_T = [2.5, 2.0]  # s. In town less takes the damping of a drift with it, faster too much of it makes the car weave
MAX_LAT_ACCEL = 0.35  # m/s^2
MAX_LAT_JERK = 0.4  # m/s^3
FILTER_RC = 0.3  # s
FIT_T = 1.5  # s of lane line ahead that the drift is read from
PROB_BP = [0.5, 0.7]  # lower of the two lines' probabilities: none, all
SPEED_BP = [9.0, 13.0]  # m/s: none, all
WIDTH = [2.2, 4.3]  # m, lanes outside this have no middle to aim for
WIDTH_RC = 4.0  # s
WIDTH_CHANGE_BP = [0.1, 0.3]  # m off the lane's recent width: all, none. An exit or a merge pulls one line away
ENABLE_RC = 0.7  # s, the strength's own fade in and out
# Hands on, blinker or lane change: stay out until it has been over this long. The driver's torque flickers around the threshold for hands on while they hold
# the car over, as around somebody at the roadside
WAIT_T = 0.8  # s

# The drift read from the lines' heading is quick but off by a little: the camera rides ahead of the rear axle, so in a bend the car points out of the turn it
# is making (0.05-0.12 m/s, enough to cancel the pull), and any yaw left in the calibration does the same. How the offset really moves tells, slowly, how much.
DRIFT_BIAS_RC = 1.0  # s
MAX_DRIFT_BIAS = 0.4  # m/s
MAX_OFFSET_STEP = 0.2  # m per frame: more is a different line, not a movement

DAMPING = 0.4  # m/s^2 per m/s^2
MAX_DAMPING = 0.3  # m/s^2
BEND_RC = 0.5  # s: the bend read from the lines trembles
STEADY_RC = 4.0  # s: what lasts longer is no weaving, but the bend seen wrong, or wind
SHARP_BP = [2.0, 3.0]  # m/s^2: in a sharp bend it would let the car run wide. All, none

# Keeping off one line. The car is 1.8 m wide, so 0.9 m from its middle is a tire on the line
EDGE = 1.2  # m, from the middle of the car
EDGE_K = 0.3  # m/s^2 per m closer than that
EDGE_LOOKAHEAD_T = 1.5  # s. Longer, or a stronger push, overshoots
EDGE_MAX_LAT_ACCEL = 0.35  # m/s^2
EDGE_MIN = 0.3  # m. Closer, or past the middle of the car, it is not the line of that side
EDGE_PROB_BP = [0.6, 0.8]  # that line's probability: none, all

MAX_TOTAL_LAT_ACCEL = 0.5  # m/s^2, both together


def get_line(line, v_ego: float) -> tuple[float, float, float]:
  """How far right of the car the line is in m, the car's drift to the right against it in m/s, and the line's bend to the right in 1/m"""
  x, y = np.asarray(line.x, dtype=float), np.asarray(line.y, dtype=float)
  near = x <= max(FIT_T * v_ego, 15.0)
  # offset, heading and the lane's own bend: a parabola, so the bend is not taken for a drift
  bend, slope, offset = np.polyfit(x[near], y[near], 2)
  return float(offset), float(-slope * v_ego), float(2 * bend)


class Drift:
  """A drift read from a heading, less its slow bias against how the offset really moves"""
  def __init__(self):
    self.last_offset: float | None = None
    self.bias = 0.0

  def update(self, offset: float, drift: float, dt: float) -> float:
    if self.last_offset is not None and abs(offset - self.last_offset) < MAX_OFFSET_STEP:
      moved = (self.last_offset - offset) / dt
      self.bias += (drift - moved - self.bias) * dt / (DRIFT_BIAS_RC + dt)
      self.bias = float(np.clip(self.bias, -MAX_DRIFT_BIAS, MAX_DRIFT_BIAS))
    self.last_offset = offset
    return drift - self.bias


class LaneCenter:
  def __init__(self, dt=DT_MDL):
    self.dt = dt
    self.reset()

  def reset(self) -> None:
    self.curvature = 0.0
    self.error = 0.0
    self.k = K[0]
    self.strength = 0.0
    self.width: float | None = None
    self.edge_error = 0.0
    self.lat_accel = 0.0
    self.wait = WAIT_T
    self.drift = Drift()
    self.line_drifts = (Drift(), Drift())
    self.bend = 0.0  # m/s^2
    self.steady = 0.0  # m/s^2
    self.damping_strength = 0.0
    self.damping = 0.0  # m/s^2

  def follow(self, sm, steering: bool, curvature: float) -> float:
    """What controlsd adds to the curvature the model asks for, 1/m. steering: openpilot does, in this step. curvature: what the wheel does now"""
    if not steering:
      self.reset()
    elif sm.updated['modelV2']:
      CS, model = sm['carState'], sm['modelV2']
      self.update(model, CS.vEgo, sm['astralpilotState'].laneCentering and not CS.steeringPressed and not (CS.leftBlinker or CS.rightBlinker) and
                  model.meta.laneChangeState == log.LaneChangeState.off, curvature)
    return self.curvature

  def get_edge_error(self, lines, probs) -> float:
    """How far, in m, a line is inside EDGE, EDGE_LOOKAHEAD_T from now. Positive: move right, off the left line."""
    error = 0.0
    for (offset, drift, _), prob, tracker, side in zip(lines, probs, self.line_drifts, (-1.0, 1.0), strict=True):
      distance = side * (offset - EDGE_LOOKAHEAD_T * tracker.update(offset, drift, self.dt))
      if side * offset > EDGE_MIN:
        error -= side * max(EDGE - distance, 0.0) * float(np.interp(prob, EDGE_PROB_BP, [0.0, 1.0]))
    return error

  def get_damping(self, bend: float, turning: float) -> float:
    """Against what the wheel does beyond the bend, all in m/s^2. What stays the same for some time isn't meant"""
    if self.damping_strength < 0.02:  # it wasn't in use. What the wheel does now may still be the end of a lane change
      self.bend, self.steady = bend, 0.0
    self.bend += (bend - self.bend) * self.dt / (BEND_RC + self.dt)
    self.steady += (turning - self.bend - self.steady) * self.dt / (STEADY_RC + self.dt)
    damping = np.clip(-DAMPING * (turning - self.bend - self.steady), -MAX_DAMPING, MAX_DAMPING)
    return float(damping * np.interp(abs(self.bend), SHARP_BP, [1.0, 0.0]))

  def update(self, model, v_ego: float, allowed: bool, curvature: float) -> float:
    """Once per model frame"""
    want, error, edge, damp = 0.0, 0.0, 0.0, 0.0
    self.wait = max(self.wait - self.dt, 0.0) if allowed else WAIT_T
    allowed = allowed and self.wait <= 0.0

    seen = len(model.laneLines) >= 4 and len(model.laneLines[1].x) > 5 and v_ego > SPEED_BP[0]
    if seen:
      left, right = model.laneLines[1], model.laneLines[2]
      probs = (model.laneLineProbs[1], model.laneLineProbs[2])
      lines = (get_line(left, v_ego), get_line(right, v_ego))
      width = float(right.y[0] - left.y[0])
      seen = bool(np.isfinite([*lines[0], *lines[1], *probs, width, curvature]).all())

    if seen:
      speed_weight = float(np.interp(v_ego, SPEED_BP, [0.0, 1.0]))
      self.k = float(np.interp(v_ego, FAST_BP, K))
      offset, drift = (lines[0][0] + lines[1][0]) / 2, (lines[0][1] + lines[1][1]) / 2
      self.width = width if self.width is None else self.width + (width - self.width) * self.dt / (WIDTH_RC + self.dt)
      drift = self.drift.update(offset, drift, self.dt)
      edge_error = self.get_edge_error(lines, probs)  # every frame, for its drift
      damping = self.get_damping((lines[0][2] + lines[1][2]) / 2 * v_ego**2, curvature * v_ego**2)
      if allowed:
        edge = edge_error * speed_weight
        if WIDTH[0] < width < WIDTH[1]:
          error = offset - float(np.interp(v_ego, FAST_BP, LOOKAHEAD_T)) * drift
          clear = np.interp(min(probs), PROB_BP, [0.0, 1.0]) * np.interp(abs(width - self.width), WIDTH_CHANGE_BP, [1.0, 0.0])
          want, damp = clear * speed_weight, clear * np.interp(v_ego, FAST_BP, [0.0, 1.0])
          self.damping = damping
    else:
      self.width = None
      self.drift.last_offset = None
      self.line_drifts = (Drift(), Drift())

    if want > 0.0:
      self.error += (error - self.error) * self.dt / (FILTER_RC + self.dt)
    self.strength += (float(want) - self.strength) * self.dt / (ENABLE_RC + self.dt)
    self.damping_strength += (float(damp) - self.damping_strength) * self.dt / (ENABLE_RC + self.dt)
    self.edge_error += (edge - self.edge_error) * self.dt / (FILTER_RC + self.dt)
    target = float(np.clip(self.k * self.error, -MAX_LAT_ACCEL, MAX_LAT_ACCEL)) * self.strength
    target += float(np.clip(EDGE_K * self.edge_error, -EDGE_MAX_LAT_ACCEL, EDGE_MAX_LAT_ACCEL))
    target = float(np.clip(target, -MAX_TOTAL_LAT_ACCEL, MAX_TOTAL_LAT_ACCEL))
    self.lat_accel = float(np.clip(target, self.lat_accel - MAX_LAT_JERK * self.dt, self.lat_accel + MAX_LAT_JERK * self.dt))
    self.curvature = (self.lat_accel + self.damping * self.damping_strength) / max(5.0, v_ego)**2
    return self.curvature
