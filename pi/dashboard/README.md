# dashboard

보호자용 웹 대시보드. 실시간 판정(`pi/detector/live.py`)을 함께 실행한다. 담당: 노승민

| 파일 | 역할 |
|---|---|
| `server.py` | 실시간 판정 + HTTP 서버(표준 라이브러리만, Pi에서 그대로 실행) |
| `state.py` | 화면에 보여줄 상태 · 기록 · 수신기 통계, 낙상 알림과 재알림 방지(`AlertManager`) |
| `static/index.html` | 화면 (외부 라이브러리 없음, 1초마다 `/api/state` 조회, 휴대폰 화면 대응, 다크 모드) |
| `collect.py` | 화면에서 학습 데이터 수집 (`CollectController`). `pi.collect.record.Recorder`를 그대로 감싸서 CLI 수집과 같은 파일을 만든다 |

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

## 데이터 수집 (화면 맨 아래 "데이터 수집")

대시보드를 켠 채로 수집한다. 수신 소켓은 판정과 같은 것을 쓰므로 `pi.collect.record`를 따로 켜지 않는다.

1. 수신기 표에서 3대가 모두 `연결`인지 확인 (아니면 수집 카드에 경고)
2. 세션 ID(다음 번호가 미리 채워짐) · 수행자 · 배치 · 밴드 · **조건** · 계획을 고르고 `수집 시작`
   - 조건: 기본 · 어두움 · 장애물 · 벽 너머 (`data/PROTOCOL.md` 7절). `meta.json`의 `condition`과 `sessions.csv` 메모 앞 `[dark]` 등으로 남는다
   - 계획: 표준 5분 · 낙상 5회 · 짧은 시험 30초 · 없음(버튼으로만) · 직접 입력
3. 계획대로 라벨이 바뀌고, 카운트다운과 소리(단계 시작 높은 음, 3 · 2 · 1 짧은 음)로 안내한다
4. 언제든 큰 라벨 버튼이나 키보드 `1`~`4` · `0`/스페이스로 덮어쓴다
5. `종료 · 저장` → `data/raw/sessions/<ID>/`에 저장, `data/sessions.csv`에 한 줄. 대시보드를 끄면 녹화 중인 세션은 저장하고 끝낸다

**휴대폰으로 혼자 수집:** 같은 공유기에서 `http://<PC IP>:8000/#collect`를 열면 수집 카드만 보인다. 수행자가 휴대폰을 들고 라벨을 누르거나 소리 안내만 들으면 된다. Windows는 관리자 PowerShell에서 한 번:

```powershell
New-NetFirewallRule -DisplayName "csi-guard dashboard 8000" -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow -Profile Private,Public
```

수집 폴더를 바꾸려면 `--sessions-root` · `--sessions-csv`.

## API
| 경로 | 내용 |
|---|---|
| `GET /api/state` | 현재 스냅샷(JSON). 수집 상태는 `collect` |
| `POST /api/ack` | 낙상 알림 확인 |
| `POST /api/collect/start` | `{session, subject, layout, band, condition, note, plan}` → 수집 시작. 잘못된 입력 400, 이미 수집 중이거나 같은 세션 폴더가 있으면 409 |
| `POST /api/collect/label` | `{"label": "empty" \| "moving" \| "still" \| "fall" \| null}` |
| `POST /api/collect/stop` | 저장하고 결과(길이 · 패킷 수 · 수신기 · 라벨 · 경로) 반환 |

세션 ID는 폴더 이름이 되므로 영문 · 숫자 · `-` · `_` 32자 이내만 받는다.

## 알림
- 확정 상태가 낙상이 되면 알림 1회, `alert_cooldown_s`(60초) 안에는 다시 알리지 않음
- 알림 수단은 `DashboardState(notifiers=[...])`에 함수로 추가 (지금은 콘솔 출력). 보호자 알림 수단(메신저 · 문자 등)이 정해지면 여기에 붙인다
