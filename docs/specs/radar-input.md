# 구현 명세: 레이더 입력 어댑터와 센서별 시뮬레이션 비교

- 작성: 2026-11-29
- 상태: 구현 중 (이 문서가 기준)
- 관련 문서: [privacy.md](../privacy.md), [algorithm-v2.md](../algorithm-v2.md)

## 1. 목적

열화상(MLX90640, 모듈 약 $36–75)과 카메라는 단가와 사생활 부담이 크다. 판단 로직(추적 → 목표 배분 → 스케줄러)은 센서와 무관하게 좌표만 있으면 동작하므로, 이를 검증하는 두 가지를 만든다.

1. **24 GHz 레이더(HLK-LD2450)를 사람 검출기 자리에 꽂는 입력 어댑터.** 실시간 시리얼과 기록 재생을 모두 지원한다.
2. **시뮬레이터 센서 모델.** 같은 시나리오에 카메라와 레이더 특성을 넣어, 판단 로직이 레이더 관측으로도 성립하는지와 어디서 무너지는지를 수치로 비교한다.

이 작업 범위에서 주장할 수 있는 수준은 다음과 같다.

| 주장 | 근거 수준 |
|---|---|
| 판단 로직이 레이더 좌표 입력으로 동작한다 | 단위 테스트 + 기록 재생 (합성 기록) |
| 레이더 특성(3명 제한, 위치 오차, 시야각, 정지 대상 누락)에서의 성능 | 시뮬레이션 (가정 파라미터, 민감도 포함) |
| 실제 LD2450 모듈에서의 성능 | **없음.** 모듈을 확보해 실측하기 전까지 주장하지 않는다 |

## 2. 범위

**포함**

- LD2450 시리얼 프레임 파서, 장착 자세 변환, 가상 바닥 캔버스, 레이더 검출기, 바닥 좌표 기하
- 레이더 소스 두 종류: 시리얼(실시간), JSONL 재생
- `radar_v2` 알고리즘 등록과 웹 콘솔 CLI 옵션
- 목표 설정(열원, 회피 구역)을 미터 단위로 쓰는 기능 (앱 지도 연동을 가정한 입력 형식)
- 시뮬레이터 `--sensor` 옵션과 센서 모델 4종, 비교 결과 표와 그림

**제외 (후속)**

- 구역 수 변수화(6 → 4 등). 현재 6구역 360° 고정을 유지한다.
- Wi-Fi 감지(IEEE 802.11bf), 앱 지도 API 연동. 미터 단위 목표 설정까지만 만든다.
- 레이더 다중 모듈 융합, 레이더와 카메라 융합.
- 카메라·레이더 판단으로 실제 서보를 구동하는 경로. 기존 dry-run 잠금을 유지한다.

## 3. LD2450 프레임 형식

데이터시트 기준이며, 실제 모듈에서 부호와 바이트 순서를 다시 확인해야 한다(§9 위험).

- 기본 통신 속도 256000 bps, 8N1, 약 10 Hz
- 프레임 30바이트: 헤더 `AA FF 03 00`, 대상 3개 × 8바이트, 꼬리 `55 CC`
- 대상 8바이트(모두 little-endian uint16):

| 오프셋 | 필드 | 단위 | 부호 인코딩 |
|---|---|---|---|
| 0 | x | mm | 최상위 비트 1 = 양수, 0 = 음수, 크기 = 하위 15비트 |
| 2 | y | mm | 같음 |
| 4 | 속도 | cm/s | 같음 |
| 6 | 거리 해상도 | mm | 부호 없음 |

- 8바이트가 모두 0이면 빈 슬롯
- 센서 좌표계: +x = 센서 기준 오른쪽, +y = 센서 정면 방향

파서 동작은 다음과 같다.

- 바이트 스트림에서 헤더를 찾아 30바이트 단위로 자른다.
- 꼬리가 틀리면 그 헤더 위치를 버리고 다음 헤더를 찾는다(재동기화).
- 남은 불완전한 바이트는 다음 호출로 넘긴다.
- `y <= 0`인 대상과, 거리가 `max_range_m`(기본 6 m)를 넘는 대상은 버린다.

## 4. 좌표 변환

### 4.1 장착 자세 `RadarMount`

