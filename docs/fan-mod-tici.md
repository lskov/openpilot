# Running a non-stock fan on a comma three (tici)

## The short version

The panda firmware this build ships does not command PWM duty, it commands a **target RPM**.
`set_fan_power(67)` does not mean "run at 67% duty", it means "spin at 67% of 6600 rpm", which is
4422 rpm. Whether that is a problem depends entirely on the fan you fitted, so measure before you
tune. The controller asks for 60% at most, so a fan that reaches about 3900 rpm needs no configuration
at all. A fan that tops out well below it can never reach the target, the firmware's
integrator winds up to its duty limit and stays there, and the fan is left with two states, off and flat
out, with the temperature controller having no authority in between.

Upstream removed the ambiguity in commaai/panda `a2064b8`, "Change fan to use pure pwm", on
13 September 2025. The panda firmware in this build predates it: `panda/python/__init__.py` here
matches sunnyhaibin/panda `0e7a3fd` from 9 August 2025. Note that **sunnypilot master already carries
the change**, because it pins a newer panda, so this is a backport rather than an unsolved problem.

There are two ways to deal with it. The software route needs no firmware work and is described first.
The firmware route removes the whole class of problem and is described after it.

### What this device actually measured

A sweep of the modded comma three this document was written for, at 10% steps:

| command | rpm | applied duty |
|--------:|----:|-------------:|
| 10% | 665 | 21% |
| 30% | 1949 | 35% |
| 50% | 3246 | 52% |
| 70% | 4529 | 69% |
| 100% | 6498 | 87% |

Two things to read off it. The rpm is almost exactly `6500 * command / 100` at every step, so the
closed loop is hitting its target across the full range and this fan is not speed-limited at all.
And the applied duty is *not* the command, it is whatever the loop needed, which is what identifies
the firmware as closed loop rather than pure PWM. Note that duty crosses the command line around
50-70%: a single-point probe there would misidentify the firmware, which is why `fan_calibrate.py`
decides from the whole sweep.

For this device the conclusion is that no config file is needed. Removing the hardcoded fan output
is the entire fix.

## How the fan is actually wired

The panda drives three lines to the fan connector. `GPIOD3` enables the fan and IR power rail, and it
is shared with the IR LEDs, which is why the firmware comments note that a fan controller reset does
not work while IR is on. `GPIOC8` is `TIM3_CH3`, a 25 kHz PWM output, which is the speed control line
a four-wire fan expects. `GPIOD2` is the tachometer input on `EXTI2`, counted on both edges, so the
firmware expects four edges per revolution. That matches the two-pulse-per-revolution convention every
standard PC fan uses, so a four-wire PC fan is electrically compatible and its tachometer should read
correctly.

With the firmware in this build, `fan_tick()` runs at 8 Hz and integrates the RPM error:

```c
float error = (fan_state.target_rpm - fan_rpm_fast) / ((float) current_board->fan_max_rpm);
fan_state.error_integral += 6.5f * error;
fan_state.power = CLAMP(fan_state.error_integral, 0U, current_board->fan_max_pwm);
```

`fan_max_rpm` is 6600 on a tres. Two things follow. A fan that cannot reach the target saturates the
integrator at the duty limit, and a fan with **no tachometer connected at all** reads zero rpm forever, which
saturates it just the same and additionally trips openpilot's `fanMalfunction` alert.

## Software route: calibrate the command range

The fan controller now reads its tuning from `/data/fan_config.json`. The file is optional and a
missing file gives the default curve described below. Because it is
plain JSON read at process start, it works on a prebuilt install with no rebuild.

Measure the fan first. Stop openpilot over ssh, since pandad holds the panda, then sweep it. This is
the same thing `tools/op.sh` does, and it survives until you start it again, unlike killing the tmux
session, which systemd brings straight back:

```bash
sudo systemctl stop comma
cd /data/openpilot && ./system/hardware/tici/fan_calibrate.py
sudo systemctl restart comma
```

Run it in the car. On a USB supply the fan is far weaker and the suggested config would leave the device
hot, so `--write` refuses without car power. A config with `max_percent` below 100 from before the 60%
limit was added has to be made again.

The script detects which firmware the panda is running, steps the command from 0 to 60%, records the
rpm and the duty the firmware actually applied at each step, and prints a suggested config. Re-run it
with `--write` to save that config. Reboot afterwards.

