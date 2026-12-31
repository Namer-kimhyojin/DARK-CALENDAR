# Air Calendar 5.10.0 배포 확인표

**Date:** 2026-12-30

알람 결함 3건 수정, 캘린더 기본 알람, 빠른 입력 보강, 백업 및 복원, 회의 참여 버튼을 묶은 minor 배포다. DB에는 열 4개(`calendar.default_alarms`, `fired_alarms.event_time`, `fired_alarms.snooze_until`, `unified_task.meeting_url`)를 `ALTER TABLE`로 추가하며 기존 데이터는 바꾸지 않는다. 의존성은 바꾸지 않는다.

- [x] 변경 이력 등록(`improvements-20261224`)과 5.10.0 최종 입력 예약 (`prepare --bump minor`, 이벤트 `release-5.10.0`)
- [x] 사전 검사: 전체 테스트(Linux, Windows 전용 파일 제외)·품질 게이트·인코딩 가드
- [x] 병합(#8), 태그 `v5.10.0` (`f48e9d5`)
- [x] CI 빌드·품질·인코딩 검사 (run 51562784246)
- [x] 동일 payload의 새/업그레이드 프로필 총 6회 기동·정상 종료·재시작, 6개 실제 화면 검토 (SQLite 3.54.1). 6회 모두 처리된 0x8001010d 예외가 한 번씩 기록되며 5.5.1 기준 실행과 같다
- [x] 5.9.0 DB를 5.10.0 코드로 열어 열 추가와 시험 일정 50건 보존 확인 (Linux)
- [x] GitHub draft를 재태그·재빌드 없이 공개, API digest가 draft와 일치 (release 495946379, 2026-12-30)
- [x] Store 제출 파일: CI가 만든 msixupload, SHA-256 `1820e0e2…a91144f98` 일치 확인
- [x] 변경 안내 18개 언어와 언어별 예고편 입력, 내보내기 대조로 다른 항목 보존 확인. 예고편 행이 없는 CSV를 가져오면 예고편이 지워지므로 언어별 편집 화면을 사용
- [x] 5.10.0.0 x64 패키지 업로드·Validated·심사 제출 (제출 41, 2026-12-30)
- [x] Store 게시 확인 (2026-12-31, Partner Center 현재 Store 상태 = 제출 41)
- [ ] 설치 앱 5.10.0.0 기동·재시작 확인 (`installed-runtime-check.ps1`)
