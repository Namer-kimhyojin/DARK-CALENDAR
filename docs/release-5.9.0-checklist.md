# Air Calendar 5.9.0 배포 확인표

**Date:** 2026-12-03

위젯 전용 모드 시안 반영, 분리 패널 개선, 월 달력 두 줄 제목, 대화상자·명령 팔레트 정리, GDI 글꼴 굵기 통일, 시작 화면 단축을 묶은 minor 배포다. 기존 데이터·설정 형식과 DB 스키마, 의존성은 바꾸지 않는다.

- [x] 번역 파일 변경 이력 등록(`locales-release-5-9-0-20261203`)과 5.9.0 최종 입력 예약 (`prepare --bump minor`, 이벤트 `release-5.9.0`)
- [x] 로컬 사전 검사: 전체 테스트 7,509개·품질 게이트·인코딩 가드
- [x] 커밋·푸시, 태그 `v5.9.0` (`ddea4cd`)
- [x] CI 빌드·품질·인코딩 검사 (run 47017680419)
- [x] 동일 payload의 새/업그레이드 프로필 총 6회 기동·정상 종료·재시작, 6개 실제 화면 검토 (SQLite 3.54.1)
- [x] GitHub draft를 재태그·재빌드 없이 공개, API digest가 draft와 일치 (release 467162231, 2026-12-03)
- [x] Store 제출 파일: 로컬 빌드는 `verify_release_runtime.py`가 이 PC의 Python에서 실패(원인 미확정, CI에서는 같은 검사 통과) → CI가 만든 공개 릴리스 msixupload 사용, SHA-256 `13343783…bf91df85` 일치 확인
- [x] 변경 안내: listing 내보내기 파일이 내장 브라우저에서 저장되지 않아 언어별 편집 화면에서 ReleaseNotes만 수정, 18개 언어 재조회로 길이·다른 텍스트 칸 보존 확인
- [x] 5.9.0.0 x64 패키지 업로드·Validated·심사 제출 (제출 40)
- [x] Store 게시 확인 (Partner Center 현재 Store 상태 = 제출 40, 패키지 5.9.0.0 x64)
- [x] 이 PC 설치 버전 5.9.0.0 확인 (Store 서명 경로)
- [ ] 설치 앱 5.9.0.0 기동·재시작 확인 (`installed-runtime-check.ps1`)

배포 증거: `artifacts/deployment/5.9.0/`.