The keys it sets are these. `max_percent` is the important one: on the closed-loop firmware it should
be the fan's top speed in percent of the 3900 rpm the controller asks for at most, so a 2100 rpm fan wants
roughly 54, and the controller's 60% then becomes 32% of command, which is 2100 rpm of target. That
restores real proportional control. With a `min_percent` it has to be lower, and the script works it out. `min_percent` is the floor applied whenever the fan runs at all, for a fan that
will not start from rest at low duty. `min_rpm` is the threshold below which openpilot calls the fan
broken, and setting it to 0 disables the `fanMalfunction` alert for a fan with no tachometer wired.
`ramp_lo_c` and `ramp_hi_c` move the ramp described below, which is how you trade noise against cooling. `force_percent` pins the output to a fixed value and exists for
bring-up only, since it runs the fan offroad as well and wears it out.

A worked example for a fan measured at 2100 rpm that will not start below 20% command:

```json
{
  "min_percent": 20,
  "max_percent": 41,
  "min_rpm": 450
}
```

## The speed curve and the 60% limit

While driving the fan runs at 30% (1950 rpm) up to 70C and then rises evenly to 60% (3900 rpm) at 82C. With
the ignition on but openpilot not yet started it is at 60% from 72C, because hardwared refuses to start above 75C.
Upstream's controller holds 30% to 72C, then doubles the speed in one step because its integrator snaps to
the 30% floor, and only drops back near 60C.

The fan's PWM duty never goes above 60%. That limit sits in the panda firmware, `fan_max_pwm` in
`board/boards/dos.h` of lskov/panda, so it holds whatever openpilot asks for, `force_percent` included.
`MAX_DEMAND` in `fan_controller.py` matches it.

It costs cooling. 60% duty is about 3850 rpm in the car, where the old limit allowed 6500. From two logged
drives I estimate the device runs about 8C hotter once the fan is at its limit: around 84C in a 40C cabin
and 94C in a 50C one, where openpilot stops at 96C. Those come from a two-point fit, so a very hot cabin may
well reach the limit. In ordinary driving the even curve runs about 5C hotter than upstream's controller, and
if openpilot restarts while the device is above 75C it first has to cool down. To undo it, raise both numbers.

## Watching it work

`fan_calibrate.py` measures the fan with openpilot stopped. To see the whole thermal loop while it
runs, use `fan_watch.py`, which needs openpilot up because it subscribes to `deviceState` and
`peripheralState`:

```bash
./system/hardware/tici/fan_watch.py
```

It prints a line a second: current and peak `maxTempC`, the thermal status band, the percentage the
controller is asking for, the rpm the fan is delivering, the rpm that command implies, and the ratio
between the last two.

```
   temp    peak     status  desired     rpm  target  ratio
  77.5C   77.5C     yellow      34%    2210    2244    98%
  88.1C   88.1C     yellow      60%    3850    3960    97%
  91.0C   91.0C     yellow      60%    1900    3960    48%
```

Read the ratio first. Well under 100% means the fan is not delivering what it was told to, which is a
fan or firmware problem and the calibration sweep is where to look. Sitting near 100% while desired is
pinned at 60% and the temperature still climbs means the opposite: the fan is doing everything asked
of it and the limit is elsewhere, usually the airflow path or the heatsink contact rather than
anything in software.

For general CPU and memory context alongside it, `selfdrive/debug/live_cpu_and_temp.py` already
exists, and `selfdrive/debug/dump.py deviceState` prints the raw message.

## When the fan ignores its speed signal

A four-wire fan runs flat out when its PWM line is open. The closed loop then winds the duty down to
0% and the fan keeps racing, so in the logs `pandaStates.fanPower` reads 0 while
`peripheralState.fanSpeedRpm` stays far above the target. This device did exactly that on two of three
logged drives: 30% asked, 0% duty, 5000 to 8600 rpm. On the third it held 1950 rpm. Check the PWM wire
and its plugs first, that is the repair.

No speed setting helps a fan in that state, but asking for 0 still does, because the panda then cuts the
fan's power. `on_off` uses that to hold the temperature by switching instead:

```bash
echo '{"on_off": true}' > /data/fan_config.json && sudo systemctl restart comma
```

