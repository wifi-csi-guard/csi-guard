# eval

시간 창 데이터셋, 사람 단위 분할, 평가 지표. 특징 기반 모델과 딥러닝이 **같은 분할 · 같은 지표**로 비교되도록 공용으로 쓴다. 담당: 노승민

| 파일 | 역할 |
|---|---|
| `../dsp/window.py` | 리샘플링된 기록 → 고정 길이 시간 창, 구간 라벨 → 창 라벨 |
| `dataset.py` | 여러 기록 → `WindowSet`(x, y, person, clip), 저장/불러오기 |
| `split.py` | 사람 단위 분할: 한 명씩 빼기, k-fold, 고정 홀드아웃. 한 사람이 학습 · 시험 양쪽에 들어가면 오류 |
| `metrics.py` | 정확도, 낙상 탐지율, 오탐률(낙상 아닌 창을 낙상으로 판정한 비율), 혼동 행렬, 목표치 비교 |
| `evaluate.py` | 교차검증. 모델은 `fit(x, y)` · `predict(x)`만 있으면 된다 (특징 추출은 모델 안에서) |
| `baseline.py` | 동작 확인용 최소 기준선(진폭 통계 + 최근접 중심). 프로젝트 모델이 아니다 |
| `run_wifall.py` | WiFall 창 분할 + 사람 단위 교차검증 실행 |

## 실행

```
python -m pi.eval.run_wifall                    # 한 명씩 빼기 (10 folds)
python -m pi.eval.run_wifall --kfold 5          # 사람 5묶음
python -m pi.eval.run_wifall --window 1.5 --overlap 0.5
python -m pi.eval.run_wifall --model cnn         # 딥러닝 (torch 필요)
python -m pi.eval.run_wifall --same-person       # 비교용: 클립 단위 분할, 같은 사람이 양쪽에 섞임
```

창은 `data/processed/`에 캐시된다(Git 제외). 설정값은 `pi/config.py`의 `WindowConfig` · `EvalTargets` · `LABELS`.

## 모델 연결

```python
class MyModel:
    def fit(self, x, y): ...      # x: complex64 (창 수, 샘플 수, 서브캐리어 수), y: 라벨 문자열
    def predict(self, x): ...     # -> 라벨 문자열 배열

res = cross_validate(ws, MyModel, leave_one_group_out(ws.person))
print(format_report(res.total))
```

## 주의

- 한 `WindowSet` 안의 서브캐리어 수는 같아야 한다. WiFall(52개)과 ESP32-C5 HE20(245개)을 섞으려면 모델 입력 형태를 먼저 정한다.
- WiFall은 ID2 한 명이 창의 68%를 차지한다. 합산 결과는 ID2 영향이 크므로 사람별 결과도 함께 본다.
- WiFall의 sit / stand는 앉기 · 일어서기 **동작**이라 우리 '정지'와 다르다. 정지 성능은 자체 데이터로 판단한다.
