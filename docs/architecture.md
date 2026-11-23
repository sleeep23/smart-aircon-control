# 인터페이스와 교체 지점

## YOLO26n 검출과 학습

기본 알고리즘은 `yolo26n`이다. `yolo_algorithm.YoloCapAlgorithm`이 학습된 `coke_cap` 박스를
공통 Detection으로 변환하고 기존 SectorPolicy를 사용한다. 이 경로에서는 HSV 검출을 실행하지 않는다.
모델의 클래스·가중치 존재를 시작 시 검증하며 누락 시 색상 검출로 대체하지 않는다.
`--algorithm red_cap`은 기존 색상 검출 비교용이다.
YOLO 결과에는 `heuristic_score` 대신 `detection_confidence`와 `inference_ms`가 포함된다.
`training.py`는 6/2/2 영상 단위 데이터 검증, train/val 파인튜닝, 별도 test 평가를 제공한다.
자세한 실행 절차는 [YOLO26n 안내](yolo26-cap.md)를 참고한다.

## 입력

`sources.Frame(index: int, time_s: float, image: BGR ndarray)`를 사용한다. time_s는 첫 관측 이후 초이며 단조 증가해야 한다. 녹화 입력은 Pi의 호스트 읽기 완료 시각을 재생하고, 없을 때만 명목 FPS로 대체한다. 이 시각은 카메라 노출 시각과 다를 수 있다. 카메라 입력 API는 `sources.py`에 격리했다.

## 알고리즘 플러그인

생성자는 `origin=(0.5,0.5), offset_deg=0`를 받고 `process(frame)`을 제공한다. 아래는 클래스 구조 예시다.

```python
class MyAlgorithm:
    def __init__(self, origin=(.5, .5), offset_deg=0):
        pass

    def process(self, frame):
        return {
            "frame_index": frame.index,
            "time_s": frame.time_s,
            "status": "tracking",
            "selected_sector": "S2",
            "raw_center_px": [100, 200],
            "geometry": "virtual_image_sectors",
            "reason": "custom_policy"
        }
```

좌표·구역 값은 실제 검출·정책 결과를 반환해야 한다. tracking과 현재 유효 중심·확정 구역이 모두 있어야 목표각이 생성된다. waiting/target_lost/center_deadzone 등은 idle이다. 실제 헤드 보정 전에는 virtual geometry 표시를 유지한다. 출력 계약의 단위·상태를 바꾸려면 문서·소비자·테스트를 함께 바꾼다.

## 루버 목표

배열은 항상 `[L1,L2,L3,L4,L5,L6]`, 각도는 닫힘 기준 절대 루버 개방각(deg)이다. 서보축 각도나 이동 증분이 아니다. 기본 60°는 실험용이며 실제 기류에서 검증한 값이 아니다. 구역 번호와 물리 루버 번호는 설정에서 대응시킨다.

## 스케줄러·출력

최신 목표만 저장하며 초기 위치는 unknown이다. 기본 최대 2채널·1초 배치, 2° 데드밴드. TTL은 명령 수신 시점 기준 1200ms다. 카메라 관측도 촬영 시점 기준 1200ms 이내의 결과를 제어에 사용한다. 실시간 입력은 독립 타이머를 사용한다. 1초는 0.12초/60°·서보 최대 120°·부하 여유 3배·정착250ms·통신30ms의 초기 가정이며 물리 최악 시간 보장이 아니다.

HardwareAdapter는 `move_batch.moves`만 해석한다. 다른 이벤트는 실제 이동 확인으로 해석하지 않는다. PCA9685 경로의 진입점은 dry-run이다. GPIO 직접 연결은 별도 GpioAdapter와 gpio_config를 사용하며 미연결 루버를 명시적으로 건너뛴다. 기본 dry-run을 유지하고, 별도의 단일 서보 bench 모드만 명시적 활성화를 지원한다. 팬·루버 부하가 연결된 자동 운전은 지원하지 않는다.

## 수동 웹

웹은 물리 루버 번호를 직접 선택하므로 영상 방향 매핑을 우회한다. 한 루버를 제외한 나머지는 idle_deg다. 현재 별도 ManualController가 같은 LouverScheduler·HardwareAdapter를 사용한다. 수동 목표 lease는 1.5초, 브라우저 heartbeat는 0.5초다. 웹 API는 `/api/session`, `/api/state`, `/api/manual/target`, `/api/manual/heartbeat`, `/api/manual/stop`. POST는 같은 호스트의 세션 토큰을 요구한다. 인터넷 사용자 인증을 구현한 서버가 아니며 loopback/SSH 터널 전용이다.
