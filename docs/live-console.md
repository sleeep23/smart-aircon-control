# Live dry-run console

Configure `WEB_PORT` in the local `.env` using the [setup guide](setup.md). Use the loopback SSH tunnel in the [README](../README.md). Actual deployment addresses and SSH/web port numbers are intentionally omitted from this repository.

One process owns the Pi camera, detector, manual/automatic mode selection and scheduler. It never opens a GPIO or I²C output backend when a video source is enabled. Start in manual mode, then choose **Automatic · dry run** in the browser.

## Raspberry Pi

Run inside the existing environment that can import Picamera2, NumPy and OpenCV. From the cloned repository:

```bash
git pull --ff-only
python -m pip install -e .
aircon-web --picamera
```

Picamera2 is supplied by Raspberry Pi OS. If NumPy/OpenCV are missing, install the `vision` extra using versions compatible with that environment. Do not run another camera recorder/viewer at the same time. The camera uses full sensor field of view at 1280×720, requested 15 FPS; processing FPS and frame age in the console are observed values, not a performance guarantee.

Use the existing SSH forward to open `http://localhost:YOUR_WEB_PORT` on the Mac. The MJPEG stream `/stream.mjpg`, state API and controls share that port. No additional exposed camera port is needed. Each viewer receives JPEG frames; additional viewers increase network load.

## Local replay

```bash
python -m pip install -e '.[vision]'
aircon-web --video /absolute/path/rgb.mp4
```

Replay is paced by recording timestamps when `rgb_timestamps.csv` is alongside the video, otherwise by FPS. EOF displays `ENDED` and requests idle; replay does not loop. Restart for another pass. Source initialization errors appear in the console while manual dry-run controls remain available.

## What the display means

- The stream has six virtual image sectors and detected cap bounds. The default algorithm is YOLO26n fine-tuned for the single `coke_cap` class; provide the trained `--weights` checkpoint. Training does not run automatically. See [YOLO26 training and deployment](yolo26-cap.md). `--algorithm red_cap` explicitly selects the legacy colour heuristic. `--algorithm module:Class`, `--origin X Y` and `--offset-deg N` retain the plug-in boundary and sector geometry.
- Selected sector is the hysteresis/confirmation policy output. The decision reason explains confirmation, missing observations and center deadzone. A held sector without a valid current detection does not produce a target opening.
- Requested angles are the current control goal. Active batch lists moves already dispatched in the simulation. Settled angles and countdown are timing estimates, never physical feedback. Pending goals replace older goals; active batches finish first.
- Manual controls select any of six louvers, one at a time. The selected opening is requested with the other five at configured idle angles. A visible browser renews its 1.5-second lease. Release, tab hide or lease expiry requests idle. Automatic mode rejects manual targets. Switching modes clears the manual lease; switching to manual requests idle until a new manual target is submitted.
- Camera capture uses a single latest-frame slot. Inference skips overwritten frames rather than queuing old observations. Stream viewers share the latest annotated JPEG and cannot block inference. Observation age includes processing delay. In automatic mode, observations older than the command TTL (default 1200 ms), source errors and EOF request idle; active batches still finish on the scheduler's timing. The 1200 ms default allows for the measured Pi YOLO latency; inference itself is not accelerated. A new result reporting target loss still requests idle immediately rather than holding a lost target until TTL expiry.
- Preview display has a separate lifetime: `vision.preview_age_s` measures time since the most recent JPEG was produced, and `vision.preview_stale` becomes true after five seconds without a new JPEG, or on source error/EOF. The grayscale waiting overlay uses this display status. `vision.stale` and `frame_age_s` use the configured observation lifetime (`valid_for_ms`, now 1200 ms by default) for control. A slow but updating YOLO preview therefore remains in colour while expired control results are still excluded; the footer shows `인식 지연 · 제어 미사용`.
- The same frame supplies annotations and its decision; state polling is independent and may be slightly newer than the displayed video. A disconnected/stalled stream may leave its last image visible: check the state connection and frame age before interpreting it.
- Direction mapping is provisional. Output values are **louver opening angles**, not calibrated servo shaft angles or a validated airflow direction. Actual motor control remains a separate calibrated bench workflow.

`runs/manual_.../` contains decision JSONL, scheduled events, adapter results and configuration snapshots. The preview uses RGB only; MLX thermal capture is not part of this integration. Stop with Ctrl-C; the controller finishes its simulated idle return and closes the camera.


## Korean operations dashboard

The React dashboard uses shadcn/ui (New York / Radix) components. `실시간 모니터링` and `수동 제어` are **view tabs only**; switching tabs does not call a control endpoint or stop an active manual lease. Explicitly select a mode and press `모드 전환` to change the actual controller mode. Editing a number or slider does not send a target; `각도 적용` submits the selected louver. Hiding the browser window still releases the manual target as before.

The preview is pixelated by default (`--preview pixelate|schematic|off|full`, see [privacy.md](privacy.md)); with `off` the stream returns 404 and control keeps running.

