# dashboard

WiFi Care 웹 대시보드. 실시간 판정(`pi/detector/live.py`)을 함께 실행한다. 담당: 노승민
**설치 순서는 [`docs/SETUP.md`](../../docs/SETUP.md).**

| 파일 | 역할 |
|---|---|
| `server.py` | 실시간 판정 + HTTP 서버(표준 라이브러리만, Pi에서 그대로 실행) |
| `state.py` | 화면에 보여줄 상태 · 기록 · 수신기 통계, 낙상 알림과 재알림 방지(`AlertManager`), 보호자 조치 저장 |
| `devices.py` | 장치 등록(이름 · 공간), 빈 방 캘리브레이션(낙상 감지기 기준값으로 전달), 재실 / 퇴실 |
| `notify.py` | 보호자 휴대폰 알림 (ntfy) |
| `ble_setup.py` | 수신기 Wi-Fi 설정을 블루투스로 (ESP BLE Provisioning 프로토콜, security 1). extra `ble` (bleak · cryptography) |
| `collect.py` | 화면에서 학습 데이터 수집 (`CollectController`). `pi.collect.record.Recorder`를 그대로 감싸서 CLI 수집과 같은 파일을 만든다 |
| `csi_preview.py` | 신호 점검 화면용: 수신기별 최근 10초 진폭을 시간 · 서브캐리어로 묶어 작게 보냄 |
| `static/index.html` | 화면 (1초마다 `/api/state` 조회, 휴대폰 화면 대응, 밝은 테마) |

재학습 루프는 `pi/models/feature/learn.py` (세션 저장 · 보호자 조치 때 자동 실행).

## 실행
```
python -m pi.dashboard                  # http://<PC 또는 Pi IP>:8000
python -m pi.sim.fake_esp --wifall data/raw/wifall/WiFall --rx 1 2 3 --gap 0 --loop   # 하드웨어 없이 시험
```
같은 공유기에 연결된 휴대폰 브라우저에서도 열 수 있다 (Windows는 TCP 8000 방화벽 허용 필요).

## 화면 (왼쪽 메뉴, 주소 끝 `#status` 등)
낙상 알림 팝업(응급 확인 / 오탐지)은 모든 화면 위에 뜬다.

| 화면 | 주소 | 내용 |
|---|---|---|
| 실시간 관제 | `#status` | 현재 상태 · 재실 · 수신기 · 오늘 낙상 알림 · 실시간 모델, 판정 그림, 실시간 움직임 그래프 |
| 기록 | `#alerts` | 낙상 기록과 보호자 조치(나중에 고칠 수 있음), 전체 이벤트 타임라인(종류별 필터) |
| 장치 설정 | `#devices` | 수신 통계, 장치 표 · 상세, 장치 추가 → 60초 빈 방 캘리브레이션 |
| 알림 설정 | `#notify` | ntfy 토픽 · 테스트 알림, 휴대폰 알림 미리보기, 발송 기록 |
| 신호 점검 | `#signal` | 수신기별 진폭 히트맵 + 움직임 지수, 수신기 표 |
| 데이터 수집 | `#collect` | 아래 "데이터 수집" |
| 모델 학습 | `#model` | 교차검증 성능, 학습 곡선, 모델 버전 기록, 지금 학습 · 자동 학습 |

신호 점검 화면은 대시보드가 UDP 5005를 잡은 채로 신호를 보여 주므로, 대시보드를 켠 동안 `csi_live.py --udp`를 따로 켤 필요가 없다 (둘은 같은 포트라 동시에 못 켠다).

## 데이터 수집 (수집 탭)

대시보드를 켠 채로 수집한다. 수신 소켓은 판정과 같은 것을 쓰므로 `pi.collect.record`를 따로 켜지 않는다.

1. 시작 전 점검에서 3대 연결 · 수신 속도 · 손실이 모두 초록인지 확인
2. 세션 ID(다음 번호가 미리 채워짐) · 수행자 · 배치 · 밴드 · **조건** · 계획을 고르고 `수집 시작`
   - 조건: 기본 · 어두움 · 장애물 · 벽 너머 (`data/PROTOCOL.md` 7절). `meta.json`의 `condition`과 `sessions.csv` 메모 앞 `[dark]` 등으로 남는다
   - 계획: 표준 5분 · 낙상 5회 · 짧은 시험 30초 · 없음(버튼으로만) · 직접 입력