- 입력: 센서 좌표 `(x_s, y_s)` [m]
- 출력: 실내기 기준 바닥 좌표 `(X, Y)` [m]
  - 실내기 = 원점
  - +X = S1 중심 방향
  - 위에서 볼 때 반시계 방향이 양의 각도 (기존 기하와 같은 규약)
- 파라미터:
  - `position_m = (px, py)`: 실내기 기준 센서 위치
  - `facing_deg`: 센서 정면이 향하는 바닥 방위
- 변환:
  - `r = hypot(x_s, y_s)`
  - `θ = facing_deg − atan2(x_s, y_s)` (센서 오른쪽은 위에서 볼 때 시계 방향이므로 뺀다)
  - `X = px + r·cos θ`, `Y = py + r·sin θ`

### 4.2 가상 바닥 캔버스 `FloorCanvas`

추적기와 오버레이는 픽셀 공간에서 동작하므로, 바닥을 정사각 캔버스로 래스터화한다.

- `extent_m`(기본 6), `px_per_m`(기본 50) → 600 × 600 px, 실내기는 중앙
- `to_px(X, Y) = (W/2 + X·ppm, H/2 − Y·ppm)`, `to_m`은 그 역변환
- 기존 `ImagePolarGeometry(origin=(.5,.5))`와 방위가 같다. 오버레이와 미리보기를 그대로 쓸 수 있다.

### 4.3 바닥 기하 `CanvasFloorGeometry`

- `locate(point_px, size) → (bearing_deg, range_m)`
- `floor(point_px, size) → (X, Y)` [m]

`floor()`가 있으므로 `ObjectiveModel.distance`는 미터로 계산한다. 열원과 회피 구역의 반경도 미터다.

## 5. 검출과 알고리즘

- `RadarScan`: 프레임 이미지 자리에 들어가는 객체
  - `targets`: `[(X_m, Y_m, speed_m_s)]`
  - `shape = (H, W)`
  - `canvas`: 위 캔버스
- `RadarDetector(person_size_m=0.5)`: 대상마다 `Detection`을 만든다.
  - 중심 = `to_px`
  - 상자 = 0.5 m 정사각
  - 점수 = 0.9 (레이더는 신뢰도를 주지 않으므로 고정)
- `build_multi_algorithm('radar_v2', radar=..., objectives=...)`
  - 검출기 = `RadarDetector`, 기하 = `CanvasFloorGeometry`, ROI 끔
  - 추적기 게이트 `max_jump_fraction = 0.8 m / 캔버스 대각선(m)`. 10 Hz에서 프레임당 0.8 m를 넘는 점프는 다른 대상으로 본다.
  - 나머지 정책 파라미터는 기존 v2와 같다.

## 6. 목표 설정을 미터 단위로

`objectives` JSON에 `"units": "m"`을 넣으면 위치(x, y)와 반경을 실내기 기준 미터로 읽는다.

```json
{"units": "m", "mode": "cool", "room_temp_c": 26, "setpoint_c": 24,
 "heat_sources": [{"id": "stove", "x": 1.5, "y": 0.4, "delta_t": 8, "radius": 1.0}],
 "avoid_zones": [{"id": "crib", "x": -1.0, "y": 2.0, "radius": 0.5}]}
```

로드 시 위치를 캔버스 정규화 좌표로 바꾸고, 반경은 미터 그대로 둔다(기하가 미터를 쓰므로). 앱 지도(가구, 주방 위치)를 받는다면 이 형식으로 넘긴다는 가정이다. `units`가 없으면 기존 동작(정규화 이미지 좌표)을 유지한다.

## 7. 소스와 CLI

- `LD2450Source(port, mount, canvas, baudrate=256000)`
  - pyserial로 읽어 파싱하고 `Frame(index, t, RadarScan)`을 낸다.
  - 시각은 첫 프레임 기준 monotonic 초.
- `RadarReplaySource(path, mount, canvas)`
  - JSONL 한 줄 = `{"t": 초, "targets": [[x_mm, y_mm, speed_cm_s], ...]}` (센서 좌표)
  - 테스트, 데모, 실측 기록 재생용
- 웹 콘솔 옵션:
  - `--radar-serial PORT` 또는 `--radar-replay FILE` (기존 소스와 상호 배타)
  - `--algorithm radar_v2`와 반드시 함께. 아니면 오류
  - `--radar-facing-deg`(기본 0), `--radar-position X Y`(기본 0 0)
