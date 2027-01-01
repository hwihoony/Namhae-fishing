# 남해 방파제 포인트 (단독 PWA 웹앱)

API 키 없이 100% 무료로 동작하는 단독 웹앱(PWA) 패키지입니다.

- **지도**: OpenStreetMap 실지도 (확대 18단계 + 91곳 실제 방파제·선착장 좌표)
- **물때**: 국립해양조사원 조석예보 기반 (`d5.co.kr`) 7일 물때표
- **날씨·미세먼지**: Open-Meteo 무료 API (API 키 불필요, 7일 시간별 기온·풍속·강수확률)

## 1) 무료 서버에 올리기 (Render 기준 · 약 3분)
1. GitHub(https://github.com)에 새 저장소(Repository)를 만들고, 이 압축 파일 안의 파일들을 그대로 업로드합니다.
2. Render(https://render.com)에 GitHub 계정으로 로그인 → **New +** → **Web Service** → 방금 올린 저장소 선택.
3. 설정이 자동으로 잡힙니다 (`render.yaml` 포함). **Free** 플랜 선택 후 **Create Web Service** 클릭!
4. 1~2분 뒤 발급되는 주소(`https://xxxx.onrender.com`)로 접속하면 끝!

## 2) 안드로이드 폰에 앱처럼 설치하기
1. 크롬(Chrome)으로 위 주소를 엽니다.
2. 오른쪽 위 `⋮` 메뉴 → **홈 화면에 추가** 또는 **앱 설치**를 누릅니다.
3. 바탕화면에 찌 아이콘이 생기고, 주소창 없이 진짜 앱처럼 전체화면으로 실행됩니다!

## 3) 수정·업데이트 방법
- GitHub 저장소에서 `static/index.html`, `spots_data.py`, `app.py`를 수정하고 저장(Commit)하면 Render가 자동으로 다시 배포합니다.
- 사용자는 앱을 다시 설치할 필요 없이 **다시 열기만 하면 즉시 반영**됩니다!