The fan stays off until `on_c` (75C) and then runs until `off_c` (68C). `on_c` can go up to 85, but that
only counts while driving: until the device is onroad it is capped at 75C, where hardwared would refuse to
start, and at 72C with the ignition off. `off_c` is lowered along with it, to at most 71C and 68C. If openpilot
restarts while the device is above 75C, it will not start again until it has cooled to 75C, which can take
about a minute. Above 75C the SoC has less room before it throttles, which shows up
as lag alerts, so go back to 75 if those appear.
The panda runs the fan by itself while openpilot is starting or stopped, so it still races until openpilot
is up. It is also still loud while it runs. A heat model fitted to those drives puts that at very roughly half the time
once the device is warm, and more in a warm cabin. That is an estimate, not a measurement. If hardwared
crashes while the fan is off, the fan stays off until a restart, so take a process alert seriously in this
mode. Remove the file once the wire is fixed.

## Firmware route: backport pure PWM

This route drops the 60% limit: the steps below remove `fan_max_pwm`. Keep a clamp to 60 in `fan_set_power()`
if you ever do this, and start from the panda commit this branch pins instead of `0e7a3fd`.

It would make the command mean duty cycle again, which is what upstream did. After it,
`set_fan_power()` writes the duty straight to `TIM3_CH3`, the tachometer is used for reporting only,
and the fan's own top speed stops mattering. `max_percent` then just caps duty and can stay at 100.

The panda sources are not in this repo, only the signed binaries under `panda/board/obj/`, so build
elsewhere and copy the output in. Apply the fan part of `a2064b8` on top of the panda commit this
build ships, `0e7a3fd`, rather than jumping to panda master. That commit touches only the fan driver
and the board fan configuration, it does not touch `board/health.h`, so the health and protocol packet
versions are unchanged and no openpilot-side change is needed to match.

```bash
git clone https://github.com/sunnyhaibin/panda.git && cd panda
git checkout 0e7a3fd
git remote add comma https://github.com/commaai/panda.git && git fetch comma
git cherry-pick -n a2064b8
docker build -t panda-fw .
docker run --rm -v "$PWD:/panda" -w /panda panda-fw \
  bash -c "git config --global --add safe.directory /panda && scons -j8"
```

One conflict is guaranteed and it is not in the fan driver. `a2064b8` drops `fan_max_rpm` and
`fan_max_pwm` from `struct board` and updates every board header that upstream still had at the time,
which no longer included the comma two. This commit predates the removal of the F4 boards, so
`board/boards/dos.h` is still here and still sets both fields. Replace them with `.has_fan = true,`
by hand or the build will not compile, even though nothing about the comma two matters to us.

The build is debug-signed with the key already in the repo at `board/crypto/certs/debug`, and that is
enough: pandad flashes whatever is in `panda/board/obj/`, and if the new firmware does not boot under
the release bootstub it falls back to flashing the development bootloader itself. Copy
`board/obj/panda_h7.bin.signed` and `board/obj/bootstub.panda_h7.bin` into `panda/board/obj/` in this
repo and reboot. pandad compares signatures, sees the mismatch and reflashes on the next start.

Re-run `fan_calibrate.py` afterwards. It will report pure PWM and suggest `max_percent: 100`.

## About this branch

`103-tici` is the experiment: sunnypilot's abandoned `sync-20251218-tici` (openpilot 0.10.3,
18 December 2025), made to run on AGNOS 12.8. `staging-tici` stays as it is and remains the
fallback, so nothing here is a one-way door.

The name is not cosmetic, it has to end in `-tici`. On a comma three the Software settings branch
picker lists only branches ending in `-tici`, and 0.10.3 goes further: `channel_type` is
`channel.endswith("-tici")`, and hardwared keeps a comma three permanently offroad with
"Unsupported branch detected" on anything else (system/hardware/hardwared.py:336-339). The same
commit was first pushed as `tici-103`, which would have built cleanly and never engaged.

