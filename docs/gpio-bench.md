# GPIO 직접 연결: Pi 5 / 단독 서보

## 현재 상태

기본 매핑은 L1→BCM GPIO18(물리 12번), L2~L6 null이다. 전원·GND·신호 배선과 실제 서보 모델은 사진만으로 확정하지 않았다. 이 문서 작성 중 물리 핀을 구동한 적은 없다.

`aircon-web --backend gpio`는 핀에 접근하지 않는 dry-run이다. lgpio를 설치하지 않은 Mac에서도 웹·계획 검증이 가능하다. 미보정 L1은 `blocked_missing_calibration`, L2~L6도 입력·스케줄링하며 `simulated_unmapped`로 기록한다. 이 채널에는 핀을 할당하거나 PWM을 출력하지 않는다. 다른 색 점퍼선이 섞였으면 서보 본체부터 선을 따라 핀을 확인한다.

## 실제 활성화의 사전 조건

- 현장 작업자가 배선·서보 정격·전원·공통 GND를 확인하고 움직임을 관찰할 수 있어야 한다.
- 실제 출력 대상은 L1 한 개로 고정하며 L2~L6 GPIO 매핑은 null이어야 한다. 서보는 루버·줄·팬 부하와 분리된 한 개여야 한다. 이 모드는 생산용 팬 인터록을 대체하지 않는다.
- `gpio_config.json`의 points에 측정한 `{louver_deg, pulse_us}`를 최소 두 점 넣는다. 기본에는 가상의 펄스 보정값을 넣지 않았다.
- 보정점은 louver_config의 해당 루버 min_deg~max_deg를 덮어야 한다. 측정 범위가 좁으면 목표·idle·min/max도 같이 좁힌다.
- 기본 1000~2000µs는 소프트웨어 초기 경계일 뿐, 실제 서보에 검증한 안전 범위가 아니다. 필요하면 측정한 범위로 변경한다.
- 해당 한 채널의 보정이 끝났을 때만 GPIO 설정의 `calibration_verified`를 true로 한다. 다른 루버는 null로 둔다.

현장 확인과 보정이 끝난 뒤에만 다음 명령을 사용한다. 기본 설정으로 실행하면 검증 조건에서 거부되며 GPIO 라이브러리를 열지 않는다.

```bash
aircon-web --backend gpio --gpio-config /path/to/measured-gpio-config.json \
  --louver-config /path/to/measured-louver-limits.json \
  --enable-hardware --bench-servo-only
```

서버 시작은 측정된 idle로 초기 위치 설정을 계획하므로 실제 활성화 시 첫 몇 초부터 움직일 수 있다. 백엔드 생성에서는 GPIO 장치 정보만 확인하며, 핀 점유와 PWM 출력은 최초의 명시적 write까지 하지 않는다. 핀 점유도 전기적 변화가 있을 수 있으므로 무움직임을 보장하는 연결 검사는 아니다.

## GPIO 장치 선택과 PWM

일부 배포판의 gpiozero는 명시한 chip 인자를 내부에서 덮어쓴다. 백엔드는 이 경로 대신 `lgpio`를 직접 사용한다. `gpiochip: null`이면 접근 가능한 장치 중 label이 정확히 `pinctrl-rp1`인 장치를 찾는다. 한 개가 아닐 경우 시작을 거부한다. 숫자를 명시하면 그 장치만 열고 label을 검증한다. 장치 번호는 환경·커널에 따라 달라지므로 공유 설정에는 현장 번호를 고정하지 않는다.

측정된 펄스 p의 duty(%)는 `100 * p / frame_width_us`, 주파수(Hz)는 `1_000_000 / frame_width_us`다. 기본 frame_width는 20000µs(50Hz)다. 종료 시 유효한 주파수를 유지한 채 duty=0으로 정지하고 핀과 장치 핸들을 해제한다. 주파수=0으로 정지하지 않으므로 현장에서 발생한 `bad PWM micros` 호출을 피한다.

이는 소프트웨어 PWM이며 하드웨어 PWM의 정밀도나 떨림 개선을 검증한 변경은 아니다. 사용자 단독 시험에서 움직임은 확인됐지만 떨림·헛돎과 전원 안정성, 실제 개방각 보정은 미해결이다. 보정 검증 플래그를 임의로 켜지 않는다.

## 6채널 입력과 상태

웹 수동 입력은 기존 `{louver: "L1", opening_deg: 30}` 계약을 사용하며 L1~L6 모두 선택 가능하다. 스케줄러의 각도 배열 순서는 `[L1,L2,L3,L4,L5,L6]`다. 선택하지 않은 채널에는 유휴 각도를 요청하므로 L2 모의 조작 중에도 물리 L1에 유휴 복귀가 요청될 수 있다.

`louver_outputs`는 채널마다 `output_mode`, `mapped`, `calibration_ready`, `bcm_pin`, `position_feedback: false`, `last_result`를 제공한다. 배치 로그의 `channel_results`는 채널별 모의 여부·목표각·출력 요청 결과를 기록한다. L1 실출력과 L2 모의 처리가 한 배치에 있어도 구분한다. `writes_performed`는 API 호출 성공 건수이며 위치 도달 확인이 아니다. 정착 각도는 모든 채널에서 추정값이다.

L1도 기본은 모의 실행·보정 대기다. bench 모드는 보정된 L1 수동 출력만 허용한다. 여러 루버와 카메라 자동 구동은 `--live-actuation`([live-actuation.md](live-actuation.md))을 쓴다. Pi 4(`pinctrl-bcm2711`)와 Pi 3(`pinctrl-bcm2835`) 칩도 자동 탐색한다. 다만 서보 6개를 핀으로 직접 돌리면 소프트웨어 PWM이라 떨리므로 Pi 4에서는 `--backend pi-pca9685`를 권장한다.

현재 실제 활성화는 웹 수동 모드에만 허용한다. 프로세스가 내부 생성한 배치에 runtime 권한을 붙여 어댑터로 보내며, 녹화 JSON을 파일에서 실제 출력으로 재생하는 CLI는 제공하지 않는다. API의 각도 입력은 하드웨어 enable을 바꿀 수 없다. 프로그램 예외·정상 종료에서 PWM 자원을 해제하며, 신호 중단이 기구의 원점 복귀를 보장하지는 않는다. 종료는 먼저 idle 복귀를 추정 대기한 뒤 신호를 해제한다. 탭 소실의 1.5초 lease와 독립 스케줄러는 전체 OS·전원 장애를 처리하는 하드웨어 워치독이 아니다.

## GPIO 로그 재생 (dry-run 전용)

```bash
aircon-gpio-adapter --events runs/manual_session/scheduled_events.jsonl \
  --output runs/manual_session/gpio_check.jsonl
```

GPIO 어댑터는 설정 해시가 있는 새 스케줄러 로그를 요구한다. 기존 PCA 채널 보정값은 사용하지 않는다. 기본 웹 로그 이름은 백엔드 공통 `adapter_events.jsonl`로 변경했다.