- 미리보기:
  - 레이더에는 카메라 픽셀이 없다. 회색 캔버스에 1 m 간격 거리 원과 대상 점을 그리고, 그 위에 기존 오버레이를 그린다. 모자이크 모드여도 가릴 픽셀이 없으므로 같은 그림을 낸다.
  - FOV 경계 표시는 후속 작업이다 (장착 정보가 `RadarScan`에 없음).
  - 사생활 상태의 `sensor`는 `radar`로 표시한다.

## 8. 시뮬레이터 센서 모델

시뮬레이터 장면은 1280 × 720 px, 실내기는 중앙이다. 척도는 **100 px = 1 m**로 가정한다. 시나리오 반경 230–300 px는 2.3–3.0 m가 된다.

센서 모델은 참값 위치를 받아 관측(검출 목록)을 만든다.

| 이름 | 대상 수 상한 | 위치 오차 σ | 시야 | 미검출 | 정지 대상 누락 | 오검출 |
|---|---|---|---|---|---|---|
| `camera` | 없음 | 6 px (0.06 m) | 360° | 5% | 없음 | 시나리오 값 (기본 2%) |
| `radar` | 3 (가까운 순) | 0.15 m | 360° (천장형 광각 레이더 또는 여러 모듈 가정) | 5% | 없음 | 2% (다중 경로 허상) |
| `radar_static` | 3 | 0.15 m | 360° | 5% | 정지 대상 프레임당 50% | 2% |
| `radar_wall` | 3 | 0.15 m | 120° (정면 S1, ±60°) | 5% | 없음 | 2% |

- 정지 대상 = 참값 속도 < 0.1 m/s
- 가림 구간(`gaps`)은 카메라와 레이더 모두에 그대로 적용한다. 레이더에 유리한 가정을 하지 않기 위해서다.
- 3명 초과 시 "가까운 순" 선택은 **가정**이다. 실제 모듈의 선택 규칙은 실측으로 확인해야 한다.
- 위 수치(σ, 누락률)는 데이터시트와 사용자 보고를 근거로 잡은 **가정 파라미터**다. 결과는 "이 가정에서"라는 조건부 결과로만 보고한다. `radar_static`이 그 민감도 확인용이다.

CLI: `aircon-eval --sensor camera radar radar_static radar_wall`. 결과 표에 `sensor` 열을 추가하고, `--plot`이면 `sensor_comparison.png`(센서별 직풍과 이웃풍 비율)를 저장한다.

비교에 쓰는 기본 시나리오와 정책:

- `boundary_dwell`, `occlusion`, `multi_3`, `crowd_5` × `v2_direct`
- `stove_two_people` × `v2_objective`
- 시드 5개 평균

## 9. 위험과 확인 항목

| 항목 | 위험 | 확인 방법 |
|---|---|---|
| 부호 인코딩 | 데이터시트 해석 오류 시 좌우·전후가 뒤집힘 | 모듈 앞 1 m 오른쪽에 서서 x > 0 확인 |
| 3명 선택 규칙 | 4명 이상일 때 누가 빠지는지 모름 | 4명 배치 시험 |
| 정지 대상 | 가만히 앉은 사람을 놓칠 수 있음 | 앉아서 1분 기록, 프레임당 검출률 |
| 시야와 거리 | 판매처마다 6 m / 8 m로 다름 | 줄자로 측정 |
| 캔버스 밖 | 6 m 밖 대상 | 파서에서 버림 (§3) |

## 10. 테스트

- 파서
  - 알려진 바이트열 → 좌표와 부호
  - 빈 슬롯
  - 잘린 프레임 이어 붙이기
  - 꼬리 손상 시 재동기화
- 장착 변환
  - `facing 0`: 정면 1 m → (1, 0)
  - `facing 90`: 오른쪽 1 m → (1, 0)
  - 위치 오프셋
- 기하: 캔버스 왕복 변환, 방위와 거리, `floor`
- 알고리즘 종단 시험
  - 재생 소스에서 정지한 사람 1명 → 확정 추적 1개, 기대 구역 선택
  - 미터 단위 열원이 반영됨
- CLI: 레이더 소스와 `radar_v2` 짝 검사
- 시뮬레이터
  - `radar`에서 4명 이상 장면의 관측이 3개 이하
  - `radar_wall` 시야 밖 사람은 관측되지 않음
  - 결과에 `sensor` 키가 있음
