# 데이터베이스 규칙

## 스키마 변경 원칙

### 절대 하지 말 것
- `database_unified.py`의 **기존 테이블 DDL을 직접 수정**하지 말 것
- `gcal_subscription` 테이블을 **삭제하거나 rename**하지 말 것

### 올바른 변경 방법
컬럼 추가/변경은 반드시 **`ALTER TABLE` 마이그레이션**으로 처리합니다:

`initialize_unified_database()`가 `get_table_columns()`로 현재 컬럼을 읽고, 없는 컬럼만 추가합니다.
`unified_task`·`task_directive` 등은 `(컬럼명, 타입)` 목록(예: `full_unified_cols`)을 돌며 같은 방식으로 추가합니다.

```python
# database_unified.py initialize_unified_database() 안의 실제 패턴
calendar_cols = get_table_columns(cur, "calendar")
if "access_role" not in calendar_cols:
    try:
        cur.execute("ALTER TABLE calendar ADD COLUMN access_role TEXT")
    except sqlite3.OperationalError:
        pass  # 이미 컬럼이 있으면 무시
```

이유: 기존 유저 DB 보존 — DDL 직접 수정 시 기존 설치본에서 테이블 재생성이 안 됨.

## 주요 테이블

| 테이블 | 파일 | 비고 |
|---|---|---|
| `unified_task` | `db_repository_unified.py` (`task_repo.py`는 호환 어댑터) | 태스크 메인 테이블 |
| `task_directive` | `directive_repo.py` (→ `db_repository.py`) | 디렉티브 (지시사항) |
| `routine_template`, `template_step` | `routine_repo.py` (→ `db_repository_unified.py`) | 루틴 정의 |
| `calendar` | `calendar_repo.py` | 멀티 캘린더 (personal DB) |
| `gcal_subscription` | `db_repository_unified.py` | **삭제 금지** — `calendar`로 마이그레이션 중 |
| `checklist_template`, `checklist_item`, `task_checklist_link` | `checklist_template_repo.py`, `checklist_repo.py` (→ `db_repository_unified.py`) | 체크리스트 템플릿·항목·태스크 연결 |

## calendar 테이블 스키마

```sql
CREATE TABLE IF NOT EXISTS calendar (
    id              TEXT PRIMARY KEY,   -- "gcal::primary", "local::메모", "ics::hash"
    type            TEXT NOT NULL DEFAULT 'local',  -- 'gcal' | 'local' | 'shared' | 'ics' | 'outlook' | 'caldav'
    name            TEXT NOT NULL,
    color           TEXT NOT NULL DEFAULT '#3c8cff',  -- f-string으로 DEFAULT_CALENDAR_COLOR 값을 넣는다. 예전 DB에 남은 '{DEFAULT_CALENDAR_COLOR}' 값은 시작할 때 고친다
    is_default      INTEGER DEFAULT 0,
    is_active       INTEGER DEFAULT 1,
    is_visible      INTEGER DEFAULT 1,
    gcal_calendar_id TEXT,              -- type='gcal'인 경우만
    ics_url         TEXT,               -- type='ics'인 경우만
    ics_last_fetched TEXT,
    sort_order      INTEGER DEFAULT 0,
    access_role     TEXT,               -- 예: 'reader'. 기존 DB에는 ALTER TABLE로 추가
    default_alarms  TEXT,               -- "60,10"(분). ALTER TABLE로만 추가. NULL이면 기본 알람 없음
    created_at      TEXT DEFAULT (datetime('now', 'localtime'))
)
```

## GCal 구독 → calendar 마이그레이션

`calendar_repo.py`의 `migrate_from_gcal_subscription()`이 bootstrap에서 최초 1회 실행됩니다.

- `gcal_subscription` 테이블 데이터를 읽어 `calendar` 테이블에 삽입
- 이미 마이그레이션된 경우 재실행 방지 플래그 확인

```python
# bootstrap.py에서 호출됨 (QSettings 값 일부를 _StartupSettingsView로 감싸 전달, False면 시작 실패)
from calendar_app.infrastructure.db.calendar_repo import migrate_from_gcal_subscription
if not migrate_from_gcal_subscription(settings=_StartupSettingsView(settings_values)):
    raise RuntimeError("Calendar migration failed")
```

## 기본 캘린더 자동 생성

`calendar` 테이블이 비어있을 때 기본 로컬 캘린더를 자동 생성합니다 (5ea7d0a).
`calendar_repo.migrate_from_gcal_subscription()`이 기본 캘린더가 없을 때 `local::기본`을 만듭니다.

## calendar_id 필수 전파

