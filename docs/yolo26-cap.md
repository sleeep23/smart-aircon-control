# YOLO26n 뚜껑 검출: 데이터 준비 → 파인튜닝 → 앱 연결

기본 검출기를 HSV 색상 규칙에서 학습한 YOLO26n으로 변경했다.
`coke_cap` 한 클래스를 검출하고 그 중심을 기존 `SectorPolicy`에 넘긴다.
6구역 결정·루버 목표각·스케줄러는 기존 로직을 사용한다. 영상 처리와 박스 표시에는 OpenCV를 계속 사용한다.
기본 카메라 경로는 dry-run이며 실제 모터 활성화 범위를 바꾸지 않는다.

## 1. 내일 준비할 데이터: train 6개, val 2개, test 2개

각 영상은 독립적으로 촬영하고 CVAT의 각 Task에서 `Ultralytics YOLO Detection 1.0`으로 내보낸다.
클래스는 정확히 `coke_cap` 하나이다. 같은 영상의 프레임을 서로 다른 split에 섞지 않는다.

| 영상 | 최종 split | 고유 prefix |
|---|---|---|
| clip01 ~ clip06 | train | clip01 ~ clip06 |
| clip07 ~ clip08 | val | clip07 ~ clip08 |
| clip09 ~ clip10 | test | clip09 ~ clip10 |

각 영상마다 기존 [CVAT 데이터 준비 도구](cvat-dataset.md)를 실행한다. 예:

```powershell
.\.venv-data\Scripts\python.exe tools/prepare_cvat_dataset.py --video recordings/coke_cap/raw/clip01.mp4 --labels-zip recordings/coke_cap/annotation_exports/coke_cap_train_01.zip --prefix clip01 --split train
.\.venv-data\Scripts\python.exe tools/prepare_cvat_dataset.py --video recordings/coke_cap/raw/clip07.mp4 --labels-zip recordings/coke_cap/annotation_exports/coke_cap_val_01.zip --prefix clip07 --split val
.\.venv-data\Scripts\python.exe tools/prepare_cvat_dataset.py --video recordings/coke_cap/raw/clip09.mp4 --labels-zip recordings/coke_cap/annotation_exports/coke_cap_test_01.zip --prefix clip09 --split test
```

ZIP 파일명은 실제 다운로드한 이름으로 바꾼다. 10개 영상 각각을 처리한다.
기존 clip01이 시범 데이터라면 새 데이터와 섞지 않는다. 새 폴더를 원하면 준비 도구에
`--output recordings/coke_cap/dataset_final`을 주고, 아래 학습 명령에는
`--data recordings/coke_cap/dataset_final/data.yaml`을 함께 지정한다.
원본과 `sources/*.json`을 포함한 데이터셋을 보존한다.

## 2. 학습용 설치 (Windows PowerShell)

프로젝트 루트에서 실행한다. 기존 `.venv-data`를 사용해도 된다.

```powershell
.\.venv-data\Scripts\python.exe -m pip install -e ".[yolo]"
```

이 단계는 Ultralytics/PyTorch 등 큰 패키지를 설치할 수 있다.
Windows에서도 데이터 준비·학습·최종 테스트·`aircon-run` 오프라인 처리가 가능하다.
현재 웹 서버의 `fcntl` 잠금은 Linux/Pi용이므로 Windows 네이티브 웹 실행은 별도 문제이다.

## 3. 데이터 검사 (학습·모델 다운로드 없음)

```powershell
.\.venv-data\Scripts\python.exe -m aircon_control.training check
```

다음을 검사한다.

- sources 기준 독립 영상 수 train=6, val=2, test=2.
- 원본 영상 SHA256 중복, split 사이 표적 이미지 복사, 누락·중복 프레임.
- 이미지·라벨·source manifest의 파일 대응과 이미지 디코딩.
- class 0과 올바른 박스 좌표, 각 split에 실제 뚜껑 라벨 존재.

명령은 오류가 있으면 학습 전에 중단한다. 박스 위치의 의미적 정확성은 사람이 `previews/`와 CVAT에서 확인해야 한다.
고정 배경에서 독립 촬영한 빈 장면은 동일한 이미지가 나올 수 있으므로, 빈 라벨의 배경 중복은 개수를 안내하고 허용한다.
지금처럼 clip01만 있으면 `Videos not ready: train=1, val=0, test=0`으로 중단하는 것이 정상이다.
실험적으로 다른 구성일 때만 `--expected-videos 3 1 1`처럼 변경한다. 데이터 분할 자체를 자동 변경하지는 않는다.

## 4. YOLO26n 파인튜닝

```powershell
.\.venv-data\Scripts\python.exe -m aircon_control.training train
```

기본값:

| 항목 | 값 |
|---|---|
| 출발 모델 | COCO 사전학습 `yolo26n.pt` |
| epochs / 조기 종료 patience | 100 / 20 |
| 입력 크기 / batch | 960 / 8 |
| workers / seed | 0 / 0 |
| 평가·best.pt 선택 | val만 사용 |
| 출력 | runs/coke_cap/yolo26n/ |

학습 시작 시 사전학습 모델이 없으면 Ultralytics가 다운로드한다. 코드 작성만으로 학습된 모델이 생성되지는 않는다.
GPU를 지정하려면 호환되는 CUDA 지원 PyTorch가 설치된 환경에서 `--device 0`을 붙인다.
GPU가 준비되지 않았으면 기본 자동 선택 또는 `--device cpu`를 사용한다. CPU 학습은 오래 걸릴 수 있다.
메모리가 부족하면 `--batch 4` 또는 `--batch 2`로 줄인다.

