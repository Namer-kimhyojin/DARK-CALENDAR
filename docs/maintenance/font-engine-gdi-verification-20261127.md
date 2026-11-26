# GDI 글꼴 엔진 호환성 검증

2026-11-27 KST. 5.5.1부터 Windows 기본값인 `-platform windows:fontengine=gdi`([qt_startup_options.py](../../calendar_app/infrastructure/runtime/qt_startup_options.py))를 Qt 기본 DirectWrite(`fontengine=native`)와 비교했다. 2026-11-06 검사([개선 기록](startup-performance-improvements-20261106.md))에서 다루지 않은 **글꼴 굵기, 사용자 설치 글꼴, 컬러 이모지, PDF 인쇄**를 확인했다. 제품 코드와 사용자 설정은 바꾸지 않았다. 검사 스크립트는 `calendar_app`을 import하지 않고, QSettings에 접근하지 않으며, 창을 띄우지 않고 QImage에 그린다.

## 결론

- **시작 속도 이점은 다시 확인했다.** 첫 글꼴 치수 조회가 GDI에서는 0.43~0.50초, DirectWrite에서는 8.8~9.5초 걸렸다(엔진별 2회).
- **이 PC에 한정된 문제가 아니다.** Windows 글꼴 캐시 서비스는 정상 실행 중이다. 같은 PC에서 Qt가 아닌 WPF는 12,018개 face를 151ms에 열거했다. 지연은 Qt가 DirectWrite 글꼴 DB를 처음 구성하는 과정에서 생기며, 설치된 글꼴 수에 따라 늘어날 수 있다.
- **사용자 글꼴 Pretendard(정적 9종, 사용자 단위 설치)와 컬러 이모지는 두 엔진에서 같다.** PDF 인쇄도 두 엔진 모두 글꼴을 내장한다(GDI 4개, DirectWrite 3개).
- **회귀가 하나 있다: 굵기 600(DemiBold)이 GDI에서 일관되게 표현되지 않는다.** 앱은 굵기 600을 스타일시트 85곳과 `QFont.Weight.DemiBold` 13곳에서 쓴다.

## 굵기 회귀

| 요청 | DirectWrite | GDI |
|---|---|---|
| Segoe UI 600 (앱 기본 글꼴) | 한글·라틴 모두 semibold | 한글은 굵게, **라틴·숫자는 보통 굵기** |
| Malgun Gothic 600 (한국어 대체 글꼴) | Bold 면 | Semilight에 합성 굵기, 라틴 폭 증가(188 → 199px) |
| Yu Gothic UI 700 (일본어 UI) | Bold | **라틴이 보통 굵기** |
| Segoe UI 600 + `setStyleName("Semibold")` | semibold | 효과 없음 |
| 패밀리 이름 `Segoe UI Semibold` | semibold | 라틴만 semibold, 한글은 보통 |
| Pretendard 300~700 | 정적 면 선택 | 정적 면 선택, 단계별 굵기 유지 |

영향: 기본 글꼴을 쓰는 한국어 화면에서는 "2026년 11월" 같은 600 제목의 한글은 굵고 숫자는 가늘게 보여, 한 줄 안에서 굵기가 섞인다. 사용자가 Pretendard처럼 굵기별 정적 면이 있는 글꼴을 고른 경우에는 드러나지 않는다.

그 밖의 차이:

- GDI 글자는 같은 굵기에서도 잉크량이 약 10~25% 적다(안티에일리어싱 감마 차이). 판독성에 문제가 생길 수준은 아니다.
- GDI가 보는 글꼴 패밀리는 367개, DirectWrite는 453개다. GDI는 variable·확장 패밀리를 굵기별 별도 이름으로 나눈다.
- GDI에서 `QFontInfo("Malgun Gothic").family()`는 일부 굵기에서 현지화된 이름 "맑은 고딕"을 돌려준다. 해석된 패밀리 이름을 영문 이름과 비교하는 코드가 있다면 어긋난다.
- `fontengine=freetype`은 대안이 되지 못한다. 영문 이름 Malgun Gothic을 찾지 못하고, 600도 여전히 약하다.

## 선택지

1. **GDI 유지 + 600 보정(권장 검토):** GDI가 켜진 경우에만 600 요청을 700으로 올린다. 굵기가 스크립트마다 일관되고 시작 속도도 유지된다. 대신 위계가 한 단계 굵어지고, Yu Gothic UI 700의 라틴 문제는 남는다. `font-weight: 600/500`은 중앙 토큰 없이 약 30개 파일에 직접 적혀 있다(`dialog_styles.py` 14곳, `unified_widget_mode.py` 12곳 등). 따라서 개별 수정보다 앱 전역 스타일 필터나 `QFont` 생성 지점에서 일괄 보정하는 방식을 먼저 검토한다.
2. **GDI 유지 + 패밀리 치환:** 600 요청을 `<패밀리> Semibold`로 바꾼다. 라틴은 맞지만 한글 대체 글꼴은 보통 굵기로 떨어지고, 85개 스타일시트 지점을 고쳐야 한다.
3. **DirectWrite 복귀:** 렌더링은 가장 정확하지만, 이 PC에서는 첫 화면 전에 9~24초를 기다린다.
4. **현 상태 유지:** 기본 글꼴 사용자가 굵기가 섞인 제목을 감수한다.

