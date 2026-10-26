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
- 수집 데이터는 Git에 올리지 않고 Google Drive로 공유하며, `data/sessions.csv`에 세션을 기록한다.
- 상세 설계는 Notion에서 관리한다.

## 개발 환경

```
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
python -m pytest
```
