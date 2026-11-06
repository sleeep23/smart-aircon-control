# Smart Aircon Control

카메라 입력과 루버 출력을 연결하는 협업용 베이스라인. 기본 출력은 **dry-run**이다. GPIO 직접 연결 서보는 별도 보정과 명시적 bench 활성화를 지원하며, PCA9685 경로는 기존 dry-run을 유지한다.

비공개 저장소: [sleeep23/smart-aircon-control](https://github.com/sleeep23/smart-aircon-control)

```text
VideoSource / PiCameraSource
        ↓ Frame(index, time_s, image)
교체 가능한 Algorithm.process(frame)
        ↓ 관측 상태·선택 구역
LouverCommandBuilder + 방향/각도 설정
        ↓ L1..L6 목표 개방각
LouverScheduler (최신 목표 1개, 최대 2채널, 1초 배치)
        ↓ move_batch.moves
HardwareAdapter → 보정표 → PCA9685 backend

수동 웹 UI → ManualController ──→ 같은 Scheduler / Adapter
```

## 시작

Python 3.11 이상. 이 디렉토리를 새 GitHub 저장소의 루트로 사용한다. 원래 실험 폴더나 녹화 자료를 통째로 업로드하지 않는다.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
aircon-web --port 8080
```

브라우저에서 http://127.0.0.1:8080 에 접속한다. 웹 서버는 127.0.0.1에만 바인딩한다. L1~L6 선택 → 개방각 입력 → Apply target으로 같은 스케줄러·어댑터의 dry-run 실행 계획을 확인한다. 웹은 표준 라이브러리만으로 실행된다.

탭이 보이는 동안 heartbeat가 목표를 유지한다. 탭 숨김·종료 시 release를 요청하고, 요청이 전달되지 않으면 1.5초 lease 만료 후 idle을 계획한다. 이는 즉시 비상정지가 아니다. 진행 중인 배치와 정착 시간을 마친 뒤 복귀한다. 표시 각도는 시간 기반 추정이며 실제 피드백이 아니다.

## GPIO18 직접 연결 서보

Pi 5용 `gpiozero` + `lgpio` 백엔드를 추가했다. GPIO 번호는 **BCM** 기준이며 GPIO18은 물리 12번이다. 기본 `gpio_config.json`은 **L1→GPIO18**, L2~L6 미연결, 펄스 보정점 null, 검증 false다. 현재 배선·서보 모델·전원은 원격에서 확정하지 못했으므로 기본값으로 실제 PWM을 출력하지 않는다.

기존 Pi 가상환경에 gpiozero·lgpio가 설치돼 있다면 재설치하지 않고 업데이트한다.

```bash
git pull --ff-only
python -m pip install -e .
aircon-web --backend gpio --port 8080
```

이 명령은 **GPIO dry-run**이다. GPIO 라이브러리를 import하거나 핀을 claim하지 않으며 웹에서 L1만 선택 가능하다. 출력 로그는 `adapter_events.jsonl`이고 `bcm_pin: 18`, `pulse_us: null`, `blocked_missing_calibration`을 확인할 수 있다. GPIO 직접 연결과 PCA9685 I2C 연결은 별도 백엔드이며, PCA 채널 보정표를 GPIO 핀 번호로 해석하지 않는다.

실제 출력 준비·활성화 절차는 [GPIO bench 안내](docs/gpio-bench.md)에 있다. 현장 확인 전에는 `--enable-hardware`를 사용하지 않는다. 라이브러리가 없는 환경에서만 `python -m pip install -e '.[gpio]'`로 선택 설치할 수 있다. 기본 Mac 설치와 CI는 GPIO 라이브러리를 요구하지 않는다.

## 원격 Pi 접속

Pi 터미널에서 기존 가상환경을 이용할 수 있다.

```bash
cd /home/autodriver/Desktop/IMAGE-DETECTION/smart-aircon-control
source ../.venv/bin/activate
python -m pip install -e .
aircon-web --port 8080
```

Mac의 별도 터미널에서 포트와 주소를 기존 SSH 접속값으로 바꿔 실행한다.

```bash
ssh -N -T -p PORT -o PubkeyAuthentication=no \
  -o ExitOnForwardFailure=yes \
  -L 127.0.0.1:8080:127.0.0.1:8080 autodriver@HOST
```

그 뒤 Mac에서 http://127.0.0.1:8080 에 접속한다. 로컬·원격 포트는 같은 8080을 사용한다. 다른 포트를 쓰려면 Pi 서버의 `--port`와 터널 양쪽 포트를 함께 변경한다. 이 경로는 SFTP/SCP 없이 SSH 포워딩을 사용한다. 현재 원격 서버가 이를 허용하는지는 아직 확인하지 않았다.

`administratively prohibited` 또는 포워딩 실패가 나면 그 SSH 경로에서는 터널을 사용할 수 없다. SSH 설정을 바꾸지 않고는 Pi 데스크톱/VNC의 브라우저에서 Pi 자체의 localhost 페이지를 사용하거나, 별도로 승인된 사설 네트워크 경로가 필요하다. 이번 서버는 LAN·공개 인터넷에 직접 노출하는 모드를 제공하지 않는다. GitHub Pages는 정적 파일만 제공하므로 이 Pi 제어 서버를 대신할 수 없다.

## 카메라·녹화 입력

```bash
python -m pip install -e '.[vision]'
aircon-run --video /absolute/path/to/rgb.avi --output runs/replay_001
aircon-run --picamera --seconds 30 --output runs/pi_001
```

Pi에서는 기존 OpenCV·NumPy·시스템 Picamera2가 함께 동작하는 환경을 우선 사용한다. `.[vision]` 설치로 기존 Pi의 패키지를 무조건 교체하지 않는다. Picamera2는 Raspberry Pi OS 시스템 패키지로 제공되어야 한다. 카메라 시각 파일은 영상 옆 `rgb_timestamps.csv`를 자동 사용한다. `--timestamps`로 별도 경로도 지정할 수 있다.

출력: `decisions.jsonl`, `louver_commands.jsonl`, `scheduled_events.jsonl`, `pca9685_dry_run.jsonl`, 설정 스냅샷, `summary.json`. 영상 렌더링은 원래 실험 도구에서 수행하며 이 베이스라인의 파이프라인은 분석 로그에 집중한다.

## 협업 경계

| 담당 | 주로 변경할 파일 | 계약 |
|---|---|---|
| 카메라·센서 | `sources.py` | Frame의 시각·영상 반환 |
| 검출·선택 전략 | `algorithms.py`, 별도 플러그인 | process(Frame) → decision |
| 구역/루버 대응 | `louver.py`, `louver_config.json` | L1~L6 절대 개방각 |
| 이동 정책 | `scheduler.py`, `scheduler_config.json` | move_batch.moves |
| 기구 보정·출력 | `hardware_adapter.py`, 설정 JSON | 채널·펄스폭 |
| 수동 UI | `web/`, `manual.py`, `web_server.py` | 같은 스케줄러로 수동 목표 전달 |

커스텀 알고리즘은 `--algorithm my_team.yolo:MyAlgorithm`으로 지정할 수 있다. 자세한 계약은 [architecture](docs/architecture.md), 실물 연결 단계는 [hardware](docs/hardware.md), PR 규칙은 [CONTRIBUTING](CONTRIBUTING.md)에 있다.

카메라 자동 실행과 수동 웹은 현재 **서로 다른 실행 모드**다. 웹에서 카메라 모드로 전환하는 기능은 없다. 실제 하드웨어를 연결할 때는 하나의 제어 프로세스가 자동/수동 소유권을 관리하도록 확장해야 한다. 두 프로세스가 동시에 같은 PCA9685를 쓰도록 연결하면 안 된다.

## 검증·저장소

```bash
python -m pip install -e '.[vision]'
python -m unittest discover -s tests -v
```

GitHub Actions는 Python 3.11/3.12/3.13에서 같은 테스트를 실행하도록 구성했다. 실행 결과는 저장소의 Actions에서 확인한다. 녹화·가중치·실험 출력·비밀값은 `.gitignore`로 제외한다. 라이선스는 팀 결정 전이므로 임의의 오픈소스 라이선스를 지정하지 않았다.

접근 권한이 있는 팀원은 다음 명령으로 받는다.

```bash
git clone https://github.com/sleeep23/smart-aircon-control.git
cd smart-aircon-control
```

## Live camera dry-run dashboard

Use `aircon-web --picamera` on the Pi, or `aircon-web --video /absolute/path/rgb.mp4` for paced replay. The dashboard combines MJPEG video, red marker sector selection, six louver target angles, scheduler estimates and individual manual control. Camera mode rejects physical output flags. See [live console setup and behavior](docs/live-console.md).


## 한국어 운영 대시보드

shadcn/ui 기반의 `실시간 모니터링` / `수동 제어` 화면을 제공합니다. 화면 탭 이동은 제어 모드를 바꾸지 않으며, 모드 선택 후 `모드 전환`을 눌러야 실제 모드가 변경됩니다. 숫자·슬라이더 입력도 `각도 적용` 전까지는 초안입니다.

영상 산출값, 스케줄러 명령값, 전송 배치, 시간 기반 정착 추정을 구분합니다. 최근 로그는 요약하고 전체 기록과 원본 JSON은 상세 창에서 확인할 수 있습니다. 실제 각도 피드백은 제공하지 않습니다. Pi 실행 명령은 기존과 같고 Node.js 설치는 필요하지 않습니다. [대시보드 설명과 개발 방법](docs/live-console.md#korean-operations-dashboard)을 참고하세요.