`영상 산출` is the camera algorithm's preview, including in manual mode. `명령값` is the scheduler's current requested goal. The recent log shows the angles in batches passed to the adapter, including simulated and blocked batches. `정착 추정` is the scheduler's timer-based pose, never an encoder measurement. Camera previews are marked unavailable once stale. Disconnected displays retain last-known data with a warning.

Recent log rows include wall-clock time, batch targets and adapter result. `전체 로그` pages through persisted batch records in the current run and can download `transmissions.jsonl`. Each log row's JSON includes the corresponding original scheduler event and adapter result. `원본 JSON` opens a frozen snapshot; opening details does not affect control. The dashboard does not publish other files from the recording directory.

At 1366×768 and 1280×720, main panels and the three most recent batches fit the viewport. Smaller screens stack panels and allow scrolling. The Python server serves the committed static bundle: **Node.js is not needed on the Pi**.

### Frontend development

```bash
cd frontend
npm ci
npm run build
```

Use Node.js 22 for development. Build output is written to `src/aircon_control/web/` and is included in the Python package. Commit the source, lockfile and rebuilt bundle together. `npm run dev` proxies API and camera requests to a local `aircon-web` on the configured web port. The server's existing loopback-host/origin checks mean writable controls should be tested using the built dashboard served by `aircon-web`, rather than the Vite proxy. CI checks TypeScript, builds the UI and verifies that committed assets match the source.

Design references: [shadcn/ui blocks](https://ui.shadcn.com/blocks), [ThingsBoard control widgets](https://thingsboard.io/docs/reference/widgets/widget-library/control-widgets/) and [Grafana logs](https://grafana.com/docs/grafana/latest/visualizations/panels-visualizations/visualizations/logs/).


## Bounded logs

`aircon-web` uses rotating JSONL streams: decisions, scheduler events, adapter results and transmission batches. Defaults are 5 MiB per generation, two backups per stream, a 200 MiB managed-session budget, seven days from creation for inactive sessions, and at most 20 sessions. Cleanup runs at startup and approximately every minute. A running session reserves its full maximum budget (61 MiB with defaults) and is protected by a filesystem lock; new sessions are rejected if the active reservations would exhaust the configured budget.

Only session folders with this version's ownership marker are automatically removed. Legacy logs, recording directories and unmarked folders are preserved and are outside this budget. Keep personal calibration files outside generated session folders. The policy applies to the live web server; explicit `aircon-run` experiment outputs are retained separately. Session metadata and the selected policy are snapshotted locally. Downloads merge the currently retained generations in chronological order; UI paging uses persistent batch IDs and identifies records already pruned by rotation.

Use `--log-file-mb`, `--log-backups`, `--log-total-mb`, `--log-retention-days` and `--log-max-sessions` to customize the policy. The parent of `--log-dir` defines the managed-session scope. Stop the server before updating its code or default configuration.


## Private local web-port configuration

Copy the empty `.env.example` to `.env` in the working directory, fill `WEB_PORT` locally and restrict file permissions. `aircon-web` reads that value automatically; `--env-file` selects another private file. Explicit `--port` wins over process `WEB_PORT`, then the file value, then the existing app default. Invalid configured values fail before camera initialization. The parser reads only this key, does not execute shell expansions, and does not export file contents to the process environment.

Actual `.env` files are ignored by Git and excluded by the Pi packaging allowlist. The ZIP includes only an empty `.env.example`. Preserve an existing local file when replacing the deployment folder, or keep it outside that folder and use `--env-file`. No deployment values belong in this documentation or the template.


## Single-process ownership

`aircon-web` acquires a nonblocking OS file lock before controller construction, camera imports, HTTP binding or GPIO access. One process per OS user is allowed, including different ports, working directories and checkouts that use this version. A second launch exits with `에어컨 웹 서버가 이미 실행 중입니다. 기존 서버를 종료한 뒤 다시 실행하세요. (aircon-web already running)` and leaves the running server untouched.

The lock is scoped by OS user in `/tmp` (independent of `TMPDIR`), not by web port or project folder. Normal exit, startup exceptions and process termination release ownership through the OS. The lock file is intentionally retained; do not delete it while a server is running. A stale PID in an unlocked file does not prevent startup. Browsers and SSH tunnels do not own this lock.

This is a cooperative process lock, not discovery of all camera users. Older app versions, external camera commands, other OS users and standalone GPIO test scripts do not participate. Before the first upgrade, stop the old server and camera/test processes. Never run the standalone motor test alongside a hardware-enabled server.

Pi handoff: preserve the local `.env`, measured calibration, virtual environment and recordings; replace application code only after stopping the existing process. The transfer ZIP omits private deployment values. Install this project without re-resolving optional vision dependencies in an already working Pi environment (`python -m pip install --no-deps -e .`); this avoids changing the validated NumPy/OpenCV combination.