Three things in the upstream branch would have stopped it on AGNOS 12.8, and all three are fixed here.
Its final commit removed the comma three launch route and hand-built a hybrid AGNOS from 15.1 and 12.8
boot-chain partitions that would have flashed unattended on first boot; both launch paths are pinned
back to 12.8. The UI build calls `msgfmt`, from gettext, which AGNOS added only in 15.x; the build now
falls back to a vendored copy of CPython's msgfmt.py when GNU msgfmt is absent. And two Python packages
that AGNOS 15.1 ships in the device venv are missing from 12.8, `jeepney` (the UI's Wi-Fi manager) and
`kaitaistruct` (ubloxd, now Python, for the comma three's u-blox receiver); both are vendored under
`third_party/` and linked from the repo root. Either package alone would have stopped everything,
because the manager pre-imports every process module at startup outside any try. QCOM_PRIORITY is now
exported on the comma three path too, so the UI can preempt the models on the GPU as upstream intends.

The AGNOS 12.8 to 15.1 image diff was audited package by package, and separately every module-level
import reachable from what the manager pre-imports was traced and resolved. Both found the same gaps
and nothing else. The other five packages 15.1 adds (mapbox-earcut, spidev2, ioctl-opt, ml-dtypes,
flaky) are never imported on a comma three, and the version bumps between the two images need no change.

What has not been proven is the runtime itself. The raylib UI has never been the main UI on this
device, since 0.10.1 ran the Qt one, and no one has run the 0.10.3 driving model on a comma three. It is
submodule based rather than flattened like the release branch, and carries no `prebuilt` marker, so
the first launch runs a full on-device build including the tinygrad models. Expect that to be long.

### Things never to do on this device

Some of these look like reasonable fixes for a problem on this branch and would make it much worse.

- Never let it take AGNOS 15.x. Its kernel no longer builds the comma three's device tree
  (agnos-kernel-sdm845 `b90695f`, "remove comma_tici.dts", 26 August 2025; present at 12.8's
  `8b4b117`, gone at 15.1's `80b1ca2`), which is why the abandoned hybrid kept 12.8's `boot`. Keep
  both `launch_env.sh` files and both `agnos.json` manifests at 12.8, together.
- Never install the raylib wheel from AGNOS 15.1 (commaai/raylib-python-cffi release 8). It is a
  DRM build; 12.8 runs Weston, so every raylib window fails to open and the UI crash-loops. Release 3,
  which 12.8 ships, has the same Python API.
- Never upgrade pycapnp to 2.2 or later (Data fields become memoryview), and leave onnx at 1.18.0
  (1.19 pulls in ml_dtypes). Do not resolve the device venv from this repo's uv.lock.
- Never set `KERN=1` in the environment; that path imports spidev2, which 12.8 lacks.
- When building by hand, use `scons --minimal` or `system/manager/build.py`; plain `scons` builds
  extras that 12.8 cannot.

To see every build failure in one pass rather than one per attempt, run
`scons -k -j4 --minimal 2>&1 | grep -E 'Error|error:' | sort -u` from `/data/openpilot`; the normal
build stops at the first failing target.

## Keeping this fork current

This branch is not behind sunnypilot's comma three line, it is sitting on the end of it. As of
September 2026 the relevant heads are:

| branch | last moved | head |
|---|---|---|
| `staging-tici` | 2025-10-13 | `1f7233c`, the parent of this fork |
| `master-tici` | 2025-10-09 | `737a6c4`, the master commit that build names |
| `release-c3` | 2025-10-25 | "branch: migrate TIZI to `release-tizi`" |
| `sync-20251218-tici` | 2025-12-18 | never shipped |

So there is nothing to pull. The tici line stopped eleven months ago and the only later work is that
abandoned December sync branch, whose top commit is `Revert "camerad: remove AR0231"`. That is the
concrete reason it stopped: upstream openpilot deleted AR0231 sensor support in #36070, the comma
three's original camera, and sunnypilot had to restore it to keep a c3 seeing anything. Master today
contains no ar0231 files at all, while this branch still has `system/camerad/sensors/ar0231_registers.h`.
On a c3 with AR0231 sensors, master cannot drive the cameras. Check which sensor a device has with
`./selfdrive/debug/dump.py roadCameraState --values roadCameraState.sensor`.

Master has moved a long way regardless, roughly 2300 commits, and four of those gaps shape what is
worth backporting. AGNOS went from 12.8 to 19.7, and that one is entangled with thermals: AGNOS 18.1
raised the LMH throttling threshold, which is why master then raised the fan setpoint by 5 C on tici
and tizi in #38100. Taking that fan change without the AGNOS change would just run the device hotter
for no reason, which is why it is not applied here. The panda pin
moved on and picked up a new health packet along the way, and since the packet version is hashed into
both the firmware and `panda/python`, a bump has to move both together, unlike the fan driver
backport above which touches neither. The tree was restructured, everything under `openpilot/` and
`system/hardware/tici/` renamed to `common/hardware/comma/`, so every future cherry-pick needs path
translation. And the c3-specific AGNOS split this branch depends on, the `comma tici` route in
`launch_openpilot.sh` into `sunnypilot/system/hardware/c3/`, was reverted upstream in July 2026, so
there is no c3 AGNOS path left in master to sync against.

The practical conclusion is to treat this as a hard fork, because it already is one, and to backport
only changes that stand alone. The panda pure-PWM fan driver is the model for that: it touches the
fan files and the board headers and nothing else.
