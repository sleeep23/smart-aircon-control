# CVAT 라벨 ZIP과 원본 영상으로 학습 데이터 만들기

이 도구는 단일 클래스 `coke_cap`의 뚜껑 검출용이다. 학습이나 모터 제어는 실행하지 않는다.
Windows에서도 독립 실행할 수 있으며 Linux용 웹 서버를 설치하거나 실행할 필요가 없다.

## 준비물

현재 학습 구성은 **train 6개·val 2개·test 2개**이다.
학습·앱 연결은 [YOLO26n 안내](yolo26-cap.md)를 따른다.

- CVAT에 업로드했던 바로 그 원본 영상. 자르거나 회전·리사이즈·재인코딩한 사본을 사용하지 않는다.
- **각 Task 상세 화면 → Actions → Export task dataset**에서 다운로드한 ZIP.
- 내보내기 형식은 **Ultralytics YOLO Detection 1.0**. Save images를 끈 라벨 전용 ZIP도 가능하다.
- Project 전체 내보내기는 사용하지 않는다. Project 내보내기의 프레임 번호에는 Task별 오프셋이 붙을 수 있다.
- 클래스는 `coke_cap` 하나, ID는 0이다. Detection Track/Segmentation 형식은 지원하지 않는다.

CVAT Task 영상 내보내기의 `frame_000015.txt`는 원본의 **0부터 시작하는 15번 프레임**에 대응한다.
Frame step이 이미 번호에 반영되어 있으므로 15를 다시 곱하지 않는다.
예를 들어 Frame step 15, Start frame 0이면 보통 0, 15, 30, ...을 추출한다.
Start frame이 달라도 ZIP에 적힌 원본 프레임 번호를 그대로 사용한다.

## 1. 파일 배치

프로젝트 폴더를 기준으로 다음처럼 원본과 ZIP을 보관한다. ZIP은 풀지 않아도 된다.

```text
recordings/coke_cap/
  raw/
    clip01.mp4
    clip02.mp4
    clip03.mp4
    clip04.mp4
    clip05.mp4
    clip06.mp4
    clip07.mp4
    clip08.mp4
    clip09.mp4
    clip10.mp4
  annotation_exports/
    coke_cap_train_01.zip
    coke_cap_train_02.zip
    coke_cap_train_03.zip
    coke_cap_train_04.zip
    coke_cap_train_05.zip
    coke_cap_train_06.zip
    coke_cap_val_01.zip
    coke_cap_val_02.zip
    coke_cap_test_01.zip
    coke_cap_test_02.zip
```

`recordings/`는 현재 `.gitignore`에 포함된다. 원본·라벨·생성 이미지를 Git에 넣지 않는다.

## 2. 실행 환경 (Windows PowerShell)

Python 3.11 이상이 필요하다. `py --version`으로 먼저 확인한다.
`No installed Pythons found`가 나오면 Python 설치 후 터미널을 새로 열어 다시 확인한다.

프로젝트 루트의 VS Code 터미널에서 다음을 실행한다. 기존 `.venv-data`가 있으면 생성 단계는 생략한다.
환경 활성화 없이 실행하므로 PowerShell 실행 정책을 바꿀 필요가 없다.

```powershell
py -3 -m venv .venv-data
.\.venv-data\Scripts\python.exe -m pip install opencv-python-headless PyYAML
```

## 3. 영상별 실행

아래 파일명은 예시다. 다운로드한 실제 파일명과 다르면 파일명을 맞추거나 명령 인자를 수정한다.
각 영상마다 고유한 `--prefix`를 지정한다. `--split`은 CVAT ZIP 안의 이름과 상관없이 최종 목적지를 정한다.

