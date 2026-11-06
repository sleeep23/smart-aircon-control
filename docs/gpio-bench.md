# GPIO 직접 연결: Pi 5 / 단독 서보

## 현재 상태

기본 매핑은 L1→BCM GPIO18(물리 12번), L2~L6 null이다. 전원·GND·신호 배선과 실제 서보 모델은 사진만으로 확정하지 않았다. 이 문서 작성 중 물리 핀을 구동한 적은 없다.

`aircon-web --backend gpio`는 핀에 접근하지 않는 dry-run이다. gpiozero·lgpio를 설치하지 않은 Mac에서도 웹·계획 검증이 가능하다. 미보정 L1은 `blocked_missing_calibration`, 미연결 루버는 `skipped_unmapped`로 기록한다. 다른 색 점퍼선이 섞였으면 서보 본체부터 선을 따라 핀을 확인한다.

## 실제 활성화의 사전 조건

- 현장 작업자가 배선·서보 정격·전원·공통 GND를 확인하고 움직임을 관찰할 수 있어야 한다.
- 서보는 루버·줄·팬 부하와 분리된 한 개여야 한다. 이 모드는 생산용 팬 인터록을 대체하지 않는다.
- `gpio_config.json`의 points에 측정한 `{louver_deg, pulse_us}`를 최소 두 점 넣는다. 기본에는 가상의 펄스 보정값을 넣지 않았다.
- 보정점은 louver_config의 해당 루버 min_deg~max_deg를 덮어야 한다. 측정 범위가 좁으면 목표·idle·min/max도 같이 좁힌다.
- 기본 1000~2000µs는 소프트웨어 초기 경계일 뿐, 실제 서보에 검증한 안전 범위가 아니다. 필요하면 측정한 범위로 변경한다.
- 해당 한 채널의 보정이 끝났을 때만 GPIO 설정의 `calibration_verified`를 true로 한다. 다른 루버는 null로 둔다.

현장 확인과 보정이 끝난 뒤에만 다음 명령을 사용한다. 기본 설정으로 실행하면 검증 조건에서 거부되며 GPIO 라이브러리를 열지 않는다.

```bash
aircon-web --backend gpio --gpio-config /path/to/measured-gpio-config.json \
  --louver-config /path/to/measured-louver-limits.json \
  --enable-hardware --bench-servo-only --port "$WEB_PORT"
```

서버 시작은 측정된 idle로 초기 위치 설정을 계획하므로 실제 활성화 시 첫 몇 초부터 움직일 수 있다. `gpiozero.Servo(initial_value=None)`는 장치 생성 때 기본 중앙 펄스를 보내지 않게 하며, 최초 펄스는 스케줄러의 명시적 이동 배치에서 출력한다. 단순히 GPIO 출력 모드를 설정하는 것도 전기적 변화가 있을 수 있으므로 정상 동작·무움직임을 보장하는 연결 검사는 아니다.

## 구현

Pi 5는 `LGPIOFactory`를 명시한다. 기본은 라이브러리의 gpiochip 선택을 쓰고, OS/라이브러리 조합에 따라 장치가 다르면 `gpiochip` 숫자를 설정한다. 이를 무조건 gpiochip4로 고정하지 않는다. [gpiozero pin factory 공식 문서](https://gpiozero.readthedocs.io/en/stable/api_pins.html)

보간한 펄스 p를 Servo.value = `2*(p-min_pulse)/(max_pulse-min_pulse)-1`로 변환한다. frame_width는 기본 20000µs(50Hz)다. 이는 루버 0~75°를 Servo.value나 서보축 각도로 곧바로 대입하는 방식이 아니다. [Servo 공식 API](https://gpiozero.readthedocs.io/en/stable/api_output.html#servo)

GPIO는 gpiozero/lgpio가 생성하는 PWM이며 정밀 하드웨어 PWM·저지터 동작을 실측한 것이 아니다. 떨림·전원·발열·이동 시간을 현장에서 검증해야 한다. PCA9685를 나중에 사용하려면 기존 백엔드로 전환한다.

현재 실제 활성화는 웹 수동 모드에만 허용한다. 프로세스가 내부 생성한 배치에 runtime 권한을 붙여 어댑터로 보내며, 녹화 JSON을 파일에서 실제 출력으로 재생하는 CLI는 제공하지 않는다. API의 각도 입력은 하드웨어 enable을 바꿀 수 없다. 프로그램 예외·정상 종료에서 PWM 자원을 해제하며, 신호 중단이 기구의 원점 복귀를 보장하지는 않는다. 종료는 먼저 idle 복귀를 추정 대기한 뒤 신호를 해제한다. 탭 소실의 1.5초 lease와 독립 스케줄러는 전체 OS·전원 장애를 처리하는 하드웨어 워치독이 아니다.

## GPIO 로그 재생 (dry-run 전용)

```bash
aircon-gpio-adapter --events runs/manual_session/scheduled_events.jsonl \
  --output runs/manual_session/gpio_check.jsonl
```

GPIO 어댑터는 설정 해시가 있는 새 스케줄러 로그를 요구한다. 기존 PCA 채널 보정값은 사용하지 않는다. 기본 웹 로그 이름은 백엔드 공통 `adapter_events.jsonl`로 변경했다.
