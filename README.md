# csi-guard

Wi-Fi CSI 기반 비접촉 이상 상황 감지 및 알림 시스템
— 카메라·웨어러블 없이, 공유기 신호로 지키는 1인 가구 안전

팀: 김승제 · 노승민

## 시스템 구성

```mermaid
flowchart LR
    AP[공유기<br/>Wi-Fi 송신] -->|Wi-Fi 신호| RX1[ESP32-C5 #1]
    AP --> RX2[ESP32-C5 #2]
    AP --> RX3[ESP32-C5 #3]
    RX1 & RX2 & RX3 -->|CSI 메시지| PI[Raspberry Pi 4<br/>전처리 → ML 판정]
    PI --> DB[웹 대시보드 · 로그]
    PI -->|알림| G[보호자]
```

- **수신기:** ESP32-C5-WROOM-1U × 3 — CSI 측정, 적응형 수집 (정지 50회/초 ↔ 움직임 500회/초)
- **처리:** Raspberry Pi 4 — 진폭 계산 → 잡음 제거 → 정규화 → 시간 창 분할 → 특징 기반(RF·SVM) / 딥러닝 비교
- **분류:** 빈 방 / 움직임 / 정지 / 낙상

## 설치

대시보드 컴퓨터(노트북 · Pi)를 처음 한 번 준비한다.

```powershell
python -m venv .venv
.venv\Scripts\pip install -e ".[dev,ml,tools]"
# 관리자 PowerShell: 수신기 데이터(UDP 5005), 휴대폰 접속(TCP 8000)
New-NetFirewallRule -DisplayName "csi-guard UDP 5005" -Direction Inbound -Protocol UDP -LocalPort 5005 -Action Allow -Profile Private,Public
New-NetFirewallRule -DisplayName "csi-guard dashboard 8000" -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow -Profile Private
```

대시보드를 켜고 (`.venv\Scripts\python -m pi.dashboard` → `http://localhost:8000`), 그다음은
**[설치 가이드 (`docs/SETUP.md`)](docs/SETUP.md)**를 따른다. 같은 내용이 대시보드의 **설치 가이드** 화면에도 나온다.

## 빠른 시작: ESP 신호를 PC에서 실시간으로 보기

ESP32-C5가 공유기 신호의 CSI를 재서 Wi-Fi로 PC에 보내고, PC가 그것을 실시간 그래프로 그린다.
지금 동작하는 범위는 **보드 3대(각각 확인), PC(Windows)에서 보기**까지다 (2026-10-30). 3대를 동시에 켠 시험은 아직이다.

```
공유기 ◀─ ping 100회/초 ── ESP32-C5 ── CSI (UDP 5005) ──▶ PC 뷰어
       ── 응답 → CSI 측정 ─▶          ◀── HELLO (UDP 5006, 1초마다) ──
```

### 준비물

- 펌웨어(`firmware/rx_collector`)를 올린 ESP32-C5 + **U.FL 외부 안테나** (안테나 없이 전원을 넣지 않는다)
- USB-C 케이블과 전원 (PC USB 또는 휴대폰 충전기)
- **Wi-Fi 6 공유기** — 지금은 `IT312-5G`로 설정되어 있다. ping에 응답해야 한다
- 같은 공유기에 연결된 PC

