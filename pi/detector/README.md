# detector

실시간 상태 판정. 담당: 공동 (1차 구현 노승민)

| 파일 | 역할 |
|---|---|
| `live.py` | 수신 서버 + HELLO + 1초마다 판정. 수신기별 최근 2초 창 → 모델 확률 → 수신기 평균 → 상태 확정 |

## 판정 규칙 (`pi/config.py`의 `DetectorConfig`)
- 1초마다(`hop_s`) 수신기마다 최근 창 하나를 모델에 넣고, 수신기 확률을 평균해 그 순간 라벨을 정한다
- 같은 라벨이 2번 연속(`confirm`) 나와야 표시 상태가 바뀐다. 낙상은 1번(`confirm_fall`)으로 바로 확정 (알림 3초 목표)
- 창에 빈 구간이 10%를 넘으면 그 수신기는 건너뜀(`gap`), 데이터가 2초 안 되면 `warming up`
- 수신기가 모두 끊기면 상태를 비운다
- 재알림 방지 · 보호자 알림은 아직 (대시보드 단계)

## 실행 (하드웨어 없이)
```
python -m pi.models.deep.train                      # WiFall 전체로 학습 → data/models/cnn_wifall.pt (약 1분)
python -m pi.detector.live --log decisions.csv      # 터미널 1
python -m pi.sim.fake_esp --wifall data/raw/wifall/WiFall --rx 1 2 3 --gap 0 --loop   # 터미널 2
```
실제 ESP는 터미널 2 대신 `rx_collector` 펌웨어 보드를 같은 공유기에 켜 두면 된다(HELLO로 찾아옴).

출력 예: `   10.0s | rx1 fall(0.92) | rx2 fall(0.95) | rx3 fall(0.95) | => fall  [4ms]` — 대문자는 상태가 바뀐 순간.

## 주의
- 이 모델은 WiFall 전체로 학습했으므로 가짜 ESP(WiFall 재생) 시연 결과는 **학습 데이터 재생**이다. 성능 수치는 `pi.eval`의 사람 단위 결과를 쓴다
- WiFall(52개)로 학습한 모델이 실제 ESP(245개, 5GHz)에서도 돌아가긴 하지만, 판정 품질은 자체 데이터로 미세조정한 뒤에 의미가 있다
