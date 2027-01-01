import json
import pytest

from openpilot.system.hardware.fan_controller import FanConfig, TiciFanController

class TestFanController:
  def test_even_ramp_while_driving(self):
    controller = TiciFanController(FanConfig())
    temps = [t / 10 for t in range(300, 1101)]
    out = [controller.update(t, True, True) for t in temps]
    assert out[0] == 30 and out[-1] == 60
    assert all(0 <= b - a <= 1 for a, b in zip(out, out[1:], strict=False))
    # the speed follows the temperature alone: no memory, so cooling down gives the same numbers
    assert [controller.update(t, True, True) for t in reversed(temps)] == out[::-1]

  @pytest.mark.parametrize("temp, expected", [(40, 30), (70, 30), (76, 45), (82, 60), (100, 60)])
  def test_ramp_points(self, temp, expected):
    assert TiciFanController(FanConfig()).update(temp, True, True) == expected

  def test_never_asks_for_more_than_the_pwm_limit(self):
    for config in (FanConfig(), FanConfig(on_off=True), FanConfig(ramp_lo_c=50.0, ramp_hi_c=55.0)):
      controller = TiciFanController(config)
      assert max(controller.update(t, i, o) for t in range(131) for i in (True, False) for o in (True, False)) <= 60

  def test_cools_harder_until_it_may_start(self):
    controller = TiciFanController(FanConfig())
    assert controller.update(50, True, False) == 30
    assert controller.update(72, True, False) == 60
    assert controller.update(72, True, True) == 35

  def test_offroad_limits(self):
    controller = TiciFanController(FanConfig())
    assert controller.update(100, False) == 30
    assert controller.update(60, False) == 0


class TestFanConfig:
  def test_defaults_do_not_scale(self):
    controller = TiciFanController(FanConfig())
    for demand in range(101):
      assert controller.shape(demand) == demand

  def test_max_percent_scales_the_command(self, mocker):
    mocker.patch("os.system", new=mocker.Mock())
    controller = TiciFanController(FanConfig(max_percent=30))
    assert controller.shape(100) == 30
    assert controller.shape(50) == 15
    assert controller.shape(0) == 0

    assert controller.update(100, True) == 18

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

  def test_ramp_can_be_moved(self):
    assert TiciFanController(FanConfig(ramp_lo_c=75.0, ramp_hi_c=87.0)).update(81, True, True) == 45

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

  @pytest.mark.parametrize("lo, hi", [(90.0, 50.0), (80.0, 82.0), (70.0, 95.0)])
  def test_validate_rejects_unusable_ramp(self, tmp_path, lo, hi):
    path = tmp_path / "fan_config.json"
    path.write_text(json.dumps({"ramp_lo_c": lo, "ramp_hi_c": hi}))
    config = FanConfig.load(str(path))
    assert (config.ramp_lo_c, config.ramp_hi_c) == (70.0, 82.0)

  @pytest.mark.parametrize("content", ['[1, 2]', '{"max_percent": "loud"}', '{"on_off": "true"}', '{"on_off": true, "on_c": "hot"}',
                                       '{"ramp_lo_c": null}', '{"ramp_lo_c": NaN}', '{"ramp_hi_c": Infinity}', '{"ramp_hi_c": [100]}'])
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
    path.write_text('{"ramp_lo_c": "75"}')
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
