# dashboard

보호자용 웹 대시보드. 실시간 판정(`pi/detector/live.py`)을 함께 실행한다. 담당: 노승민

| 파일 | 역할 |
|---|---|
| `server.py` | 실시간 판정 + HTTP 서버(표준 라이브러리만, Pi에서 그대로 실행) |
| `state.py` | 화면에 보여줄 상태 · 기록 · 수신기 통계, 낙상 알림과 재알림 방지(`AlertManager`) |
| `static/index.html` | 화면 (외부 라이브러리 없음, 1초마다 `/api/state` 조회, 휴대폰 화면 대응, 다크 모드) |

## 실행
```
python -m pi.models.deep.train          # 모델이 없으면 먼저 (약 1분)
python -m pi.dashboard                  # http://<PC 또는 Pi IP>:8000
python -m pi.sim.fake_esp --wifall data/raw/wifall/WiFall --rx 1 2 3 --gap 0 --loop   # 하드웨어 없이 시험
```
같은 공유기에 연결된 휴대폰 브라우저에서도 열 수 있다 (Windows는 TCP 8000 방화벽 허용 필요).

## 화면
- 낙상 알림 배너 (확인 누르면 사라짐) · 현재 상태와 지속 시간 · 판정 확률(수신기 평균)
- 최근 5분 상태 흐름 · 수신기별 연결 · 수신 속도 · 손실 · RSSI · 판정 · 기록(상태 변화, 연결/끊김, 알림)

## API
| 경로 | 내용 |
|---|---|
| `GET /api/state` | 현재 스냅샷(JSON) |
| `POST /api/ack` | 낙상 알림 확인 |

## 알림
- 확정 상태가 낙상이 되면 알림 1회, `alert_cooldown_s`(60초) 안에는 다시 알리지 않음
- 알림 수단은 `DashboardState(notifiers=[...])`에 함수로 추가 (지금은 콘솔 출력). 보호자 알림 수단(메신저 · 문자 등)이 정해지면 여기에 붙인다
