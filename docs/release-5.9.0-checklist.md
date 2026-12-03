# Air Calendar 5.9.0 배포 확인표

**Date:** 2026-12-03

위젯 전용 모드 시안 반영, 분리 패널 개선, 월 달력 두 줄 제목, 대화상자·명령 팔레트 정리, GDI 글꼴 굵기 통일, 시작 화면 단축을 묶은 minor 배포다. 기존 데이터·설정 형식과 DB 스키마, 의존성은 바꾸지 않는다.

- [x] 번역 파일 변경 이력 등록(`locales-release-5-9-0-20261203`)과 5.9.0 최종 입력 예약 (`prepare --bump minor`, 이벤트 `release-5.9.0`)
- [x] 로컬 사전 검사: 전체 테스트 7,509개·품질 게이트·인코딩 가드
- [ ] 커밋·푸시, 태그 `v5.9.0`
- [ ] CI 빌드·품질·인코딩 검사
- [ ] 동일 payload의 새/업그레이드 프로필 총 6회 기동·정상 종료·재시작, 6개 실제 화면 검토
- [ ] GitHub draft를 재태그·재빌드 없이 공개, API digest가 draft와 일치
- [ ] Store 제출 파일의 SHA-256 확인
- [ ] 변경 안내 언어별 보존형 갱신·fresh export 대조 (18개 언어 초안: `artifacts/deployment/5.9.0/release-notes-5.9.0.json`)
- [ ] 5.9.0.0 x64 패키지 Validated·제출 심사 접수
- [ ] Store 게시 확인
- [ ] 설치 앱 5.9.0.0 기동 확인

배포 증거: `artifacts/deployment/5.9.0/`.