```powershell
.\.venv-data\Scripts\python.exe -m aircon_control.training train --device 0 --batch 4
```

고정 환경의 작은 빨간 뚜껑을 위한 초기 설정으로 hue 변경은 끄고, 밝기·채도·기울기·크기 변화는 약하게 적용한다.
mosaic는 기본으로 끈다. 이 설정은 첫 실험의 출발점이며 정확도나 Pi 실시간 속도를 보장하지 않는다.
960보다 640이 빠르지만 작은 뚜껑 정보가 줄 수 있다. 입력 크기를 바꿀 때는 검증 결과와 추론 지연을 함께 비교한다.

기존 실행 폴더는 덮어쓰지 않는다. 새 실험은 `--output runs/coke_cap/experiment02`를 사용한다.
학습 후 핵심 파일은 다음과 같다.

```text
runs/coke_cap/yolo26n/
  weights/best.pt              # val 기준 선택된 모델
  weights/last.pt              # 마지막 학습 시점
  training_data.yaml          # train/val 경로만 전달 (test 제외)
  dataset_audit.json          # 검사 결과·원본 영상 해시
  training_config_used.json   # 학습 옵션·Ultralytics 버전
  training_summary.json       # best.pt 경로·해시·입력 크기
  results.csv                # Ultralytics의 학습/검증 지표
```

테스트 두 영상은 학습·조기 종료·모델 선택에 사용하지 않는다. 학습 명령이 최종 테스트를 자동 실행하지도 않는다.

## 5. 모델 선택이 끝난 뒤 최종 테스트 (별도 명령)

```powershell
.\.venv-data\Scripts\python.exe -m aircon_control.training test --weights runs/coke_cap/yolo26n/weights/best.pt
```

`split=test`로만 평가하며 결과는 `runs/coke_cap/yolo26n_test/test_summary.json`과 Ultralytics 그림에 저장된다.
학습 때 `--imgsz`를 바꿨다면 테스트와 추론에도 같은 값을 지정한다.
최종 테스트를 보고 모델·임계값을 다시 조정했다면 그 테스트는 더 이상 독립적인 최종 평가가 아니다.

## 6. 학습 모델로 저장 영상 처리 (Windows에서도 가능)

```powershell
.\.venv-data\Scripts\python.exe -m aircon_control.pipeline --video recordings/coke_cap/raw/clip09.mp4 --weights runs/coke_cap/yolo26n/weights/best.pt --output runs/coke_cap/replay01
```

표적 검출 결과는 `decisions.jsonl`, 목표각은 `louver_commands.jsonl`에 저장된다.
YOLO 결과는 `detector=yolo26n`, `detection_confidence`, `inference_ms`를 포함한다.
현재 위치가 유효하지 않거나 표적을 놓치면 기존 정책대로 idle 명령을 생성한다.

## 7. Pi 카메라와 웹 대시보드

검증된 카메라 환경에 필요한 YOLO 의존성을 준비하고 `best.pt`를 Pi로 별도 복사한다.
노트북의 `.venv-data` 폴더 자체를 Pi로 복사하지 않는다. 기존 카메라 환경의 NumPy/OpenCV를 무작정 재설치하지 않는다.

```bash
aircon-web --picamera --weights /absolute/path/to/best.pt --imgsz 960 --confidence 0.25 --device cpu
```

기본 알고리즘은 `yolo26n`이다. 별도 `--weights`가 없으면 작업 폴더 기준
`runs/coke_cap/yolo26n/weights/best.pt`를 찾는다.
학습된 파일이 없거나 class가 `coke_cap`이 아니면 카메라를 열기 전에 오류로 중단한다.
COCO 모델이나 색상 검출기로 자동 대체하지 않는다. 웹의 실제 제어 모드는 여전히 수동으로 시작한다.
브라우저에서 자동 모드를 선택하고 `모드 전환`을 눌러야 자동 목표를 적용한다.

OpenCV는 프레임 입출력·박스 표시·JPEG 생성에 사용한다. 기존 색상 규칙은 비교용으로만 명시 선택할 수 있다.

```bash
aircon-web --picamera --algorithm red_cap
```

카메라 관측 유효기간은 `louver_config.json`의 `valid_for_ms`로 정하며 기본값은 1200ms다. Pi의 실제 추론 지연과 화면의 frame age를 확인한다. 이는 최대 1.2초 전 관측을 허용하는 설정이며 추론 속도를 높이지는 않는다. 설정 변경 후 서버를 재시작해야 반영된다.
960 입력이 너무 느리면 검증 후 입력 크기·실행 장치를 조정하거나 별도로 모델을 최적화한다.
TTL을 늘렸다고 실시간 처리가 빨라지는 것은 아니다. 실제 모터 출력은 이번 변경에 포함하지 않는다.

## 참고

- [YOLO26 공식 모델](https://docs.ultralytics.com/models/yolo26/)
- [학습 API](https://docs.ultralytics.com/modes/train/)
- [검증·test split API](https://docs.ultralytics.com/modes/val/)
- [검출 결과와 좌표](https://docs.ultralytics.com/modes/predict/)
