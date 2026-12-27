"""comma's longitudinal MPC, the same solver, told about the gaps in gaps.py.

process_lead and update are comma's with the lines marked `ours` added. tests/test_commas_code.py notices when comma changes them.
"""
import numpy as np
from openpilot.cereal import log
from opendbc.car.interfaces import ACCEL_MIN, ACCEL_MAX
from openpilot.astralpilot.driving import gaps
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib import long_mpc
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import T_IDXS, get_stopped_equivalence_factor
from openpilot.selfdrive.controls.radard import _LEAD_ACCEL_TAU
from openpilot.selfdrive.modeld.constants import ModelConstants

CRAWL_RATE_UP = 1.0  # m per s, how fast gaps.get_crawl_trim may come and go
CRAWL_RATE_DOWN = 4.0
PATIENCE_RATE_UP = 8.0  # m per s, the same for gaps.get_patience
PATIENCE_RATE_DOWN = 36.0


class LongitudinalMpc(long_mpc.LongitudinalMpc):
  solution_status = 0  # reset() wants it before comma's __init__ has set it
  failed = False

  def reset(self):
    self.failed = self.solution_status != 0  # run() starts over after a failed solve: the zeros there are now are no plan
    self.patience = 0.0
    self.crawl = 0.0
    super().reset()

  def run(self):
    self.failed = False
    super().run()

  def set_weights(self, prev_accel_constraint=True, personality=log.LongitudinalPersonality.standard, v_rel=0.0, gap=None, v_ego=0.0):
    room = gap - gaps.get_target_gap(personality, v_ego) if gap is not None else 0.0  # ours
    jerk_factor = long_mpc.get_jerk_factor(personality) * gaps.get_pull_away_factor(personality, v_rel, room)  # ours: the second factor
    a_change_cost = long_mpc.A_CHANGE_COST if prev_accel_constraint else 0
    cost_weights = [long_mpc.X_EGO_OBSTACLE_COST, long_mpc.X_EGO_COST, long_mpc.V_EGO_COST, long_mpc.A_EGO_COST,
                    jerk_factor * a_change_cost, jerk_factor * long_mpc.J_EGO_COST]
    self.set_cost_weights(cost_weights, [long_mpc.LIMIT_COST, long_mpc.LIMIT_COST, long_mpc.LIMIT_COST, long_mpc.DANGER_ZONE_COST])

  def process_lead(self, model_lead, radar_lead, personality=log.LongitudinalPersonality.standard):
    v_ego = self.x0[1]
    if radar_lead is not None and radar_lead.present:
      x_lead = radar_lead.dRel
      v_lead = radar_lead.vLead
      a_lead = radar_lead.aLeadK
      a_lead_tau = radar_lead.aLeadTau
      model_prob = radar_lead.modelProb
    else:
      # Fake a fast lead car, so mpc can keep running in the same mode
      x_lead = 50.0
      v_lead = v_ego + 10.0
      a_lead = 0.0
      a_lead_tau = _LEAD_ACCEL_TAU
      model_prob = 0.0

    # MPC will not converge if immediate crash is expected
    # Clip lead distance to what is still possible to brake for
    min_x_lead = long_mpc.MIN_X_LEAD_FACTOR * (v_ego + v_lead) * (v_ego - v_lead) / (-ACCEL_MIN * 2)
    x_lead = np.clip(x_lead, min_x_lead, 1e8)
    v_lead = np.clip(v_lead, 0.0, 1e8)
    a_lead = np.clip(a_lead, -10., 5.)

    # radar only lead traj estimate
    a_radar = a_lead * np.exp(-a_lead_tau * (T_IDXS**2) / 2.)
    radar_xv = self.integrate_lead(x_lead, v_lead, a_radar)

    if model_lead is not None and model_prob > 0.5:
      a_model = np.interp(T_IDXS, ModelConstants.LEAD_T_IDXS, np.clip(model_lead.a, -10., long_mpc.CLIP_MODEL_LEAD_ACCEL))
      a_lead_traj = np.clip(a_model + (a_lead - a_model[0]) * long_mpc.RADAR_RESIDUAL_W, -10., np.maximum(a_radar, long_mpc.CLIP_MODEL_LEAD_ACCEL))
      a_lead_traj = a_lead_traj + gaps.get_lead_brake_extra(personality, a_lead_traj)  # ours
      lead_xv = self.integrate_lead(x_lead, v_lead, a_lead_traj)

      # smoothly fall back to the more pessimistic radar trajectory when radar requires hard braking
      x_obs_radar = radar_xv[0, 0] + get_stopped_equivalence_factor(radar_xv[0, 1], brake=max(-ACCEL_MIN, -a_lead))
      d_hi, d_lo = (long_mpc.STOP_DISTANCE + get_stopped_equivalence_factor(v_ego, brake=a) for a in long_mpc.LEAD_FALLBACK_RANGE)
      w = np.interp(x_obs_radar, [d_lo, d_hi + 0.5], [1.0, 0.0])

      x_obs_fused_comfort = lead_xv[:, 0] + get_stopped_equivalence_factor(lead_xv[:, 1])
      x_obs_radar_comfort = radar_xv[:, 0] + get_stopped_equivalence_factor(radar_xv[:, 1])
      pessimistic = np.where((x_obs_radar_comfort < x_obs_fused_comfort)[:, None], radar_xv, lead_xv)
      lead_xv = (1.0 - w) * lead_xv + w * pessimistic
      return lead_xv

    return radar_xv

  def get_extra_room(self, personality, radarstate):
    """m the obstacle may count as further away at every step: ours."""
    v_ego = self.x0[1]
    leads = [lead for lead in (radarstate.leadOne, radarstate.leadTwo) if lead is not None]
    crawl = gaps.get_crawl_trim(personality, [lead for lead in leads if lead.present], v_ego)
    self.crawl = float(np.clip(crawl, self.crawl - CRAWL_RATE_DOWN * self.dt, self.crawl + CRAWL_RATE_UP * self.dt))
    # the nearer of the two leads decides: a second car closer in effect gets no patience from the first
    patience = min([gaps.get_patience(personality, lead, v_ego) for lead in leads if lead.present] + [gaps.PATIENCE_MAX]) if radarstate.leadOne.present else 0.0
    self.patience = float(np.clip(patience, self.patience - PATIENCE_RATE_DOWN * self.dt, self.patience + PATIENCE_RATE_UP * self.dt))
    return gaps.get_distance_trim(personality, v_ego) + self.crawl + self.patience

  def update(self, modelV2, radarstate, personality=log.LongitudinalPersonality.standard):
    t_follow = gaps.get_t_follow(personality, self.x0[1])  # ours: by speed

    lead_xv_0 = self.process_lead(modelV2.leadsV3[0] if modelV2 is not None else None, radarstate.leadOne, personality)
    lead_xv_1 = self.process_lead(modelV2.leadsV3[1] if modelV2 is not None else None, radarstate.leadTwo, personality)

    # To estimate a safe distance from a moving lead, we calculate how much stopping
    # distance that lead needs as a minimum. We can add that to the current distance
    # and then treat that as a stopped car/obstacle at this new distance.
    lead_0_obstacle = lead_xv_0[:, 0] + get_stopped_equivalence_factor(lead_xv_0[:, 1])
    lead_1_obstacle = lead_xv_1[:, 0] + get_stopped_equivalence_factor(lead_xv_1[:, 1])
    # ours: the predicted speed of the lead that decides at each step says how much of the time gap goes behind stopped traffic
    near_stop = gaps.get_stopped_lead_factor(np.where(lead_0_obstacle <= lead_1_obstacle, lead_xv_0[:, 1], lead_xv_1[:, 1]))

    x_obstacles = np.column_stack([lead_0_obstacle, lead_1_obstacle])
    self.source = long_mpc.MPC_SOURCES[np.argmin(x_obstacles[0])]

    self.yref[:, :] = 0.0
    for i in range(long_mpc.N):
      self.solver.set(i, "yref", self.yref[i])
    self.solver.set(long_mpc.N, "yref", self.yref[long_mpc.N][:long_mpc.COST_E_DIM])

    self.params[:, 0] = ACCEL_MIN
    self.params[:, 1] = ACCEL_MAX
    self.params[:, 2] = np.min(x_obstacles, axis=1) + self.get_extra_room(personality, radarstate)  # ours: the second part
    self.params[:, 3] = np.copy(self.a_prev)
    self.params[:, 4] = t_follow + (min(gaps.STOPPED_T_FOLLOW, t_follow) - t_follow) * near_stop  # ours: the second part
    self.params[:, 5] = long_mpc.LEAD_DANGER_FACTOR

    self.run()
    if np.any(lead_xv_0[long_mpc.FCW_IDXS, 0] - self.x_sol[long_mpc.FCW_IDXS, 0] < long_mpc.CRASH_DISTANCE) and radarstate.leadOne.modelProb > 0.9:
      self.crash_cnt += 1
    else:
      self.crash_cnt = 0
