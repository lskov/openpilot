import json
import pytest

from openpilot.system.hardware.fan_controller import FanConfig, TiciFanController

ALL_CONTROLLERS = [TiciFanController]

def patched_controller(mocker, controller_class):
  mocker.patch("os.system", new=mocker.Mock())
  return controller_class()

class TestFanController:
  def wind_up(self, controller, ignition=True):
    for _ in range(1000):
      controller.update(100, ignition)

  def wind_down(self, controller, ignition=False):
    for _ in range(1000):
      controller.update(10, ignition)

  @pytest.mark.parametrize("controller_class", ALL_CONTROLLERS)
  def test_hot_onroad(self, mocker, controller_class):
    controller = patched_controller(mocker, controller_class)
    self.wind_up(controller)
    assert controller.update(100, True) >= 70

  @pytest.mark.parametrize("controller_class", ALL_CONTROLLERS)
  def test_offroad_limits(self, mocker, controller_class):
    controller = patched_controller(mocker, controller_class)
    self.wind_up(controller)
    assert controller.update(100, False) <= 30

  @pytest.mark.parametrize("controller_class", ALL_CONTROLLERS)
  def test_no_fan_wear(self, mocker, controller_class):
    controller = patched_controller(mocker, controller_class)
    self.wind_down(controller)
    assert controller.update(10, False) == 0

  @pytest.mark.parametrize("controller_class", ALL_CONTROLLERS)
  def test_limited(self, mocker, controller_class):
    controller = patched_controller(mocker, controller_class)
    self.wind_up(controller, True)
    assert controller.update(100, True) == 100

  @pytest.mark.parametrize("controller_class", ALL_CONTROLLERS)
  def test_windup_speed(self, mocker, controller_class):
    controller = patched_controller(mocker, controller_class)
    self.wind_down(controller, True)
    for _ in range(10):
      controller.update(90, True)
    assert controller.update(90, True) >= 60


class TestFanConfig:
  def test_defaults_match_stock(self, mocker):
    controller = patched_controller(mocker, TiciFanController)
    for demand in range(101):
      assert controller.shape(demand) == demand

  def test_max_percent_scales_the_command(self, mocker):
    mocker.patch("os.system", new=mocker.Mock())
    controller = TiciFanController(FanConfig(max_percent=30))
    assert controller.shape(100) == 30
    assert controller.shape(50) == 15
    assert controller.shape(0) == 0

    # a fan that tops out at 2000 RPM can never reach the 6600 RPM the firmware asks for at 100%
    for _ in range(1000):
      controller.update(100, True)
    assert controller.update(100, True) == 30

  def test_min_percent_is_a_floor_only_while_running(self, mocker):
    mocker.patch("os.system", new=mocker.Mock())
    controller = TiciFanController(FanConfig(min_percent=25, max_percent=60))
    assert controller.shape(0) == 0
    assert controller.shape(1) == 25
    assert controller.shape(100) == 60

  def test_force_percent_overrides_everything(self, mocker):
    mocker.patch("os.system", new=mocker.Mock())
    controller = TiciFanController(FanConfig(force_percent=67))
    assert controller.shape(0) == 67
    assert controller.update(10, False) == 67
    assert controller.update(100, True) == 67

  def test_setpoint_changes_when_the_fan_spins_up(self, mocker):
    mocker.patch("os.system", new=mocker.Mock())
    cool = TiciFanController(FanConfig(setpoint_c=85.0, ff_lo_c=70.0, ff_hi_c=110.0))
    stock = TiciFanController(FanConfig())
    for _ in range(100):
      cool_out = cool.update(78, True)
      stock_out = stock.update(78, True)
    assert cool_out < stock_out

  def test_load_missing_file_is_stock(self, tmp_path):
    assert FanConfig.load(str(tmp_path / "nope.json")) == FanConfig()

  def test_load_ignores_unknown_keys(self, tmp_path):
    path = tmp_path / "fan_config.json"
    path.write_text(json.dumps({"max_percent": 40, "nonsense": True}))
    assert FanConfig.load(str(path)) == FanConfig(max_percent=40)

  def test_load_bad_json_is_stock(self, tmp_path):
    path = tmp_path / "fan_config.json"
    path.write_text("{ not json")
    assert FanConfig.load(str(path)) == FanConfig()

  def test_validate_clamps_out_of_range_values(self, tmp_path):
    path = tmp_path / "fan_config.json"
    path.write_text(json.dumps({"min_percent": 80, "max_percent": 20, "force_percent": 250, "min_rpm": -1}))
    config = FanConfig.load(str(path))
    assert config.min_percent == 80
    assert config.max_percent == 80
    assert config.force_percent == 100
    assert config.min_rpm == 0

  def test_validate_rejects_inverted_feedforward_ramp(self, tmp_path):
    path = tmp_path / "fan_config.json"
    path.write_text(json.dumps({"ff_lo_c": 90.0, "ff_hi_c": 50.0}))
    config = FanConfig.load(str(path))
    assert (config.ff_lo_c, config.ff_hi_c) == (60.0, 100.0)

  @pytest.mark.parametrize("content", ['[1, 2]', '{"max_percent": "loud"}', '{"on_off": "true"}', '{"on_off": true, "on_c": "hot"}',
                                       '{"setpoint_c": null}', '{"setpoint_c": NaN}', '{"ff_lo_c": Infinity}', '{"ff_hi_c": [100]}'])
  def test_load_bad_value_is_stock(self, tmp_path, content):
    path = tmp_path / "fan_config.json"
    path.write_text(content)
    assert FanConfig.load(str(path)) == FanConfig()


