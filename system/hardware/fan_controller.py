#!/usr/bin/env python3
import json
import math
import os
import numpy as np
from abc import ABC, abstractmethod
from dataclasses import dataclass, fields

from openpilot.common.swaglog import cloudlog

# Tuning for a non-stock fan lives in a plain JSON file instead of the source, so it can be
# changed on a prebuilt install without a rebuild. A missing or empty file gives stock behaviour.
FAN_CONFIG_PATH = os.getenv("FAN_CONFIG_PATH", "/data/fan_config.json")

# Percent of the panda's rpm scale. MAX_DEMAND goes with the 60% PWM limit in the panda firmware (fan_max_pwm
# in board/boards/dos.h): asking for more would not make the fan any faster.
MIN_DEMAND = 30
MAX_DEMAND = 60


@dataclass
class FanConfig:
  # while driving, the fan runs at MIN_DEMAND up to ramp_lo_c and then rises evenly to MAX_DEMAND at ramp_hi_c
  ramp_lo_c: float = 70.0
  ramp_hi_c: float = 82.0

  # output shaping, applied to the demand before it goes to the panda
  min_percent: int = 0              # floor whenever the fan is asked to run at all
  max_percent: int = 100            # ceiling, see note below
  force_percent: int | None = None  # bypass the controller entirely, for bring-up only

  # For a fan that no longer follows its speed signal and races at full speed whenever it has power.
  # Asking for 0 still works, because the panda then cuts the fan's power, so hold the temperature by
  # switching: off until on_c, then on until off_c. A lower off_c does not make it quieter: at full
  # speed the last few degrees take the longest.
  on_off: bool = False
  on_c: float = 75.0                # up to 85 is used while driving, see update() for when it is not
  off_c: float = 68.0

  # below this the fan counts as stalled, 0 disables the fanMalfunction alert
  min_rpm: int = 500

  # max_percent is the knob that matters for an aftermarket fan. The panda firmware shipped with
  # this build treats set_fan_power() as a target RPM request (target = 6500 * percent / 100 on a
  # dos) and closes the loop on the tachometer. For a fan that cannot reach the 3900 RPM of MAX_DEMAND
  # the firmware's integrator saturates at its PWM limit and the fan just stays there. Setting
  # max_percent to 100 * fan_max_rpm / 3900 restores proportional control when min_percent is 0,
  # fan_calibrate.py works it out for the rest.
  # On the newer pure-PWM firmware set_fan_power() is the duty cycle directly and max_percent simply
  # caps it. See docs/fan-mod-tici.md.

  @staticmethod
  def load(path: str = FAN_CONFIG_PATH) -> "FanConfig":
    config = FanConfig()

    try:
      with open(path) as f:
        raw = json.load(f)
    except FileNotFoundError:
      return config
    except Exception:
      cloudlog.exception(f"fan: could not read {path}, falling back to stock tuning")
      return config

    # this file is edited by hand, and a bad value must not take hardwared down with it
    try:
      known = {f.name for f in fields(config)}
      for key, value in raw.items():
        if key in known:
          setattr(config, key, value)
        else:
          cloudlog.warning(f"fan: ignoring unknown config key {key!r}")

      config.validate()
    except Exception:
      cloudlog.exception(f"fan: bad value in {path}, falling back to stock tuning")
      return FanConfig()

    return config

  def validate(self) -> None:
    for key in ("ramp_lo_c", "ramp_hi_c", "on_c", "off_c"):
      value = float(getattr(self, key))
      if not math.isfinite(value):
        raise ValueError(f"{key} must be a number, not {value}")
      setattr(self, key, value)

    self.min_percent = int(np.clip(self.min_percent, 0, 100))
    self.max_percent = int(np.clip(self.max_percent, 0, 100))
    if self.max_percent < self.min_percent:
      cloudlog.warning(f"fan: max_percent {self.max_percent} below min_percent {self.min_percent}, raising it")
      self.max_percent = self.min_percent

    if self.force_percent is not None:
      self.force_percent = int(np.clip(self.force_percent, 0, 100))

    self.min_rpm = max(0, int(self.min_rpm))

    # less than 5C apart is a step rather than a ramp, and above 88C leaves too little room before the 96C overheat limit
    if not (self.ramp_lo_c + 5.0 <= self.ramp_hi_c <= 88.0):
      cloudlog.warning(f"fan: ramp {self.ramp_lo_c} to {self.ramp_hi_c} not usable, using 70 to 82")
      self.ramp_lo_c, self.ramp_hi_c = 70.0, 82.0

    if not isinstance(self.on_off, bool):
      raise ValueError(f"on_off must be true or false, not {self.on_off!r}")

    # the 5C gap keeps the fan from switching every few seconds, the ceiling keeps it from coming on too late
    if not (self.off_c + 5.0 <= self.on_c <= 85.0):
      cloudlog.warning(f"fan: on_c {self.on_c} / off_c {self.off_c} not usable, using 75 / 68")
      self.on_c, self.off_c = 75.0, 68.0


class BaseFanController(ABC):
  @abstractmethod
  def update(self, cur_temp: float, ignition: bool, onroad: bool = False) -> int:
    pass


class TiciFanController(BaseFanController):
  def __init__(self, config: FanConfig | None = None) -> None:
    super().__init__()
    self.config = FanConfig.load() if config is None else config
    cloudlog.info(f"Setting up TICI fan handler: {self.config}")

    self.fan_on = False

  def update(self, cur_temp: float, ignition: bool, onroad: bool = False) -> int:
    # A plain ramp instead of upstream's PI controller, whose integrator snaps to its 30% floor at 72C and
    # doubles the fan speed in one step.
    if ignition:
      lo, hi = self.config.ramp_lo_c, self.config.ramp_hi_c
      if not onroad:
        # hardwared refuses to go onroad above 75C, so be at full speed before that
        lo, hi = min(lo, 62.0), min(hi, 72.0)
      demand = int(np.interp(cur_temp, [lo, hi], [MIN_DEMAND, MAX_DEMAND]))
    else:
      demand = int(np.interp(cur_temp, [60.0, 72.0], [0, MIN_DEMAND]))

    if self.config.on_off and self.config.force_percent is None:
      # hardwared refuses to go onroad above 75C, so a higher on_c only counts once it is there, and a
      # parked device is kept clear of that limit. The gap to off_c stays intact either way.
      on_c = self.config.on_c if onroad else min(self.config.on_c, 75.0 if ignition else 72.0)
      off_c = min(self.config.off_c, on_c - 4.0)

      # 0 is what the thermal zones read when they are missing: cool rather than trust it
      if cur_temp >= on_c or cur_temp <= 0:
        self.fan_on = True
      elif cur_temp <= off_c:
        self.fan_on = False

      # 0 cuts the fan's power, so max_percent must not be able to round "on" down to it
      return max(1, self.shape(max(demand, MIN_DEMAND))) if self.fan_on else 0

    return self.shape(demand)

  def shape(self, demand: int) -> int:
    """Map the demand onto what this device's fan can actually deliver."""
    if self.config.force_percent is not None:
      return self.config.force_percent

    if demand <= 0:
      return 0

    span = self.config.max_percent - self.config.min_percent
    out = round(self.config.min_percent + (demand * span / 100))
    return int(np.clip(out, self.config.min_percent, self.config.max_percent))
