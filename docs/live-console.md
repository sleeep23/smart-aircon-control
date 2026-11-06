# Live dry-run console

One process owns the Pi camera, detector, manual/automatic mode selection and scheduler. It never opens a GPIO or I²C output backend when a video source is enabled. Start in manual mode, then choose **Automatic · dry run** in the browser.

## Raspberry Pi

Run inside the existing environment that can import Picamera2, NumPy and OpenCV. From the cloned repository:

```bash
git pull --ff-only
python -m pip install -e .
aircon-web --picamera --port 8080
```

Picamera2 is supplied by Raspberry Pi OS. If NumPy/OpenCV are missing, install the `vision` extra using versions compatible with that environment. Do not run another camera recorder/viewer at the same time. The camera uses full sensor field of view at 1280×720, requested 15 FPS; processing FPS and frame age in the console are observed values, not a performance guarantee.

Use the existing SSH forward to open `http://127.0.0.1:8080` on the Mac. The MJPEG stream `/stream.mjpg`, state API and controls share that port. No additional exposed camera port is needed. Each viewer receives JPEG frames; additional viewers increase network load.

## Local replay

```bash
python -m pip install -e '.[vision]'
aircon-web --video /absolute/path/rgb.mp4 --port 8080
```

Replay is paced by recording timestamps when `rgb_timestamps.csv` is alongside the video, otherwise by FPS. EOF displays `ENDED` and requests idle; replay does not loop. Restart for another pass. Source initialization errors appear in the console while manual dry-run controls remain available.

## What the display means

- The stream has six virtual image sectors and detected marker bounds. The default algorithm detects red cap-like markers, not people or a fine-tuned YOLO model. `--algorithm module:Class`, `--origin X Y` and `--offset-deg N` configure the existing plug-in boundary and sector geometry.
- Selected sector is the hysteresis/confirmation policy output. The decision reason explains confirmation, missing observations and center deadzone. A held sector without a valid current detection does not produce a target opening.
- Requested angles are the current control goal. Active batch lists moves already dispatched in the simulation. Settled angles and countdown are timing estimates, never physical feedback. Pending goals replace older goals; active batches finish first.
- Manual controls select any of six louvers, one at a time. The selected opening is requested with the other five at configured idle angles. A visible browser renews its 1.5-second lease. Release, tab hide or lease expiry requests idle. Automatic mode rejects manual targets. Switching modes clears the manual lease; switching to manual requests idle until a new manual target is submitted.
- Camera capture uses a single latest-frame slot. Inference skips overwritten frames rather than queuing old observations. Stream viewers share the latest annotated JPEG and cannot block inference. Observation age includes processing delay. In automatic mode, observations older than the command TTL (default 500 ms), source errors and EOF request idle; active batches still finish on the scheduler's timing.
- The same frame supplies annotations and its decision; state polling is independent and may be slightly newer than the displayed video. A disconnected/stalled stream may leave its last image visible: check the state connection and frame age before interpreting it.
- Direction mapping is provisional. Output values are **louver opening angles**, not calibrated servo shaft angles or a validated airflow direction. Actual motor control remains a separate calibrated bench workflow.

`runs/manual_.../` contains decision JSONL, scheduled events, adapter results and configuration snapshots. The preview uses RGB only; MLX thermal capture is not part of this integration. Stop with Ctrl-C; the controller finishes its simulated idle return and closes the camera.
