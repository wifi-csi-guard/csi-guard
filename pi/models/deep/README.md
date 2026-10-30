# models/deep

딥러닝 분류. 담당: 노승민

| 파일 | 내용 |
|---|---|
| `cnn.py` | (시간 × 서브캐리어) 진폭을 보는 작은 2D CNN. `fit` / `predict`로 `pi.eval`의 교차검증에 그대로 들어간다 |

## 입력 처리
1. 진폭을 창 평균으로 나눔 (AGC 때문에 절대 크기는 의미가 없다)
2. 서브캐리어마다 시간 평균을 빼서 **변화**만 남김
3. 시간축 4개씩 평균 (100Hz → 25Hz, 학습 약 4배 빠름)

서브캐리어 축은 마지막에 전체 풀링하므로 **서브캐리어 수와 무관**하다. WiFall(52개)로 학습한 가중치를 ESP32-C5 HE20(245개) 데이터에 그대로 이어서 미세조정할 수 있다.

## 실행
```
pip install torch --index-url https://download.pytorch.org/whl/cpu
python -m pi.eval.run_wifall --model cnn                 # 사람 단위 (한 명씩 빼기), CPU 약 8~9분
python -m pi.eval.run_wifall --model cnn --same-person   # 비교용: 같은 사람이 학습·시험에 섞임
```