## 적용: GDI에서 600 → 700 (같은 날)

선택지 1을 적용했다. [font_weight_policy.py](../../calendar_app/shared/font_weight_policy.py)는 `bootstrap.run()`이 시작 옵션을 정한 직후, 스플래시와 첫 글꼴 조회보다 먼저 `font_engine == "gdi"`일 때만 켜진다.

- **스타일시트:** `font-weight: 600~699`를 `700`으로 바꾼다. 템플릿이 약 30개 모듈에서 `font-weight: {weight}`를 만들기 때문에, 최종 문자열을 모두 보는 `QWidget.setStyleSheet`·`QApplication.setStyleSheet`를 GDI일 때만 감싼다. 500, 700, `6000`, 색상값 `#600600`은 그대로 둔다.
- **QFont:** `QFont.Weight.DemiBold` 13곳을 `semibold_weight()`로 바꿨고, 키덱 "medium"은 사용 시점에 `adjust_font_weight()`를 거친다. 버튼 높이 계산(`control_content_height`)도 실제 그리는 굵기와 같은 값으로 잰다.
- **유지:** DirectWrite, `AIR_CALENDAR_FONT_ENGINE=default`, 사용자가 지정한 `-platform`, offscreen 테스트에서는 아무것도 바꾸지 않는다.
- **결과:** 실제 GDI에서 Segoe UI·맑은 고딕·Pretendard의 600이 모두 같은 bold가 됐다. 이전에는 맑은 고딕 600이 보통 굵기로, Segoe UI 600은 중간 굵기로 보였다([보정 전후](../../artifacts/font-engine-gdi-20261127/policy-gdi.png), [확대](../../artifacts/font-engine-gdi-20261127/policy-gdi-zoom.png)). 위계가 한 단계 굵어진 것은 의도한 대가다.
- **한계:** 리치 텍스트 HTML 안의 `style="font-weight:600"`, Python을 거치지 않고 Qt 내부에서 설정하는 스타일, 오른쪽 값만 바꾸는 `QFont.setWeight` 직접 호출(현재 없음)은 대상이 아니다. 실제 앱 화면 전체를 눈으로 확인하지는 않았다.
- **테스트:** `tests/test_font_weight_policy.py` 4건, bootstrap 연동 3건. 관련 테스트 898건 중 897건 통과. 실패 1건(`test_command_palette_search_box_uses_the_app_font`)은 단독 실행과 HEAD에서는 통과하며, 앞선 테스트의 상태가 명령 팔레트 토큰에 `font-family`를 남기는 순서 의존 문제다(이번 변경과 무관).

## 측정 조건과 증거

- Python 3.14.10, PyQt6 6.12.0, `.venv`, Windows 11 Pro 10.0.26300. `QT_QPA_PLATFORM`·`QT_QPA_FONTDIR` 제거, 실제 Windows 플랫폼, 엔진별 별도 프로세스, 20px 표본 "가나다 Agenda 2026"
- 배율 100·125·200%와 8개 언어 글리프 누락은 2026-11-06 검사 결과를 따르며 이번에 다시 하지 않았다.
- 표본 수가 적다(엔진별 2회). 다른 PC, 설치판, 실제 앱 화면 캡처는 포함하지 않았다.
- [굵기 표본 GDI](../../artifacts/font-engine-gdi-20261127/probe-gdi/weights.png) · [DirectWrite](../../artifacts/font-engine-gdi-20261127/probe-native/weights.png)
- [semibold 경로 GDI](../../artifacts/font-engine-gdi-20261127/semibold-gdi.png) · [DirectWrite](../../artifacts/font-engine-gdi-20261127/semibold-native.png) · [FreeType](../../artifacts/font-engine-gdi-20261127/semibold-freetype.png)
- 수치: [GDI result.json](../../artifacts/font-engine-gdi-20261127/probe-gdi/result.json), [DirectWrite result.json](../../artifacts/font-engine-gdi-20261127/probe-native/result.json)
- 스크립트: [font_engine_probe.py](../../artifacts/font-engine-gdi-20261127/font_engine_probe.py), [semibold_probe.py](../../artifacts/font-engine-gdi-20261127/semibold_probe.py)
