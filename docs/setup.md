# 최초 설정과 코드 교체

이미 설정된 Pi에서 매일 실행할 때는 [README의 4단계](../README.md)를 사용합니다. 이 문서는 최초 설치, 코드 교체, 포트 설정 변경 또는 로컬 영상 테스트가 필요한 경우에만 참고합니다.

기본 검출기는 이제 YOLO26n입니다. 아래 카메라·영상 실행 예시에는 학습된 모델의
`--weights /absolute/path/to/best.pt`를 추가하거나 기본 모델 경로에 파일을 준비하세요.
[학습·설치 안내](yolo26-cap.md)를 먼저 따릅니다. 기존 색상 검출 비교에는 `--algorithm red_cap`을 지정합니다.

실제 접속 주소·계정·포트·인증 정보는 기록하지 않습니다. 기존 환경의 `.env`, 보정 파일, 가상환경과 녹화 자료를 보존하세요. Pi의 검증된 NumPy/OpenCV 조합은 코드 업데이트만을 위해 다시 설치하지 않습니다.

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
python -m pip install --no-deps -e .
```

ZIP에는 Python 코드·기본 설정·빌드된 웹 화면·설명서를 포함합니다. Mac의 가상환경, `node_modules`, 녹화 영상, 가중치, 실행 로그, 개인 접속 정보는 포함하지 않습니다. 기존 폴더에 압축을 풀면 동명 코드·기본 설정이 교체되므로, **실제 보정 설정은 배포 폴더 밖에 보관**하고 설정 경로 옵션으로 지정하세요.

**접근 권한이 있는 GitHub 협업자가 받는 경우**:

```bash
git clone https://github.com/sleeep23/smart-aircon-control.git
cd smart-aircon-control
# Activate the existing camera-compatible Python environment.
python -m pip install --no-deps -e .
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
