# 실제 루버 구동과 측정 시험 (조립 당일 순서)

카메라 자동 모드가 실제 루버를 움직이는 `--live-actuation` 모드와, 보정·시험 도구 사용법입니다. 조립이 끝나면 이 순서대로 실행합니다.

```
카메라 ─▶ Pi 4 또는 노트북 (aircon-web: 검출 → 추적 → 목표 배분 → 스케줄러) ─▶ 서보 출력 ─▶ 루버 L1–L6
                                                                     ├ pi-pca9685: Pi I2C → PCA9685 (권장, Pi 4)
                                                                     ├ arduino:    USB 시리얼 → Arduino
                                                                     └ gpio:       Pi 핀 직접 (소프트웨어 PWM, 떨림 있음)
```

## 출력 범위 두 가지

| 플래그 | 움직이는 루버 | 명령 출처 | 용도 |
| --- | --- | --- | --- |
| `--bench-servo-only` | L1 한 개 (나머지는 null이어야 함) | 웹 수동만 | 부하 없는 서보 1개 시험 |
| `--live-actuation` | 서보 맵에 핀/채널이 있고 측정 보정점이 있는 모든 루버 | 웹 수동 + 카메라 자동 | 조립 후 실측 |

공통 조건: `--enable-hardware`를 명시하고, 서보 맵(`pca_servo_config.json` / `arduino_config.json` / `gpio_config.json`)의 `calibration_verified`가 true이며, 매핑된 루버마다 측정한 `points`가 있어야 합니다. 조건이 하나라도 빠지면 시작을 거부합니다. 맵에서 `null`로 둔 루버는 계속 모의로 처리됩니다.

안전 동작은 기존과 같습니다.

- 동시 이동은 `max_simultaneous_moves`(기본 2)개까지입니다. 시작 직후 첫 배치는 위치를 모르는 루버를 닫힘(idle)으로 보냅니다.
- 카메라가 멈추거나 `valid_for_ms`(1.2 s) 넘게 새 판단이 없으면 모든 루버를 idle로 되돌립니다.
- 종료하거나 예외가 나면 idle 복귀를 추정 대기한 뒤 펄스를 끊습니다. Arduino는 1.5 s 워치독으로 펄스를 멈춥니다. Pi 쪽 GPIO·PCA9685에는 별도 하드웨어 워치독이 없습니다.
- 펄스를 끊어도 루버가 스스로 닫히지는 않습니다. 위치 피드백이 없어서 화면의 각도는 시간 기반 추정값입니다.
- `louver_config.json`의 `direction_mapping_calibrated`가 false여도 실행은 됩니다. 화면 상태에 그대로 표시되니, 4단계를 마친 뒤 true로 바꿉니다.

## 0. 설치 (Pi 4)

```bash
python -m pip install -e ".[vision,hardware]"   # PCA9685 (Adafruit Blinka + PCA9685)
python -m pip install -e ".[vision,arduino]"    # Arduino를 쓸 때
python -m pip install -e ".[vision,gpio]"       # Pi 핀 직접 구동을 쓸 때
```

`raspi-config`에서 I2C를 켜고 `i2cdetect -y 1`에 `0x40`이 보이는지 확인합니다. Pi 4의 GPIO 칩(`pinctrl-bcm2711`)도 이제 자동으로 찾습니다.

## 1. 배선 점검 (서보 연결 전)

- 서보 전원은 **외부 5 V**(SG90 6개, 3 A 이상 권장)를 PCA9685 V+ 단자(또는 서보 전원 레일)로 넣습니다. Pi의 5 V 핀에서 서보 전원을 끌어오지 않습니다.
- Pi(또는 Arduino) GND와 서보 전원 GND를 공통으로 연결합니다. 전원선에 퓨즈를 넣습니다.
- PCA9685 VCC는 Pi 3.3 V, SDA/SCL은 Pi 3/5번 핀입니다.

## 2. 루버별 보정 (`aircon-calibrate`)

루버 하나에만 펄스를 보내며 닫힘과 최대 개방의 펄스를 찾습니다. 입력 파일은 고치지 않고 `--output`에 사본을 씁니다.

```bash
aircon-calibrate --backend pi-pca9685 --louver L1 --output calib/pca_servo_config.json
# 다음 루버는 앞에서 만든 파일에서 이어서
aircon-calibrate --backend pi-pca9685 --config calib/pca_servo_config.json --louver L2 --output calib/pca_servo_config.json
```

