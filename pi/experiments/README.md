# experiments

최종 보고용 실험 도구. 담당: 김승제. 결과는 `data/processed/experiments/`(Git 제외)에 저장.

| 도구 | 하는 일 | 실행 |
|---|---|---|
| `camera_baseline.py` | 같은 세션을 휴대폰으로 촬영한 영상에서 MediaPipe Pose로 낙상 판정(몸통이 1초 안에 화면 높이 15% 이상 내려가고, 이후 1초 이상 수평에 가까움). 사람이 안 보이면(어두움 · 가림) 판정 불가 | `python -m pi.experiments.camera_baseline 영상.mp4 --session <세션 폴더> --offset <세션 시작 시각(영상 초)>` |
| `fresnel_sim.py` | 다중경로 · 프레넬 모델로 수신기별 예상 민감도(넘어지기 · 천천히 눕기 · 걷기)와 바닥 민감도 지도, 실측 순위와 비교 | `python -m pi.experiments.fresnel_sim [--geometry g.json] [--session S108 폴더]` |
| `replay_check.py` | 녹화 세션을 실시간 판정 코드에 그대로 재생(시뮬레이션 시계): 오프라인 평가와의 일치율, 낙상 탐지 · 오탐, 알림 지연 | `python -m pi.experiments.replay_check <세션 폴더...>` |
| `report.py` | 표 1 수신기 결합(1 · 2 · 3대) 탐지율 · 오탐률과 목표 달성 여부, 표 2 조건별 Wi-Fi vs 카메라 | `python -m pi.experiments.report S108 S109 ... --camera data/processed/experiments/camera.jsonl` |

채점(`pi/experiments/__init__.py`): 낙상 구간 시작 0.5초 전 ~ 끝 3.5초 뒤 안의 판정은 탐지, 그 밖은 오탐. Wi-Fi와 카메라 같은 기준.

카메라 촬영: 휴대폰 녹화를 먼저 시작하고, 카메라에 보이는 곳에서 수집 시작을 누른다(그 영상 시각이 `--offset`). 설치: `pip install mediapipe` (`[camera]`), 모델 파일은 처음 실행 때 `data/models/`로 받는다.

## 첫 결과 (S108)
- 수신기 결합: 1대 평균 오탐 24% → 3대 6%(73% 감소), 탐지 100% — 목표(탐지 ≥ 90%, 오탐 ≤ 1대 평균의 절반) 달성
- 재생 검증: 낙상 6/6, 오탐 2, 알림 지연 사건 끝 뒤 약 4.7초(신호음 뒤 약 7.3초). 재생으로 실시간 코드의 초반 오탐(기준값이 쌓이기 전)을 찾아 30초 보정 구간을 추가함(오탐 6 → 2)
- 프레넬 모델: 단순 1회 반사 모델은 실측 수신기 순위와 다름. 패킷 정규화가 신호선 근처(경로 차이가 작은) 반사 변화를 지우는 성질을 보여 줌 — 실제 배치 좌표를 넣어 다시 비교 필요