보드 3대는 이미 펌웨어가 올라가 있다 (rx_id 1 · 2 · 3, 목록은 [`firmware/rx_collector/README.md`](firmware/rx_collector/README.md#보드-목록)). 새 보드에 올리거나 펌웨어를 고칠 때만 같은 문서의 빌드 절차를 따른다.

### 처음 한 번 (PC마다)

1. 개발 환경 — 아래 [개발 환경](#개발-환경)대로 `.venv`를 만들고, 뷰어용 패키지를 더 설치한다.
   ```powershell
   .venv\Scripts\pip install -e ".[dev,tools]"     # pyserial, matplotlib
   ```
2. 방화벽 — **관리자 PowerShell**에서 한 번. 이게 없으면 ESP는 보내는데 화면에 아무것도 안 나온다.
   ```powershell
   New-NetFirewallRule -DisplayName "csi-guard UDP 5005" -Direction Inbound -Protocol UDP -LocalPort 5005 -Action Allow -Profile Private,Public
   ```

### 매번

1. **ESP에 안테나를 꽂고 전원을 넣는다.** 약 10초 뒤 저장된 Wi-Fi에 스스로 연결한다.
2. **PC를 같은 Wi-Fi에 연결한다.**
3. **뷰어를 켠다** (일반 PowerShell).
   ```powershell
   cd <csi-guard 폴더>
   .venv\Scripts\python firmware\tools\csi_live.py --udp 5005
   ```
   PC IP를 어디에도 적지 않는다. 뷰어가 1초마다 `HELLO`를 뿌리고, ESP가 그것을 보낸 PC로 보낸다.
4. 1~2초 안에 창에 그래프가 나오면 연결된 것이다.

보드를 여러 대 켜면 수신기(rx_id)마다 열이 하나씩 생긴다 (rx 1 · rx 2 · rx 3). 열의 시간축은 그 보드 자신의 시계라서, 열끼리 시각이 정확히 맞지는 않는다 (3대 동기화는 다음 단계).

### 화면 읽는 법

| 위치 | 보이는 것 | 정상 |
|---|---|---|
| 맨 위 | 받고 있는 수신기 수 (`3 receiver(s)`), 해석 못 한 패킷 수 | 수신기 수가 켠 보드 수와 같다 |
| 열 제목 1줄 | `rx 2`, `100 frames/s`, RSSI, `245 sub` | 약 100 frames/s, 서브캐리어 245 (Wi-Fi 6). `silent 5s`가 붙으면 그 보드가 끊긴 것 |
| 열 제목 2줄 | `UDP lost` · `invalid`, ESP가 보고한 `sent` · `dropped` · `up` | lost · invalid가 0에 가깝다 |
| 위쪽 히트맵 (열마다) | 가로 = 최근 10초, 세로 = 서브캐리어 245개, 색 = 진폭 | 가운데(122번) 가로줄 하나만 어둡다 (DC, 원래 0) |
| 아래 그래프 (열마다) | 움직임 지수: 0.5초 동안 진폭이 얼마나 흔들렸나 | 아래 확인 방법처럼 상태에 따라 달라진다 |

**신호가 제대로 들어오는지 확인하는 방법** — 각 상태를 10초씩 해 본다.

| 해 볼 것 | 히트맵 | 움직임 지수 |
|---|---|---|
| ESP와 공유기 사이를 걷는다 | **세로 줄무늬**가 생긴다 | 올라간다 |
| 그 자리에 가만히 선다 | 줄무늬가 줄고 고르게 된다 | 내려간다 |
| 방에서 나간다 (빈 방) | 가장 평평하다 | 가장 낮다 |

걷기와 정지가 눈으로 구분되면 신호를 제대로 받고 있는 것이다. 빈 방과 정지는 차이가 작아서 화면으로는 잘 안 갈린다 (전처리 · 모델로 구분할 부분).

### 안 될 때

| 증상 | 할 일 |
|---|---|
| 창이 `waiting for router HE CSI on UDP 5005 ...`에서 안 바뀜 | PC와 ESP가 같은 Wi-Fi인지, 방화벽 규칙(위)을 넣었는지 확인 |
| 그래도 안 됨 | ESP를 USB로 PC에 꽂고 ESP-IDF 창에서 `idf.py -p COM4 monitor` → 1초마다 나오는 상태 줄을 [증상 표](firmware/rx_collector/README.md#시리얼-상태-줄-1초마다)와 비교 |
| 다른 공유기로 옮김 | ESP를 USB로 꽂고 `.venv\Scripts\python firmware\tools\set_wifi.py COM4` → 이름 · 비밀번호 입력 (재빌드 필요 없음) |
| 휴대폰 핫스팟에서 `ping ok 0` | 핫스팟이 ping에 답하지 않아 CSI가 0이다. 아직 대응 안 됨, 공유기를 쓴다 |

COM 번호는 장치 관리자 → 포트(COM & LPT)에서 확인한다. 상태 줄을 볼 때는 뷰어가 켜져 있어도 된다 (뷰어는 COM이 아니라 Wi-Fi를 쓴다).

## 저장소 구조

```
csi-guard/
├── firmware/          ESP32-C5 펌웨어 (ESP-IDF)
│   ├── rx_collector/    수신기: CSI 수집 · 적응형 속도 · 전송
│   └── tools/           디버깅 도구
├── protocol/          ESP → Pi 메시지 형식 (양쪽 공유)
├── pi/                Raspberry Pi 4 (Python)
│   ├── ingest/          수신 · 끊김 감지
│   ├── dsp/             신호처리 (직접 구현)
│   ├── models/feature/  랜덤 포레스트 · SVM
│   ├── models/deep/     딥러닝
│   ├── detector/        상태 확정 · 재알림 방지
│   └── dashboard/       웹 대시보드 · 알림
├── data/              세션 기록만 (원시 데이터는 Google Drive)
├── notebooks/         실험 · 모델 비교
└── docs/              설계 문서 · 배치도 · 발표자료
```

## 역할

- **김승제:** 펌웨어 · CSI 수집 · 신호처리 · 특징 기반 ML
- **노승민:** 딥러닝 · 모델 비교 · 대시보드 · 라벨링
- **공동:** 데이터 수집 · 성능 측정

## 작업 규칙

- `main`은 항상 동작하는 상태로 유지하고, 작업은 브랜치에서 한 뒤 PR로 합친다.
  - 브랜치 이름: `feat/…`, `fix/…`, `docs/…` (예: `feat/firmware-csi`)
  - PR은 상대방 리뷰 1개 후 병합
- `protocol/`의 메시지 형식을 바꿀 때는 `firmware/`와 `pi/ingest/`를 같은 PR에서 함께 수정한다.
- 수집 데이터는 Git에 올리지 않는다. 대시보드가 Google Drive 팀 폴더 `csi-guard-data`에 바로 저장한다 (`data/PROTOCOL.md` 5절).
- 상세 설계는 Notion에서 관리한다.

## 개발 환경

```
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
python -m pytest
```