```powershell
.\.venv-data\Scripts\python.exe tools/prepare_cvat_dataset.py --video recordings/coke_cap/raw/clip01.mp4 --labels-zip recordings/coke_cap/annotation_exports/coke_cap_train_01.zip --prefix clip01 --split train
.\.venv-data\Scripts\python.exe tools/prepare_cvat_dataset.py --video recordings/coke_cap/raw/clip02.mp4 --labels-zip recordings/coke_cap/annotation_exports/coke_cap_train_02.zip --prefix clip02 --split train
.\.venv-data\Scripts\python.exe tools/prepare_cvat_dataset.py --video recordings/coke_cap/raw/clip03.mp4 --labels-zip recordings/coke_cap/annotation_exports/coke_cap_train_03.zip --prefix clip03 --split train
.\.venv-data\Scripts\python.exe tools/prepare_cvat_dataset.py --video recordings/coke_cap/raw/clip04.mp4 --labels-zip recordings/coke_cap/annotation_exports/coke_cap_train_04.zip --prefix clip04 --split train
.\.venv-data\Scripts\python.exe tools/prepare_cvat_dataset.py --video recordings/coke_cap/raw/clip05.mp4 --labels-zip recordings/coke_cap/annotation_exports/coke_cap_train_05.zip --prefix clip05 --split train
.\.venv-data\Scripts\python.exe tools/prepare_cvat_dataset.py --video recordings/coke_cap/raw/clip06.mp4 --labels-zip recordings/coke_cap/annotation_exports/coke_cap_train_06.zip --prefix clip06 --split train
.\.venv-data\Scripts\python.exe tools/prepare_cvat_dataset.py --video recordings/coke_cap/raw/clip07.mp4 --labels-zip recordings/coke_cap/annotation_exports/coke_cap_val_01.zip --prefix clip07 --split val
.\.venv-data\Scripts\python.exe tools/prepare_cvat_dataset.py --video recordings/coke_cap/raw/clip08.mp4 --labels-zip recordings/coke_cap/annotation_exports/coke_cap_val_02.zip --prefix clip08 --split val
.\.venv-data\Scripts\python.exe tools/prepare_cvat_dataset.py --video recordings/coke_cap/raw/clip09.mp4 --labels-zip recordings/coke_cap/annotation_exports/coke_cap_test_01.zip --prefix clip09 --split test
.\.venv-data\Scripts\python.exe tools/prepare_cvat_dataset.py --video recordings/coke_cap/raw/clip10.mp4 --labels-zip recordings/coke_cap/annotation_exports/coke_cap_test_02.zip --prefix clip10 --split test
```

기존 파일을 덮어쓰지 않으며, 같은 영상을 다른 split에 중복 사용하는 것도 차단한다.
다시 만들 때는 `--output recordings/coke_cap/dataset_v2`처럼 새로운 출력 폴더를 지정해 10개 영상을 모두 처리한다.

## 4. 結果確認

```text
recordings/coke_cap/dataset/
  data.yaml
  images/train/clip01_frame_000015.jpg  # 박스 없는 원본 이미지
  labels/train/clip01_frame_000015.txt  # 대응하는 정답 좌표
  images/val/...
  labels/val/...
  images/test/...
  labels/test/...
  previews/clip01_frame_000015.jpg     # 확인용: 녹색 박스 포함
  sources/clip01.json                 # 원본·프레임 번호·분할 기록
```

`previews/`에는 영상별 처음·중간·마지막 확인 이미지가 생성된다.
**녹색 박스가 뚜껑을 감싸는지 확인한다.** 어긋나면 학습하지 말고 원본 영상과 Task ZIP이 맞는지 확인한다.
회전 정보나 영상 디코더 차이가 의심되면 CVAT의 같은 번호 프레임과도 비교한다.
확인 이미지는 학습에 섞지 않는다. 학습에는 `images/`와 `labels/`를 사용한다.

ZIP에 명시된 프레임만 출력한다. 이미지 목록에 있고 라벨이 없는 프레임은 빈 라벨의 배경 이미지가 된다.
목록과 라벨에 없는 프레임을 임의로 배경 처리하지 않는다. 누락된 표적은 CVAT에서 확인해야 한다.
몇 장의 확인 이미지만 보는 것은 전체 라벨 검사를 대신하지 않는다.

`data.yaml`에는 이 PC의 절대 경로가 들어간다. Colab이나 다른 PC로 옮기면 `path`를 수정한다.
이 도구는 데이터 준비까지만 수행한다. YOLO 학습과 앱 연결은 별도 단계이다.

## 도구 테스트

```powershell
.\.venv-data\Scripts\python.exe -m unittest discover -s tests -p test_prepare_cvat_dataset.py -v
```

## 참고 자료

- [CVAT Ultralytics YOLO 형식](https://docs.cvat.ai/docs/dataset_management/formats/format-yolo-ultralytics/)
- [CVAT Task의 프레임 이름과 원본 번호 대응 구현](https://github.com/cvat-ai/cvat/blob/develop/cvat/apps/dataset_manager/bindings.py)