3. **녹화 중 화면이 "지금 할 일"을 크게 보여 준다** (예: "모두 방 밖으로 나가세요" → "방 안을 자유롭게 움직이세요" → "의자에 앉아 가만히" → "매트 쪽으로 걸어가세요" → "지금 매트 위로 넘어지세요!" → "넘어진 채로 누워 있으세요"). 남은 초, 다음 할 일, 전체 진행 막대, 단계 목록이 함께 나오고, **음성 안내**가 새 할 일을 읽어 주고, 넘어지기 직전에는 삐 · 삐 · 삐 → 넘어지는 순간 긴 삐가 난다(라벨 경계에 맞춰 예약). 체크박스 하나로 끈다. 라벨은 계획대로 자동으로 바뀐다
4. 언제든 큰 라벨 버튼이나 키보드 `1`~`4` · `0`/스페이스로 덮어쓴다
5. `종료 · 저장` → Drive 팀 폴더 `X:\내 드라이브\csi-guard-data\sessions\<ID>\`에 저장, 같은 폴더 `sessions.csv`에 한 줄 (Drive가 없으면 `data/raw/sessions/`, 화면에 빨갛게 표시). 대시보드를 끄면 녹화 중인 세션은 저장하고 끝낸다

**휴대폰으로 혼자 수집:** 같은 공유기에서 `http://<PC IP>:8000/#collect`를 열면 수집 탭이 열린다. 수행자가 휴대폰을 들고 라벨을 누르거나 소리 안내만 들으면 된다. Windows는 관리자 PowerShell에서 한 번:

```powershell
New-NetFirewallRule -DisplayName "csi-guard dashboard 8000" -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow -Profile Private,Public
```

Drive 폴더는 `X:\내 드라이브\csi-guard-data`(또는 `My Drive`)를 자동으로 찾는다. 다른 위치면 환경 변수 `CSI_GUARD_DATA`, 한 번만 바꾸려면 `--sessions-root` · `--sessions-csv`.

## API
| 경로 | 내용 |
|---|---|
| `GET /api/state` | 현재 스냅샷(JSON). 수집 상태는 `collect` |
| `GET /api/csi` | 수신기별 최근 진폭(20Hz · 서브캐리어 최대 48묶음, base64 바이트)과 움직임 지수. `?seconds=2~30`(기본 10), `?img=0`이면 움직임 지수만. 신호 탭(10초)과 상태 탭(20초, `img=0`)이 0.5초마다 읽는다 |
| `POST /api/ack` | `{action: "confirmed" \| "false_alarm" \| null, id?}` 보호자 조치. `data/processed/detections.jsonl`에 사건 특징과 함께 저장 → 재학습 |
| `GET/POST /api/notify` | ntfy 토픽 조회 · `{topic}` 저장 · `{new: true}` 생성. `POST /api/notify/test` 테스트 알림 |
| `POST /api/devices/add` | `{rx_id, name, room}` 등록하고 바로 빈 방 캘리브레이션 |
| `POST /api/devices/calibrate` | `{rx_id \| null}` 한 대 또는 등록된 전부 캘리브레이션 |
| `POST /api/devices/remove` | `{rx_id}` |
| `POST /api/ble/scan` | 블루투스 설정 모드인 수신기(`PROV_CARE_*`) 찾기 |
| `POST /api/ble/setup` | `{addresses, ssid, password}` 고른 수신기에 Wi-Fi 보내기. 비밀번호는 저장하지 않음 |
| `POST /api/learn` | 지금 재학습. `POST /api/learn/auto` `{on}` 자동 재학습 켜기 / 끄기 |
| `POST /api/collect/start` | `{session, subject, layout, band, condition, note, plan}` → 수집 시작. 잘못된 입력 400, 이미 수집 중이거나 같은 세션 폴더가 있으면 409 |
| `POST /api/collect/label` | `{"label": "empty" \| "moving" \| "still" \| "fall" \| null}` |
| `POST /api/collect/stop` | 저장하고 결과(길이 · 패킷 수 · 수신기 · 라벨 · 경로) 반환 |

세션 ID는 폴더 이름이 되므로 영문 · 숫자 · `-` · `_` 32자 이내만 받는다.

## 알림
- 확정 상태가 낙상이 되면 알림 1회, `alert_cooldown_s`(60초) 안에는 다시 알리지 않음
- 알림 수단은 `DashboardState(notifiers=[...])`: 콘솔 출력 + 보호자 휴대폰(ntfy, `notify.py`). 토픽은 `data/processed/notify.json`
- 전송 실패는 3번 다시 시도하고, 그래도 실패하면 기록에 "휴대폰 알림 실패"로 남긴다