프롬프트에서 `1500`처럼 펄스를 보내고, `+`/`-`로 미세 조정하고, `p 0`(닫힘)과 `p 75`(최대 개방)로 기록한 뒤 `w`로 저장합니다. 기록 범위는 `louver_config`의 `min_deg`–`max_deg`(기본 0–75°)를 덮어야 합니다. 서보 소음(멘토 질문)도 이때 휴대폰 소음계 앱으로 정지·구동 중 dB를 적어 둡니다.

여섯 개를 모두 기록했으면 파일의 `calibration_verified`를 직접 true로 바꿉니다.

## 3. 수동 구동 확인 (팬 켜고)

```bash
aircon-web --backend pi-pca9685 --pca-servo-config calib/pca_servo_config.json \
  --enable-hardware --live-actuation
```

웹 수동 화면에서 L1–L6을 하나씩 열고 닫아 보며, 팬 부하에서도 끝까지 열리는지 봅니다. 안 열리면 `scheduler_config.json`의 `load_time_multiplier`를 늘립니다.

## 4. 방향 매핑 확인

사람이 구역 S1–S6에 차례로 서서, 화면의 선택 구역과 실제로 열린 루버가 같은지 확인합니다. 다르면 `louver_config.json`의 `sector_to_louver` 또는 `--offset-deg`를 고치고, 맞으면 `direction_mapping_calibrated`를 true로 바꿉니다.

## 5. 카메라 자동 구동

```bash
aircon-web --picamera --algorithm yolo26n_v2 --imgsz 320 \
  --backend pi-pca9685 --pca-servo-config calib/pca_servo_config.json \
  --enable-hardware --live-actuation
```

웹에서 자동 모드로 바꾸면 카메라 판단으로 루버가 움직입니다. 노트북 + Arduino라면 `--camera 0 --backend arduino --arduino-config ... --serial-port ...`로 바꿉니다.

## 6. 측정 시험 (`aircon-trial`)

`aircon-web`이 자동 모드로 돌고 있는 상태에서 다른 터미널에서 실행합니다. 매 회차 대상을 위치에 두고 Enter를 누르면, 그 순간부터 `--window-s`(기본 5 s) 동안 `/api/state`를 읽어 기록합니다.

```bash
# 검증 1: 인식 (위치 3곳 × 10회, S4에 헤어드라이어 같은 열원)
aircon-trial --kind recognition --positions S1 S3 S5 --repeats 10 --distractor S4 --output runs/trial_recognition

# 검증 2: 응답 시간 + 송풍 지향 (회차마다 풍속계 값을 입력)
aircon-trial --kind direction --positions S1 S3 S5 --repeats 10 --anemometer --output runs/trial_direction
```

| 기록 | 의미 |
| --- | --- |
| `detect_s` | Enter 후 그 구역이 처음 선택된 시각 |
| `command_s` | Enter 후 그 구역 루버를 여는 이동 명령이 처음 나간 시각 |
| `settled_s` | 그 이동이 끝났다고 스케줄러가 추정한 시각 (피드백 없음) |
| `recognized` | `detect_s` ≤ `--success-s`(기본 1 s) |
| `responded` | `settled_s` ≤ `--response-s`(기본 3 s) |
| `confused` | 창 안에서 열원 구역(`--distractor`)이 한 번이라도 선택됨 |
| `directed` | 표적 풍속 > 반대 구역 풍속 × `--min-wind-ratio`(기본 1.0) |

결과는 `trials.csv`(회차마다 즉시 저장)와 `summary.json`(성공률, 지연 중앙값·p90·최대, 목표 통과 여부)입니다. 목표치는 `--target-recognition 0.9 --target-confusions 1 --target-response 0.9 --target-direction 0.8`이 기본이고 바꿀 수 있습니다. t0가 사람의 Enter라 약 0.2 s 오차가 있습니다. 인식 시험은 루버 없이 dry-run에서도 할 수 있습니다. 이때 `command_s`·`settled_s`는 실제 동작이 아니라 스케줄러 추정이라고 출력에 표시됩니다.

## 7. 냉각 (검증 3)

온수 PET병을 표적·대조 구역에 두고 표적 루버를 연 채 5분간 열화상을 녹화한 뒤 `aircon-thermal`로 두 병의 온도 곡선과 냉각 속도를 비교합니다.