태스크 생성/수정 시 `calendar_id`를 `task_data`에서 누락하지 말 것.
→ DB 저장 시 `calendar_id=NULL`이 되어 마이그레이션 전 상태로 퇴행 (76988f5).

```python
# task_data에 반드시 포함
task_data = {
    "title": ...,
    "calendar_id": calendar_id,   # ← 필수
    ...
}
```

## 지시 완료 시각 (`task_directive.completed_at`)

`unified_task.completed_at`과 같은 계약입니다. 컬럼은 `ALTER TABLE`로만 추가합니다
(`initialize_unified_database`의 누락 컬럼 목록, `directive_repo._ensure_directive_schema`,
`DirectiveDialog.save_data`의 즉석 ALTER). 기존 테이블 DDL은 바꾸지 않습니다.

- 완료로 바뀌는 저장에서 `datetime('now', 'localtime')`(`YYYY-MM-DD HH:MM:SS`)을 기록하고,
  완료→완료 저장은 기존 값을 유지하며, 완료가 아닌 상태로 바뀌면 NULL로 지웁니다.
- 상태를 쓰는 경로는 모두 `directive_repo.COMPLETED_AT_ASSIGNMENT` SET 절을 붙이고 새 상태를
  한 번 더 바인딩합니다: `update_directive_status`, `bulk_update_directive_status`,
  `DirectiveDialog.save_data`의 UPDATE. 완료 상태로 새로 만들면 INSERT에서 바로 기록합니다.
  상태 쓰기 경로를 새로 만들 때도 같은 절을 사용하세요.
- 위젯에서 체크 해제 뒤 실행 취소하면 상태를 완료로 되돌린 다음, 체크 해제가 지운 원래 값(NULL 포함)을
  `directive_repo.restore_directive_completed_at`(일정·루틴은 `db_repository_unified.restore_task_completed_at`)으로
  되돌립니다. 둘 다 `status='completed'`인 행만 바꿉니다. 다시 체크해 완료하면 그때 시각을 기록합니다.
- 이 컬럼이 생기기 전에 완료된 지시와 시작 시 `done`→`completed`로 바뀐 행은 완료 시각을
  모르므로 NULL로 둡니다(완료 상태로 다시 저장해도 NULL 유지). NULL은 "오늘 완료 아님"으로 읽습니다.
  휴지통 이동·복원은 `SELECT *` 스냅샷으로 이 값을 함께 보존합니다.
- 인덱스 `idx_task_directive_status_completed_at (status, completed_at)`. 날짜로 찾을 때는
  `date(completed_at)` 대신 범위(`completed_at >= date(?) AND completed_at < date(?, '+1 day')`)를
  써야 인덱스를 탑니다(`directive_repo.directive_ids_completed_on`).
- `db_repository.get_recent_directives()`는 컬럼이 있으면 오늘 완료한 지시
  (`status = 'completed' AND completed_at >= date('now', 'localtime')`)를 완료 200건 제한과 상관없이
  항상 포함합니다. 반환 행은 7열 그대로이며 completed_at을 열로 추가하지 않습니다
  (`side_panel_renderer.load_right_panel`과 `review_usecases`가 열 개수·위치로 읽음).
- 회귀 검증: `tests/test_widget_keeps_completed_today.py`.

## DB 경로

```python
# calendar_app/app_paths.py
DB_PATH          # 개인 DB (기본 경로)
```

PC 공유 DB 경로(`SHARED_DB_PATH`)는 현재 코드에 없습니다(미구현).

## 자동 백업과 손상 복구

`infrastructure/db/db_backup.py`가 개인 DB를 보호합니다.

- 시작 시 DB 초기화가 성공하면, 그리고 실행 중 6시간마다(백그라운드 스레드) 최근 스냅샷이
  20시간보다 오래됐을 때만 `backups/desk_calendar-YYYYMMDD-HHMMSS.db`를 만듭니다.
  SQLite backup API로 복사하므로 WAL 사용 중에도 일관되며, 사본이 `PRAGMA quick_check`를
  통과해야만 저장하고 최신 7개만 보관합니다. 손상된 원본은 정상 스냅샷을 밀어내지 못합니다.
- 시작 시 `SQLITE_CORRUPT`/`SQLITE_NOTADB`이고 검증되는 스냅샷이 있으면 오류 창에
  "최근 백업으로 복구"를 제공합니다. 손상 파일과 `-wal`/`-shm`은 삭제하지 않고
  `desk_calendar.db.corrupt-<시각>`으로 옮긴 뒤 복원하고, 단일 실행 잠금을 푼 다음 재시작합니다.
