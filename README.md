# Smart Aircon Control

**카메라 입력 → 표식 인식 → 6개 구역 선택 → 루버 개방각 산출 → 스케줄링**을 한 화면에서 확인하는 한국어 운영 대시보드입니다.

기본 실행은 **dry-run**입니다. 화면의 정착 각도는 시간 기반 추정이며 실제 서보 위치 피드백은 없습니다. 현재 기본 인식기는 **빨간 표식의 색상·형태 기반 검출과 단일 대상 위치 연결**을 사용합니다. YOLO 모델은 아직 기본 실행에 연결하지 않았습니다.

[빠른 시작](#빠른-시작) · [웹 포트 설정](#웹-포트-한-번만-설정하기) · [Mac 영상 테스트](#mac에서-저장-영상으로-테스트) · [Pi 카메라 실행](#pi에서-카메라와-웹-서버-실행) · [SSH 터널](#mac에서-pi-대시보드-열기) · [화면 사용법](#화면-사용법) · [로그 관리](#로그-용량과-자동-정리) · [협업](#협업과-개발)

> **접속 정보 취급:** 실제 서버 주소, 외부·내부 SSH 포트, 웹 접속 포트, 비밀번호와 키는 저장소에 기록하지 않습니다. 아래 `YOUR_…`는 자리표시자입니다. 실제 값은 로컬 `.env` 또는 터미널 환경변수에만 입력하고 `.env`, 접속 명령, 디버그 로그를 커밋하지 마세요.

## 빠른 시작

| 목적 | 실행 방법 | 출력 |
|---|---|---|
| 웹 조작만 확인 | `aircon-web` | 카메라 없이 수동 dry-run |
| 녹화 영상으로 전체 흐름 확인 | `aircon-web --video "$VIDEO_PATH"` | 실시간 속도로 재생·인식 |
| Pi RGB 카메라로 확인 | `aircon-web --picamera` | 카메라·웹·스케줄러 통합 |

- Python **3.11 이상**을 사용합니다.
- Pi에서는 Picamera2·NumPy·OpenCV가 함께 동작하는 기존 가상환경을 우선 사용합니다.
- 빌드된 웹 화면을 Python 패키지에 포함하므로 **실행용 Pi에는 Node.js가 필요하지 않습니다.**
- 웹 서버 한 프로세스가 카메라를 엽니다. 다른 녹화·뷰어 프로그램과 카메라를 동시에 열지 마세요.

## 웹 포트 한 번만 설정하기

저장소 폴더에서 최초 한 번만 실행합니다. 이미 `.env`가 있으면 복사 명령은 덮어쓰지 않습니다.

```bash
cp -n .env.example .env
chmod 600 .env
nano .env
```

`.env`의 `WEB_PORT=` 오른쪽에 **본인의 기존 웹 포트**를 입력해 저장합니다. 예제 파일에는 실제 값이 없습니다. 이후에는 그 폴더에서 `aircon-web --picamera`만 실행하면 자동으로 읽습니다. `.env`를 셸에서 `source`하거나 포트를 매번 입력할 필요는 없습니다.

우선순위는 **명시적 `--port` → 프로세스 환경변수 `WEB_PORT` → 현재 작업 폴더의 `.env` → 앱 기본값**입니다. 이전에 `WEB_PORT`를 export해둔 터미널에서 파일 값을 사용하려면 `unset WEB_PORT`를 한 번 실행하세요. 설정된 값이 비었거나 유효하지 않으면 카메라를 열기 전에 오류로 중단합니다. 파일과 환경변수 모두 없을 때는 기존 기본 동작을 유지합니다.

```bash
# Optional: keep private settings outside the deployment folder.
aircon-web --picamera --env-file /absolute/path/to/private/settings.env
```

서버는 파일에서 `WEB_PORT`만 읽으며 내용을 실행하거나 다른 키를 환경변수로 내보내지 않습니다. 이 기능은 Python 웹 서버에 적용되며 별도 Mac SSH 터널의 환경변수 설정까지 대신하지는 않습니다.

**업데이트 시 `.env`는 직접 보존하세요.** 실제 `.env`·`.env.*`는 Git과 전달 ZIP에서 제외하고, 값이 비어 있는 `.env.example`만 포함합니다. 코드 폴더를 백업 후 새로 배치한다면 기존 `.env`를 새 폴더로 복사하거나, 배포 폴더 밖의 `--env-file` 경로를 유지하세요.

## Mac에서 저장 영상으로 테스트

저장소 폴더에서 실행합니다. 이미 `.venv`가 있다면 생성 단계는 생략합니다.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[vision]'

# Create .env once as described above.
export VIDEO_PATH='/absolute/path/to/rgb.avi'
aircon-web --video "$VIDEO_PATH"
```

브라우저에서 `http://localhost:YOUR_LOCAL_WEB_PORT/`를 엽니다. 서버 터미널은 실행한 채로 유지합니다.

영상 옆에 `rgb_timestamps.csv`가 있으면 그 시각을 사용하고, 없으면 영상 FPS에 맞춰 재생합니다. 영상 종료 후 자동 목표는 유휴 각도로 전환됩니다. 다시 재생하려면 `Ctrl+C`로 종료하고 같은 명령을 실행합니다.

## Pi에서 카메라와 웹 서버 실행

### 코드 전달: ZIP 또는 Git 중 선택

**GitHub 설정 없이 ZIP으로 전달하는 경우**:

1. Mac에서 전달용 ZIP을 만들거나 전달받습니다.
2. ZIP을 원하는 방법으로 Pi에 복사합니다.
3. 기존 서버를 `Ctrl+C`로 종료한 뒤 별도 배포 폴더에 압축을 풉니다.

```bash
# Activate the existing camera-compatible Python environment first.
export PI_ZIP='/absolute/path/to/smart-aircon-control-pi.zip'
export DEPLOY_ROOT='/absolute/path/to/deployment-directory'
python -m zipfile -e "$PI_ZIP" "$DEPLOY_ROOT"
cd "$DEPLOY_ROOT/smart-aircon-control"
python -m pip install -e .
```

ZIP에는 Python 코드·기본 설정·빌드된 웹 화면·설명서를 포함합니다. Mac의 가상환경, `node_modules`, 녹화 영상, 가중치, 실행 로그, 개인 접속 정보는 포함하지 않습니다. 기존 폴더에 압축을 풀면 동명 코드·기본 설정이 교체되므로, **실제 보정 설정은 배포 폴더 밖에 보관**하고 설정 경로 옵션으로 지정하세요.

**접근 권한이 있는 GitHub 협업자가 받는 경우**:

```bash
git clone https://github.com/sleeep23/smart-aircon-control.git
cd smart-aircon-control
# Activate the existing camera-compatible Python environment.
python -m pip install -e .
```

기존 저장소 업데이트는 실행 중인 서버를 종료하고 `git pull --ff-only` 후 다시 설치합니다.

### 카메라 환경 확인과 실행

```bash
python - <<'PY'
import sys
import cv2
import numpy
from picamera2 import Picamera2
print('Python:', sys.executable)
print('NumPy:', numpy.__version__)
print('OpenCV:', cv2.__version__)
print('Cameras:', Picamera2.global_camera_info())
PY

# Configure the local .env once, then run without --port.
aircon-web --picamera
```

카메라 목록이 나오고 `Louver console` 시작 메시지가 출력되면, 해당 터미널을 유지한 채 Mac에서 터널을 연결합니다. 카메라 입력 모드에서는 실제 하드웨어 출력 활성화를 허용하지 않습니다.

## Mac에서 Pi 대시보드 열기

실제로 **IMAGE-DETECTION 작업 환경이 열리는 SSH 주소·외부 포트**를 사용합니다. 외부 서버의 접속 포트와 Pi의 `Match LocalPort`가 보는 내부 포트는 서로 다를 수 있습니다. 내부 포트 번호를 보고 외부 접속 포트를 추측하지 마세요.

기존 잘 작동하는 SSH 접속 정보로 다음 자리표시자를 바꿉니다.

```bash
export SSH_HOST='YOUR_SSH_HOST'
export SSH_PORT='YOUR_EXTERNAL_SSH_PORT'
export SSH_USER='YOUR_SSH_USER'
export WEB_PORT='YOUR_PI_WEB_PORT'
export WEB_LOOPBACK='YOUR_ALLOWED_LOOPBACK_HOST'

ssh -N -T \
  -p "$SSH_PORT" \
  -o PubkeyAuthentication=no \
  -o ExitOnForwardFailure=yes \
  -o ControlMaster=no \
  -o ControlPath=none \
  -L "$WEB_LOOPBACK:$WEB_PORT:$WEB_LOOPBACK:$WEB_PORT" \
  "$SSH_USER@$SSH_HOST"
```

> 목적지 이름은 서버의 `PermitOpen` 설정과 정확히 일치해야 합니다. 서버가 특정 루프백 IP를 허용한다면 `WEB_LOOPBACK`에 **그 허용된 루프백 IP를 입력**하세요. 목적지의 이름을 임의로 바꾸지 마세요. 이는 실제 서버 주소와 별개입니다. 기존 접속이 키 인증을 사용한다면 인증 옵션은 그 접속과 동일하게 맞춥니다.

비밀번호 입력 후 대기하는 터미널은 열어둡니다. 브라우저에서 `http://localhost:YOUR_PI_WEB_PORT/`를 엽니다. Pi 서버와 Mac 터널의 웹 포트는 같게 유지합니다. Mac 영상 재생 서버를 동시에 띄우면 다른 로컬 웹 포트를 선택하세요.

## 화면 사용법

| 구분 | 의미 / 조작 |
|---|---|
| 실시간 모니터링 / 수동 제어 탭 | 화면만 바꿈. 실제 제어 모드와 활성 목표는 유지 |
| 상단 제어 모드 선택 + **모드 전환** | 실제 자동/수동 모드를 변경 |
| 수동 숫자·슬라이더 | 적용 전 초안. **각도 적용**을 눌러야 목표 요청 |
| 영상 산출 | 현재 카메라 판단이 만든 개방각. 수동 모드에서도 계산 |
| 명령값 | 현재 제어 모드가 스케줄러에 요청한 목표 |
| 최근 전송 로그 | 스케줄러 배치를 어댑터가 처리한 결과. 모의 처리·보정 차단 구분 |
| 정착 추정 | 이동·대기 시간으로 계산한 상태. 실측 각도가 아님 |
| 전체 로그 / 원본 JSON | 보관 중인 기록과 상세 데이터. 제어 모드에 영향 없음 |

### 최초 확인 순서

1. **수동 모드**에서 빨간 표식 하나를 비추고 검출 사각형·선택 구역·영상 산출값을 확인합니다.
2. 표식을 각 구역 경계에서 떨어진 위치에 약 2초씩 둡니다. 기본 매핑은 S1→L1 … S6→L6이고, 선택 루버의 기본 개방각은 60°입니다.
3. 상단에서 **자동 → 모드 전환**을 누르고 명령값·배치·정착 추정이 따라오는지 확인합니다.
4. 표식을 가리면 유휴 목표로 전환되는지 확인합니다.

진행 중인 배치는 먼저 마칩니다. 기본 스케줄러는 최대 2개 루버씩, 약 1초 간격으로 처리합니다. 인식 구역에는 확정 대기·최소 유지 시간·경계 히스테리시스가 있습니다. 방향 매핑과 서보 펄스 보정은 별도 현장 검증이 필요합니다.

수동 조작은 한 번에 한 루버를 대상으로 하며 나머지는 설정된 유휴 각도로 요청합니다. 브라우저 창이 표시되는 동안 heartbeat가 목표를 유지하고, 숨김·종료·연결 유실 시 1.5초 유지 시간 만료 후 유휴 목표를 계획합니다. **목표 해제는 즉시 비상정지가 아닙니다.**

## 로그 용량과 자동 정리

라이브 웹 실행은 영상 프레임을 계속 저장하지 않습니다. 최신 프레임과 최신 JPEG를 교체하고 처리하지 못한 중간 프레임은 건너뜁니다. 판단·스케줄러·어댑터 기록은 JSONL로 저장하되 다음 제한을 적용합니다.

| 기본 정책 | 값 |
|---|---|
| JSONL 종류별 현재 파일 크기 | 최대 5MiB |
| 종류별 이전 파일 | 최대 2개 (`.jsonl.1`, `.jsonl.2`) |
| 관리 세션 전체 예산 | 200MiB |
| 종료된 세션 보관 | 생성 후 7일 |
| 보관 세션 수 | 최대 20개 |
| 자동 정리 | 새 세션 시작 시 + 실행 중 약 60초마다 |

- 실행 중인 세션은 잠금으로 보호합니다. 전체 예산은 활성 세션의 최대 사용량도 미리 예약합니다. 예산이 부족하면 다른 활성 세션을 삭제하는 대신 새 실행을 거부합니다.
- 기본 활성 세션의 예약 예산은 61MiB입니다. 네 종류 JSONL의 최대 60MiB와 설정·관리 정보 예산을 포함합니다.
- 전체 용량·개수·기간 제한에 걸리면 **종료된 관리 세션 중 오래된 것부터** 정리합니다. 활성 세션은 파일 순환 저장으로 크기를 제한합니다.
- 자동 정리는 이 버전이 관리 표식을 만든 세션만 대상으로 합니다. **기존 버전 로그·녹화·가중치·표식 없는 폴더는 삭제하지 않습니다.** 전체 예산도 이 관리 대상에 한정됩니다.
- 웹의 전체 로그와 다운로드는 **현재 세션에 남아 있는 세대**만 포함합니다. 이미 순환 삭제된 기록은 복구할 수 없습니다. 필요한 시험 기록은 정리 전에 별도 보관하세요.
- 브라우저를 닫아도 서버가 실행 중이면 인식과 로그 처리는 계속됩니다. 종료는 서버 터미널의 `Ctrl+C`입니다.

필요하면 시작 옵션으로 조절합니다. 총 예산은 최소 한 활성 세션의 예약량 이상이어야 합니다.

```bash
aircon-web --picamera \
  --log-file-mb 5 \
  --log-backups 2 \
  --log-total-mb 200 \
  --log-retention-days 7 \
  --log-max-sessions 20
```

기본 저장 위치는 현재 작업 폴더의 `runs/`입니다. `--log-dir /absolute/path/to/new-session`으로 바꿀 수 있으며, **그 세션의 부모 폴더가 관리 범위**가 됩니다. 실행별 전용 로그 폴더를 사용하세요. 이 자동 정리는 `aircon-web`에 적용되며 별도 CLI 분석 도구인 `aircon-run`의 실험 결과는 자동 삭제하지 않습니다.

## 문제 확인

| 증상 | 확인할 내용 |
|---|---|
| 다른 프로젝트 셸이 열림 | 외부 SSH 접속 포트가 맞는지 확인. Pi 내부 포트와 혼동하지 않기 |
| `administratively prohibited` | 해당 SSH 연결에 적용된 `DisableForwarding`, `AllowTcpForwarding`, `PermitOpen` 확인 |
| 페이지 연결 실패 | Pi 내부 HTTP 응답 → Mac 터널 HTTP 응답 순서로 확인 |
| HTTP 정상, 흰 화면 | ZIP의 `web/assets`까지 전달했는지 확인하고 브라우저 새로고침 |
| 카메라 오류 | 가상환경의 Picamera2·NumPy·OpenCV, 다른 카메라 프로그램 점유 확인 |
| 영상은 보이나 목표가 안 바뀜 | 빨간 표식 검출·중심 사각지대·구역 확정 대기·실제 자동 모드 확인 |
| `blocked_missing_calibration` | 기본 보정값 미입력 상태. dry-run 각도 산출과 하드웨어 출력 보정은 별개 |
| 로그 예산 부족 | 같은 로그 부모 폴더에서 실행 중인 서버 수와 로그 제한 확인 |

## 실제 모터 연결

L1~L6 모두 수동 목표각을 입력할 수 있습니다. GPIO 모드에서 L2~L6는 모의 처리만 하며, L1도 기본은 보정 대기·모의 실행입니다. 채널별 출력 방식과 처리 상태를 각도 표와 수동 제어에서 확인할 수 있습니다. 실제 출력은 보정된 L1 단독 bench 실행으로 제한합니다.

같은 OS 사용자로 `aircon-web`를 다시 실행하면 포트나 작업 폴더가 달라도 카메라·GPIO 초기화 전에 거부합니다. 서버를 종료한 뒤 다시 실행하세요. 기존 버전 서버와 외부 촬영 프로그램에는 이 잠금이 없으므로 수정본을 처음 적용할 때 먼저 종료해야 합니다. 자세한 내용은 [중복 실행과 배포 안내](docs/live-console.md#single-process-ownership)를 참고하세요.

기본은 모의 실행입니다. GPIO 직접 연결은 보정된 단일 무부하 서보의 별도 bench 모드로 제한합니다. GPIO 번호는 BCM 기준입니다. 실제 출력 절차와 제한은 [GPIO bench 안내](docs/gpio-bench.md), 기구·전원 검증은 [하드웨어 안내](docs/hardware.md)를 참고하세요. 카메라 통합 실행에 실제 출력 옵션을 함께 넣을 수 없습니다.

## 협업과 개발

| 담당 | 진입점 |
|---|---|
| 입력·카메라 | `src/aircon_control/sources.py` |
| 검출·구역 정책 | `algorithms.py`, `core.py`, `--algorithm module:Class` |
| 구역→루버·각도 설정 | `louver.py`, `louver_config.json` |
| 명령 스케줄링 | `scheduler.py`, `scheduler_config.json` |
| GPIO / PCA9685 어댑터 | `gpio_adapter.py`, `hardware_adapter.py` |
| 웹 UI | `frontend/src/` — React·TypeScript·shadcn/ui |
| 로그 정책 | `log_storage.py` |

```bash
python -m pip install -e '.[vision]'
python -m unittest discover -s tests -v

cd frontend
npm ci
npm run build
```

UI 개발은 Node.js 22를 권장합니다. 빌드 결과 `src/aircon_control/web/`도 소스와 함께 커밋합니다. CI는 Python 테스트와 UI 재빌드 일치를 검사합니다. 새 Pi 전달본은 Git이 있는 개발 저장소 루트에서 다음과 같이 만듭니다.

```bash
python tools/package_pi.py --output /absolute/path/to/smart-aircon-control-pi.zip
```

[라이브 콘솔 상세](docs/live-console.md) · [아키텍처](docs/architecture.md) · [기여 규칙](CONTRIBUTING.md)
