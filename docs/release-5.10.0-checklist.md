# Air Calendar 5.10.0 배포 확인표

**Date:** 2026-12-24

알람 결함 3건 수정, 캘린더 기본 알람, 빠른 입력 보강, 백업 및 복원, 회의 참여 버튼을 묶은 minor 배포다. DB에는 열 4개(`calendar.default_alarms`, `fired_alarms.event_time`, `fired_alarms.snooze_until`, `unified_task.meeting_url`)를 `ALTER TABLE`로 추가하며 기존 데이터는 바꾸지 않는다. 의존성은 바꾸지 않는다.

- [x] 변경 이력 등록(`improvements-20261224`)과 5.10.0 최종 입력 예약 (`prepare --bump minor`, 이벤트 `release-5.10.0`)
- [x] 사전 검사: 전체 테스트(Linux, Windows 전용 파일 제외)·품질 게이트·인코딩 가드
- [ ] 병합, 태그 `v5.10.0`
- [ ] CI 빌드·품질·인코딩 검사
- [ ] 동일 payload의 새/업그레이드 프로필 총 6회 기동·정상 종료·재시작, 6개 실제 화면 검토
- [ ] GitHub draft를 재태그·재빌드 없이 공개, API digest 일치
- [ ] 5.10.0.0 x64 패키지 업로드·18개 언어 변경 안내·심사 제출
- [ ] Store 게시 확인
- [ ] 설치 앱 5.10.0.0 기동·재시작 확인 (`installed-runtime-check.ps1`)
