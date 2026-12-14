# Smart Aircon Control

Pi 카메라 영상과 표식 인식, 구역 선택, 6개 루버 목표각·스케줄러 상태를 확인하는 운영 대시보드입니다.

기본 검출기는 **학습된 YOLO26n 코카콜라 뚜껑 모델**입니다. 먼저 [YOLO26n 학습·실행 안내](docs/yolo26-cap.md)에 따라
train 6개·val 2개·test 2개 영상을 준비하고 파인튜닝하세요. 아직 학습을 실행하지 않았다면 `best.pt`는 없습니다.
기존 색상 검출 비교는 `--algorithm red_cap`으로 명시적으로 선택합니다.

## RGB + 열화상 통합 제어 v3

기존 명령과 기본 알고리즘은 유지됩니다. `--algorithm yolo26n_thermal_v3`만 인원수에 따라 대기 → 1인 직접 송풍 → 다인 온도·대기 배분 → 전체 확산 송풍을 자동 전환합니다. 확정/가림 유지 중인 ID를 세며, 다인 1~4개 점유 구역에서는 최대 2곳, 5~6개 점유 구역에서는 전체 확산을 선택합니다.

준비물: Python 3.11 이상, RGB 카메라, 학습한 `best.pt`, 온도 수치를 보내는 MLX90640 + ESP32/RP2040 등의 USB 스트리머. 열화상은 `T,` 뒤에 24×32개의 섭씨 값을 행 우선으로 보내는 기존 프로토콜(460800 baud)을 사용합니다. 설치는 `python -m pip install -e ".[vision,yolo,arduino]"`입니다. Pi 카메라는 기존 Picamera2 환경을 사용합니다.

```bash
# 기존 기능
aircon-web --camera 0 --algorithm yolo26n_v2 --strategy direct

# 수동 클릭 좌표 보정: 출력된 URL(기본 http://127.0.0.1:8081)을 브라우저에서 열기
aircon-calibrate --camera 0 --thermal-serial /dev/ttyACM0 --output calibration.json

# 통합 정책: 시작 후 웹 상단에서 자동 모드로 전환
aircon-web --camera 0 --thermal-serial /dev/ttyACM0 --algorithm yolo26n_thermal_v3 --fusion-calibration calibration.json --allocation-interval-s 30 --min-airflow-s 30 --wait-scale-s 60
```

보정 화면에서 **프레임 정지 → RGB 점 → 같은 열화상 점** 순서로 최소 4쌍(6쌍 이상 권장)을 넓게 찍고, 변환 계산·겹쳐보기·오차를 확인한 뒤 JSON을 저장합니다. 취소·개별 삭제·초기화·JSON 불러오기·확대를 지원하며 좌표는 원본 해상도로 저장됩니다. 두 카메라를 고정하고 실제 병몸통을 측정할 거리·높이·평면에서 보정하세요. 설치·거리·높이·렌즈·해상도가 달라지면 다시 보정해야 합니다. 이 파일은 기존 `--floor-calibration`이나 서보 각도 보정 파일과 별개입니다.

1인 모드는 열화상과 보정 파일 없이도 동작합니다. 다인 온도 배분에서 보정 누락·센서 지연·영역 겹침 등으로 한 대상이라도 측정할 수 없으면 **배분을 중단하고 유휴 각도를 요청**합니다. 온도를 만들어 넣거나 다른 ID의 측정값을 재사용하지 않습니다. 기본 대표 온도는 원본 영역의 75백분위이며 ID별 EMA로 평활화합니다. 병뚜껑 검출 영역과 병몸통 측정 영역은 `--thermal-body-roi X Y W H`로 분리할 수 있습니다.

열화상은 표면 온도이며 체온/공기 온도가 아닙니다. 평면 호모그래피와 호스트 수신 시각으로 근사하므로 시차·깊이·겹침이 큰 배치와 하드웨어 동기화가 필요한 용도에는 한계가 있습니다. 실시간 `--camera`/`--picamera` + `--thermal-serial`을 지원하며, 공통 촬영 시각이 없는 RGB/열화상 녹화 재생의 융합은 거부합니다. 기존 dry-run 기본값과 실출력 보정·활성화 제약은 동일합니다. [점수·옵션·로그·제한 상세](docs/fusion-v3.md)를 확인하세요.

## 실시간 카메라 실행과 노트북에서 보기

코드·카메라 가상환경·Pi의 로컬 `.env`가 이미 설정된 환경을 기준으로 합니다. 아래 `YOUR_…`는 자리표시자이며, 기존 접속 정보로 바꿔 입력합니다. `YOUR_WEB_PORT`는 Pi의 `.env`에 설정된 웹 포트와 동일하게 사용합니다.

