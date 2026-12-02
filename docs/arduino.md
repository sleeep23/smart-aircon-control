# Arduino 연결: Pi 없이 노트북 + Arduino로 실행

라즈베리파이 대신 **노트북이 카메라·비전·스케줄러를 돌리고, Arduino가 USB 시리얼로 명령을 받아 서보 PWM을 출력**하는 구성입니다.

```
USB 카메라 ─▶ 노트북 (aircon-web: 비전 → 구역 정책 → 스케줄러) ─USB 시리얼─▶ Arduino ─PWM─▶ 서보 (외부 5–6 V 전원)
```

안전 범위는 Pi GPIO 벤치 모드([gpio-bench.md](gpio-bench.md))와 같습니다.

- 기본값은 dry-run입니다. 시리얼 포트를 열지 않습니다.
- 실제 출력은 `--enable-hardware --bench-servo-only`를 명시하고, 측정한 보정값이 있으며, **L1 한 채널만** 매핑된 상태의 **웹 수동 모드**에서만 허용합니다.
- 카메라로 실제 루버를 움직이려면 매핑한 루버를 모두 보정하고 `--enable-hardware --live-actuation`을 씁니다. 순서는 [live-actuation.md](live-actuation.md)를 따릅니다.

## 1. 펌웨어 올리기

1. Arduino IDE에서 [`firmware/aircon_servo_bridge/aircon_servo_bridge.ino`](../firmware/aircon_servo_bridge/aircon_servo_bridge.ino)를 엽니다. 기본 `Servo` 라이브러리를 씁니다.
2. 보드(Uno/Nano)와 포트를 고르고 업로드합니다.
3. 시리얼 모니터(115200, 줄 끝 `\n`)에서 `V`를 입력해 `OK V AIRCON-SERVO 1 1000 2000`이 나오는지 확인합니다.

펌웨어의 안전 동작은 다음과 같습니다.

- 부팅할 때 펄스를 내보내지 않습니다. 첫 `S` 명령을 받아야 그 핀을 attach합니다.
- 허용 범위(1000–2000 µs, 핀 2–13)를 벗어난 값은 잘라서 쓰지 않고 거부합니다(`ERR`).
- **워치독**: 1.5초 동안 유효한 명령이 없으면 모든 서보를 detach합니다(펄스 정지, `WD` 출력). 노트북은 0.5초마다 `H` 하트비트를 보냅니다.

## 2. 배선

| 서보 선 | 연결 |
|---|---|
| 신호 (주황/노랑) | Arduino D9 (`arduino_config.json`의 L1 `pin`) |
| 전원 (빨강) | **외부** 5–6 V 전원 (+). Arduino 5V 핀에 직접 물리지 않습니다 |
| GND (갈색/검정) | 외부 전원 (−) **과 Arduino GND를 공통으로** 연결 |

D0/D1은 USB 시리얼 선이라 쓸 수 없습니다(설정 검증이 거부합니다). 서보 여러 개를 붙일 때는 D3, D5, D6, D9, D10, D11처럼 겹치지 않게 배정합니다.

## 3. 포트 이름 확인

| OS | 예시 |
|---|---|
| macOS | `/dev/cu.usbmodem1101`, `/dev/cu.usbserial-xxxx` (`ls /dev/cu.*`) |
| Windows | `COM3` (장치 관리자 → 포트) |
| Linux | `/dev/ttyACM0`, `/dev/ttyUSB0` |

```bash
python -m pip install -e ".[arduino,vision]"
```

## 4. 실행

**노트북 카메라 + 비전 (전부 dry-run, Arduino 불필요)**

```bash
aircon-web --camera 0 --algorithm yolo26n_v2 --imgsz 640 --backend arduino
```

`--camera`는 OpenCV로 USB 카메라나 노트북 내장 카메라를 엽니다. 번호는 0부터 차례로 시도합니다. 녹화본으로 실행하려면 `aircon-run --camera 0 --seconds 30 --output runs/cam`을 씁니다.

**Arduino로 L1 서보 하나 실제 구동 (수동 웹 벤치 모드)**

1. 서보를 루버와 팬 부하에서 분리하고, 사람이 움직임을 지켜볼 수 있게 합니다.
2. `arduino_config.json`을 복사해 L1의 `points`에 측정한 `{louver_deg, pulse_us}`를 두 점 이상 넣습니다(louver 설정의 min~max를 덮어야 합니다). 측정이 끝났을 때만 `calibration_verified: true`로 바꿉니다.
3. 실행합니다.

```bash
aircon-web --backend arduino --arduino-config /path/to/measured-arduino-config.json \
  --serial-port /dev/cu.usbmodem1101 --enable-hardware --bench-servo-only
```

4. 웹에서 L1 각도를 적용합니다. 화면의 `louver_outputs.L1`에 `arduino_pin`과 `hardware_ready_no_feedback`이 표시됩니다.

- 시리얼 포트를 열면 Arduino가 리셋되므로, 프로그램은 2초를 기다린 뒤 `V`로 펌웨어 버전과 펄스 한계를 확인합니다.
- 펌웨어 한계가 설정 범위보다 좁으면 시작을 거부합니다.
- 종료하거나 예외가 나면 `X`로 서보를 detach하고, 노트북이 멈추면 Arduino 워치독이 펄스를 멈춥니다.
- 펄스가 멈춘다고 기구가 원점으로 돌아가지는 않습니다.

## 프로토콜 (ASCII, `\n`)

| 노트북 → Arduino | 응답 |
|---|---|
| `V` | `OK V AIRCON-SERVO 1 <min_us> <max_us>` |
| `S <pin> <pulse_us>` | `OK S <pin> <pulse_us>` 또는 `ERR pin/range/syntax` |
| `H` | `OK H` |
| `X` | `OK X` (모두 detach) |

`tests/test_arduino_bridge.py`의 `FakeArduino`가 펌웨어 프로토콜을 파이썬으로 그대로 흉내 냅니다. 하드웨어 없이 핸드셰이크, 하트비트, 거부, 수동 벤치 구동 경로를 검증합니다. 실제 보드에서의 동작은 아직 확인하지 않았습니다.