- 기존 테스트 전체 통과

## 11. 구현 결과 (2026-11-29)

구현 파일:

- `src/aircon_control/radar.py`: 파서, 장착 변환, 캔버스, 기하, 검출기, 소스, 미터 단위 목표 변환
- `multi_algorithm.build_multi_algorithm('radar_v2', radar=dict(canvas=…, max_jump_m=.8))`
- `privacy.render_radar`
- `web_server`: `--radar-serial`, `--radar-replay`, `--radar-facing-deg`, `--radar-position`
- `simulate.SENSORS`, `aircon-eval --sensor`, 결과의 `sensor`와 `worst_person` 열, `sensor_comparison.png`
- `tests/test_radar.py` (18개). 전체 193개 통과

카메라 모델은 난수 소비 순서를 바꾸지 않아 기존 결과와 같다.

### 비교 실행

```bash
aircon-eval --scenario boundary_dwell occlusion multi_3 crowd_5 --policy v2_direct \
  --sensor camera radar radar_static radar_wall --seeds 5 --output runs/eval_sensors/direct --plot
aircon-eval --scenario stove_two_people --policy v2_objective \
  --sensor camera radar radar_static radar_wall --seeds 5 --output runs/eval_sensors/objective
```

### 결과 (시드 5개 평균, 시뮬레이션 · 근거 수준 C)

`served`는 본인 구역 직풍 비율이고, `worst_person`은 가장 적게 받은 사람의 직풍 비율이다.

| 장면 | 지표 | camera | radar | radar_static | radar_wall |
|---|---|---|---|---|---|
| boundary_dwell (S1/S2 경계) | 서보 이동 배치 수 | 1 | 9.8 | 9.6 | 9.8 |
| boundary_dwell | served | 0.91 | 0.78 | 0.75 | 0.78 |
| occlusion (가림 3회) | served | 0.90 | 0.89 | 0.89 | 0.79 |
| multi_3 (3명) | worst_person | 0.35 | 0.36 | 0.48 | 0.00 |
| crowd_5 (5명) | worst_person | 0.23 | 0.00 | 0.12 | 0.00 |
| stove_two_people (열원 옆 1명 + 먼 1명) | worst_person | 0.29 | 0.29 | 0.26 | 0.00 |

![센서별 송풍 비율](../assets/sensor_comparison.png)

해석:

1. **3명 이하에서는 레이더 입력으로도 카메라와 같은 수준이다.** multi_3, occlusion, stove에서 차이가 시드 변동 범위 안이다.
2. **4명 이상에서는 3명 상한이 공정성을 깨뜨린다.** crowd_5에서 2명이 바람을 전혀 받지 못한다(`served_by_person` 0.0, 0.007). 전체 비율(served+beside 0.65)은 카메라(0.60)보다 높게 나와 평균 지표만 보면 놓친다.
3. **벽걸이 1개(120°)는 뒤쪽 사람을 못 본다.** multi_3, stove에서 worst_person이 0이다. 벽걸이 제품은 원래 앞쪽 반평면만 송풍하므로 이 한계는 제품 형태와 맞물린다.
4. **경계 떨림은 레이더 고유가 아니라 위치 오차 크기 문제다.** 카메라에 σ = 15 px(0.15 m)를 주면 서보 이동이 1 → 10.2로 같은 현상이 난다(σ 6 → 10 → 15 px: 1 → 4.2 → 10.2회). 레이더를 쓰려면 경계 히스테리시스를 위치 오차에 맞춰 다시 잡아야 한다.
5. **정지 대상 누락(50%/프레임)은 추적기 유지 시간 덕에 크게 무너지지 않지만**, crowd_5에서 서보 이동이 15 → 18회로 늘었다.

이 표는 가정 파라미터(§8)에서의 조건부 결과다. 실제 LD2450의 3명 선택 규칙, 정지 대상 처리, 위치 오차는 실측 전까지 주장하지 않는다.

### 후속

- 경계 히스테리시스를 위치 오차 σ에 연동
- 4명 이상: 모듈 2개 이상 융합 또는 카메라 보조 (범위 밖)
- 미리보기 FOV 경계
- 실제 모듈 실측: 정지 1명, 3명, 4명 장면에서 출력 기록 → `RadarReplaySource`로 재생