### 1. SSH로 Pi에 접속

기존에 사용하던 SSH 접속 방법으로 Pi에 접속합니다. 카메라용 Python 가상환경이 활성화된 터미널을 사용합니다.

### 2. Pi에서 카메라와 웹 서버 실행

프로젝트 상위 폴더에서 실행합니다.

```bash
cd smart-aircon-control
aircon-web --picamera --weights /absolute/path/to/best.pt
```

이 터미널은 실행한 채로 둡니다. 이미 실행 중이라는 안내가 나오면 기존 서버를 사용하고, 재시작할 때만 기존 서버를 먼저 종료합니다.

### 3. 노트북의 새 터미널에서 SSH 터널 연결

```bash
ssh -N -T \
  -p YOUR_SSH_PORT \
  -o PubkeyAuthentication=no \
  -o ExitOnForwardFailure=yes \
  -o ControlMaster=no \
  -o ControlPath=none \
  -L 127.0.0.1:YOUR_WEB_PORT:127.0.0.1:YOUR_WEB_PORT \
  YOUR_SSH_USER@YOUR_SSH_HOST
```

기존 비밀번호 인증 환경 기준입니다. 비밀번호 입력 후 추가 출력 없이 대기하면 터미널을 그대로 둡니다. 페이지 연결 여부는 다음 단계에서 확인합니다.

### 4. 노트북 브라우저에서 확인

`http://127.0.0.1:YOUR_WEB_PORT/`에 접속합니다.

- **실시간 모니터링:** 카메라 영상, 감지 영역·선택 구역, 루버별 목표각과 스케줄러 상태를 확인합니다.
- **수동 제어:** 루버와 각도를 선택한 뒤 **각도 적용**을 누릅니다. 화면 탭 이동만으로 제어 모드가 바뀌지는 않습니다.

카메라 통합 실행은 기본 **dry-run**입니다. 보정을 마친 뒤 `--enable-hardware --live-actuation`으로 실제 루버를 움직입니다([실제 루버 구동과 측정 시험](docs/live-actuation.md)). 정착 각도는 시간 기반 추정값입니다.

종료할 때는 Pi 서버 터미널과 노트북 터널 터미널에서 각각 **Ctrl+C**를 누릅니다.

## 접속 정보 보관

실제 서버 주소·계정·SSH/웹 포트·비밀번호·키는 README와 커밋에 넣지 않습니다. 로컬 `.env`와 접속 정보가 담긴 로그·화면 캡처도 공유하지 않습니다.

터널은 노트북과 Pi의 루프백 주소에만 연결합니다. 이 사용법에는 웹 서버의 외부 공개, SSH 허용 범위 확대, 호스트 키 검증 해제가 필요하지 않습니다.

## 상세 문서

- [최초 설정·코드 교체·로컬 영상 테스트](docs/setup.md)
- [화면·로그·중복 실행 상세](docs/live-console.md)
- [실제 루버 구동·보정·측정 시험 (조립 당일 순서)](docs/live-actuation.md) — `--live-actuation`, `--backend pi-pca9685`, `aircon-calibrate`, `aircon-trial`
- [GPIO 단독 서보 시험과 보정](docs/gpio-bench.md)
- [Arduino 연결: Pi 없이 노트북 + Arduino로 실행](docs/arduino.md) — `--camera`, `--backend arduino`
- [YOLO26n 파인튜닝·최종 테스트·카메라 연결](docs/yolo26-cap.md)
- [오프라인 데모: 영상 → 구역 선정 → 루버 (Pi 없이)](docs/offline-demo.md) — `aircon-demo`
- [알고리즘 v2: 다인 추적·쾌적 기반 조준·지연 최적화](docs/algorithm-v2.md) — `--algorithm yolo26n_v2`, `aircon-eval`, `aircon-thermal`
- [RGB↔열화상 클릭 보정·통합 정책 v3](docs/fusion-v3.md) — `yolo26n_thermal_v3`, 온도·ID 대기 점수, 웹·로그 표시
- [프라이버시: 영상 경계·미리보기 모드·열화상 단독 모드](docs/privacy.md) — `--preview`, `--algorithm thermal_v2`
- [레이더 입력(LD2450)과 센서 비교 시뮬레이션 명세·결과](docs/specs/radar-input.md) — `--algorithm radar_v2`, `aircon-eval --sensor`
- [아키텍처](docs/architecture.md) · [기여 규칙](CONTRIBUTING.md)
