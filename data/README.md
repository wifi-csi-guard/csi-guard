# data

**수집 데이터(원시 CSI, 가공 데이터)는 Git에 올리지 않고 Google Drive로 공유한다.**
`data/raw/`, `data/processed/`는 .gitignore에 등록되어 있다.

이 폴더에는 다음만 둔다.
- `sessions.csv` — 수집 세션 기록 (Drive 파일과 매칭용)
- 수집 프로토콜, 라벨 규칙 문서

## sessions.csv 열
- `session_id`: 세션 ID (Drive 폴더/파일 이름과 동일)
- `date`: 수집 날짜
- `layout`: 수신기 배치 (예: A1)
- `band`: 5GHz / 2.4GHz
- `label`: empty / moving / still / fall
- `subject`: 수행자
- `note`: 비고
