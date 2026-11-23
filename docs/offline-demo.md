# 오프라인 데모: 영상 → 구역 선정 → 루버 (Pi 없이)

`aircon-demo`는 영상 파일 하나를 넣으면 검출 → 다중 추적 → 구역 정책 v2(목표 기반 배분 포함) → 명령 → **실제 스케줄러의 루버 자세 추정**까지 실행합니다.
결과는 발표에 바로 쓸 수 있는 영상과 이미지로 저장됩니다. 하드웨어는 쓰지 않습니다(dry-run).

```bash
# 직접 촬영한 콜라 캡 영상 (파인튜닝 모델이 기본값)
aircon-demo --video clip.mp4 --output runs/demo_caps --objectives docs/examples/objectives_stove.json

# 천장 시점 공개 영상, 사람은 COCO 사전학습 가중치로 검출
aircon-demo --video meeting.mp4 --output runs/demo_people --weights yolo26n.pt --classes person --confidence .3
```

| 출력 파일 | 내용 |
|---|---|
| `demo.mp4` | 왼쪽: 구역·트랙·ROI·열원·회피 구역 오버레이 / 오른쪽: 루버별 **계획(주황 테두리) vs 추정 자세(초록 막대)**, 대상 목록, 지연 |
| `contact_sheet.png` | 균등 간격 4프레임을 모은 이미지 (슬라이드용) |
| `decisions.jsonl` | 프레임별 정책 결정 (`aircon-run`과 같은 형식) |
| `summary.json` | 루버별 개방 시간, 계획 변경 횟수, 처리 지연 p50 |

`aircon-run`, `aircon-web`과 같은 옵션을 모두 받습니다: `--strategy`, `--max-active`, `--objectives`, `--imgsz`, `--no-roi` 등.
`--origin`은 영상 안에서 에어컨 실내기의 위치이고, 천장 어안 카메라라면 영상 중심(`0.5 0.5`)입니다.

## 직접 촬영하기 (권장)

직접 찍은 영상이 가장 좋습니다. 카메라 기하, 콜라 캡 모델, 열원·회피 구역 연출이 모두 실제 시연과 일치합니다.

- **배치**: 카메라를 챔버 천장 중앙에서 수직으로 아래를 보게 고정합니다. 영상 중심 = 실내기 위치입니다.
- **설정**: 1280×720, 10–15 fps, 노출 고정. 한 클립에 30–60초.
- **시나리오** (시뮬레이터 `aircon-eval`과 같은 이름으로 찍으면 결과를 바로 비교할 수 있습니다)
  - `boundary_dwell`: 캡을 S1/S2 경계(영상 오른쪽 위 30°)에 둡니다
  - `occlusion`: 손으로 캡을 0.5초씩 3번 가립니다
  - `multi_3`: 캡 3개를 서로 다른 구역에 둡니다
  - `stove_two_people`: 온수병 옆에 캡 A, 먼 곳에 캡 B를 둡니다. 열원 좌표를 objectives JSON에 넣고, 열화상도 함께 녹화합니다
  - `avoid_crib`: 표식을 회피 구역으로 등록하고, 그 옆에 캡을 둡니다
- 열화상(MLX90640)을 함께 녹화하면 `aircon-thermal`로 병별 냉각 상수 k를 구할 수 있습니다.
- 사람이 나오는 영상을 찍는다면 촬영 동의를 받고, 공유용 결과물은 얼굴이 식별되지 않게 관리합니다.

## 공개 데이터 (보조)

천장 시점 어안 카메라는 **방위각을 그대로 보존**합니다(중심에서 본 각도 = 실제 방향). 그래서 우리 각도 기반 구역 판정을 보정 없이 그대로 쓸 수 있습니다. 왜곡되는 것은 거리뿐입니다.

| 데이터 | 내용 | 용도 | 조건 |
|---|---|---|---|
| [HABBOF](https://vip.bu.edu/projects/vsns/cossy/datasets/habbof/) (BU VIP) | 회의실·실습실, 천장 어안 | 기본 동작 확인 | ODbL/DbCL, 비상업, 논문 인용 |
| [CEPDOF](https://vip.bu.edu/projects/vsns/cossy/datasets/cepdof) (BU VIP) | 교실, 혼잡·가림·저조도 | 다인, 가림, 루버 예산 교대 | ODbL/DbCL, 논문 인용 |
| [WEPDTOF](https://vip.bu.edu/wepdtof/) (BU VIP) | YouTube에서 모은 실제 어안 영상(매장 등) | 대형 공간 질의 대응 | CC BY 4.0, 비상업 |

- 공개 데이터는 수업·비상업 용도로만 씁니다. 발표 자료와 보고서에 출처와 논문을 표시하고, 원본 영상은 저장소에 커밋하지 않습니다.
- 사전학습 COCO 모델은 머리 위에서 본 사람과 유닛 바로 아래 사람을 자주 놓치고, 의자를 사람으로 오검출하기도 합니다. 이 영상은 **입출력 파이프라인 시연용**이고 정확도 평가가 아닙니다.