- 스냅샷 실패는 경고 로그만 남기고 시작을 막지 않습니다.
- 시스템 메뉴의 '백업 및 복원'은 같은 검증 복사로 파일 하나를 저장합니다. 복원은 DB 사용 중에 바꾸지 않고
  `desk_calendar.db.restore-pending`을 준비한 뒤, 재시작할 때 DB를 열기 전에 교체합니다. 교체 전 DB는
  `desk_calendar.db.before-restore-<시각>`으로 남습니다. 준비 단계에서 Google 연동 행의 `gcal_dirty`와
  `gcal_delete_queue`를 비우고, 교체 후 `gcal_sync_token::*`을 지워 오래된 수정이 서버로 올라가지 않게 합니다.

## 알람 저장 규칙

- `unified_task.alarm_time`: NULL은 "캘린더 기본 알람을 따름", `"none"`은 "이 일정만 알람 없음", `"10,60"`은
  시작 몇 분 전입니다. 뜻은 `domain/alarm_policy.py` 한 곳에서 해석합니다. 종일 일정은 오전 9시가 기준입니다.
- `fired_alarms.event_time`은 울린 일정의 시각입니다. 일정 시각이 바뀌면 다시 울립니다. `snooze_until`은
  재시작 후에도 다시 알림을 유지합니다. 둘 다 NULL이면 이전 버전이 남긴 행입니다.
- `unified_task.meeting_url`은 서비스가 알려 준 회의 참여 링크이며 서버로 되돌려 쓰지 않습니다.

## 테스트 격리

`tests/conftest.py`가 모든 pytest 실행의 `LOCALAPPDATA`를 임시 폴더로 바꿉니다. `DB_PATH`,
로그, OAuth 토큰이 실제 앱 데이터를 가리키면 세션 시작 단계에서 실패합니다. 테스트나 진단
스크립트가 개발자 실제 DB(`%LOCALAPPDATA%\kimhyojin\Dark Calendar`)를 열지 않게 하세요.

## 레포지토리 진입점

Outlook 연결은 기존 Google 필드를 재사용하지 않습니다. `infrastructure/calendar_sync/repository.py`가
`calendar_sync_calendar`, `calendar_sync_event`, `calendar_sync_delete_queue`, `calendar_sync_issue`를
추가로 생성합니다. 기존 테이블 DDL은 변경하지 않습니다. 일정 삭제/캘린더 이동 트리거는
연결된 일정만 기록하며, 연결 기록의 ETag와 비교해 충돌을 보존합니다.
CalDAV도 같은 계약을 사용합니다. iCloud·네이버 어댑터는 `infrastructure/caldav_sync/`에 있습니다.
서비스·계정·원격 캘린더를 분리하며 삭제 대기는 `(calendar_id,event_id)` 복합 키입니다.
기존 연결 기록의 `remote_name`은 `ALTER TABLE`로 추가해 사용자 지정 캘린더 이름을 보존합니다.
네이버 캘린더와 쓰기 권한이 없는 CalDAV 캘린더는 `access_role='reader'`로 저장합니다.

원격 생성 응답을 받기 전에 로컬 일정이 삭제되면 `calendar_sync_pending_delete`에
`(calendar_id, transaction_id)`와 원래 내용 지문을 보존합니다. 전체 조회에서 유일한
생성 결과가 확인된 경우에만 기존 삭제 큐로 연결하며, 원격 내용 변경·식별 모호성·권한
상실 시 자동 삭제하지 않습니다. 원격 서버가 transaction ID를 제거하면 보류 기록을 유지합니다.
`created_at`은 `ALTER TABLE`로 추가합니다. 새 보류는 삭제 트리거에서 UTC 시각을 기록하고,
과거 기록의 알 수 없는 시각은 NULL로 보존합니다. 문제 화면에서 계정·캘린더·발생 시각을 확인할 수 있습니다.
삭제 충돌(`delete_conflict`) 때 받은 원격 일정은 `calendar_sync_delete_queue.remote_json`에 저장하고, "그래도 삭제"는 그 revision이 그대로일 때만 지웁니다. 연결 일정 삭제 트리거는 저장된 SQL이 다를 때만 `BEGIN IMMEDIATE` 한 트랜잭션에서 교체합니다(저장소를 열 때마다 DROP/CREATE하지 않음). 읽기 전용 캘린더의 일정은 앱에서 삭제하지 않습니다(`task_delete_usecases.read_only_task_ids`).

- `infrastructure/db/db_repository.py` — 업무 기록·지시사항·집중 대상 조회 등 옛 조회 일부만 남은 모듈입니다. 새 코드에서 쓰지 않습니다.
- 레포지토리를 직접 임포트할 때는 `infrastructure/db/` 하위 모듈에서 직접 가져옵니다:
  ```python
  from calendar_app.infrastructure.db import task_repo, directive_repo
  ```
