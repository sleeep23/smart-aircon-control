# Smart Aircon Control

Pi 카메라 영상과 표식 인식, 구역 선택, 6개 루버 목표각·스케줄러 상태를 확인하는 운영 대시보드입니다.

기본 검출기는 **학습된 YOLO26n 코카콜라 뚜껑 모델**입니다. 먼저 [YOLO26n 학습·실행 안내](docs/yolo26-cap.md)에 따라
train 6개·val 2개·test 2개 영상을 준비하고 파인튜닝하세요. 아직 학습을 실행하지 않았다면 `best.pt`는 없습니다.
기존 색상 검출 비교는 `--algorithm red_cap`으로 명시적으로 선택합니다.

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
- [프라이버시: 영상 경계·미리보기 모드·열화상 단독 모드](docs/privacy.md) — `--preview`, `--algorithm thermal_v2`
- [레이더 입력(LD2450)과 센서 비교 시뮬레이션 명세·결과](docs/specs/radar-input.md) — `--algorithm radar_v2`, `aircon-eval --sensor`
- [아키텍처](docs/architecture.md) · [기여 규칙](CONTRIBUTING.md)