class TestOnOff:
  def test_off_by_default(self):
    assert TiciFanController(FanConfig()).update(40, True) == 30

  @pytest.mark.parametrize("ignition, on_c", [(True, 75.0), (False, 72.0)])
  def test_switches_with_hysteresis(self, ignition, on_c):
    controller = TiciFanController(FanConfig(on_off=True))
    assert controller.update(40, ignition) == 0
    assert controller.update(on_c - 0.1, ignition) == 0
    assert controller.update(on_c, ignition) >= 30
    assert controller.update(68.1, ignition) >= 30
    assert controller.update(68, ignition) == 0
    assert controller.update(on_c - 0.1, ignition) == 0

  def test_hot_start_and_ignition_edge(self):
    controller = TiciFanController(FanConfig(on_off=True))
    assert controller.update(74, False) >= 30
    assert controller.update(70, True) >= 30
    assert controller.update(70, False) >= 30

  def test_runs_when_temperatures_are_missing(self):
    assert TiciFanController(FanConfig(on_off=True)).update(0, True) >= 30

  def test_force_percent_still_wins(self):
    assert TiciFanController(FanConfig(on_off=True, force_percent=0)).update(95, True) == 0

  @pytest.mark.parametrize("on_c, off_c", [(86.0, 60.0), (65.0, 62.0), (60.0, 72.0)])
  def test_unusable_thresholds_fall_back(self, tmp_path, on_c, off_c):
    path = tmp_path / "fan_config.json"
    path.write_text(json.dumps({"on_off": True, "on_c": on_c, "off_c": off_c}))
    config = FanConfig.load(str(path))
    assert (config.on_off, config.on_c, config.off_c) == (True, 75.0, 68.0)

  def test_no_rapid_switching_when_parked(self):
    controller = TiciFanController(FanConfig(on_off=True, on_c=75.0, off_c=70.0))
    assert controller.update(72, False) >= 30
    assert controller.update(69, False) >= 30
    assert controller.update(68, False) == 0

  @pytest.mark.parametrize("ignition", [True, False])
  @pytest.mark.parametrize("max_percent", [0, 1, 30])
  def test_max_percent_cannot_keep_it_off(self, max_percent, ignition):
    controller = TiciFanController(FanConfig(on_off=True, max_percent=max_percent))
    assert controller.update(80, ignition) > 0

  def test_quoted_number_is_accepted(self, tmp_path):
    path = tmp_path / "fan_config.json"
    path.write_text('{"setpoint_c": "80"}')
    assert TiciFanController(FanConfig.load(str(path))).update(50, True) == 30

  def test_high_threshold_only_counts_while_driving(self):
    controller = TiciFanController(FanConfig(on_off=True, on_c=85.0, off_c=78.0))
    assert controller.update(84.9, True, True) == 0
    assert controller.update(85, True, True) >= 30
    assert controller.update(78, True, True) == 0
    # ignition on but not started yet: above 75C hardwared would never let it start
    assert controller.update(75, True, False) >= 30
    assert controller.update(71, True, False) == 0
    # parked after a hot drive
    assert controller.update(80, True, True) == 0
    assert controller.update(80, False, False) >= 30
    assert controller.update(68.1, False, False) >= 30
    assert controller.update(68, False, False) == 0
