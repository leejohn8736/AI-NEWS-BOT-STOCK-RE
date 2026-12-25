import os
import json
import html
import random
import re
import time
import urllib.request
import urllib.error
import urllib.parse
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from google import genai
from google.genai import types

# 1. 환경 변수에서 설정값 불러오기
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY")  # 없으면 OpenRouter 단계는 건너뜀

# 실행 모드: auto(회차 자동 홀/짝) | odd(기사 모음 테스트) | even(AI 브리핑+수혜주 테스트)
RUN_MODE = (os.environ.get("RUN_MODE") or "auto").strip().lower()
IS_TEST = RUN_MODE in ("odd", "even")

# AI 모델 설정
# Gemini: 위에서부터 차례로 시도. 모델 이름은 자주 바뀌니 오류(404)가 나면 여기만 고치세요.
GEMINI_MODELS = ['gemini-3.8-flash', 'gemini-3.6-flash']
GEMINI_RETRIES = 3          # 503(서버 바쁨)일 때 같은 모델을 최대 몇 번 시도할지
GEMINI_TIMEOUT_MS = 150000  # Gemini 1회 호출 최대 대기 시간 (밀리초, 150초) - 60초는 짧아서 504가 났음
GEMINI_THINKING_LEVEL = "low"  # 답변 전 '깊은 생각' 단계를 낮춰 속도를 높임 (끄려면 "" 로 비우세요)
GEMINI_AUTO_EXTRA = 3       # 위 목록이 모두 실패하면 계정에서 쓸 수 있는 flash 모델을 자동으로 최대 몇 개 더 시도할지
OPENROUTER_AUTO_COUNT = 5   # OpenRouter 무료 모델을 (제공사가 서로 다른 것으로) 자동으로 몇 개까지 시도할지
OPENROUTER_TIMEOUT = 45     # OpenRouter 1회 호출 최대 대기 시간 (초)
OPENROUTER_RETRY_WAIT = 4   # OpenRouter가 429(잠시 제한)일 때 한 번 더 시도하기 전 대기 시간 (초)
# OpenRouter 모델을 직접 정하고 싶으면 환경 변수 OPENROUTER_MODEL에 쉼표로 적으세요 (비우면 자동 선택)

# 시간 상한 (워크플로 15분 제한 안에서 끝나도록)
COLLECT_MAX_SECONDS = 240   # 뉴스 수집 최대 4분
AI_TOTAL_BUDGET_SECONDS = 420  # AI 생성 전체 최대 7분

# 2. 감시할 키워드 목록 (원본 뒤에 추가 키워드를 이어 붙임)
BASE_KEYWORDS = [
    "삼성전자", "증권", "금", "전쟁", "항공",
    "AI", "부동산", "구리", "에너지", "유가",
    "생성형 AI", "금리", "통신", "화학", "석유",
    "AI 반도체", "주식", "보안", "뷰티", "수혜",
    "인공지능", "현대차", "해킹", "화장품", "로봇",
    "반도체", "SK하이닉스", "제약주", "트럼프 대통령", "게임",
    "배터리", "한국항공우주", "바이오", "젠슨황",
    "2차전지", "방산", "데이터 센터", "엔비디아",
    "원전", "조선", "철강", "외교", "안보", "사이버보안",
    # 추가 키워드 (요청 순서, 맨 뒤)
    "FOMC", "남북", "카카오", "네이버", "헬스케어", "여행",
    "자율주행", "피지컬 AI", "비트코인", "토큰", "의료", "기아자동차", "기아차",
    "상장주", "IPO", "상장일", "상장",
]

KEYWORDS = list(dict.fromkeys(BASE_KEYWORDS))

SENT_LINKS_FILE = "sent_links.txt"
RUN_COUNT_FILE = "run_count.txt"
ODD_ARTICLES_FILE = "odd_articles.json"   # 홀수 회차가 보낸 기사를 짝수 회차에 넘겨주는 파일
MAX_SENT_LINKS = 2000                     # 전송 기록은 최근 2000개만 유지
ODD_SEND_LIMIT = 10                       # 홀수 회차에 보내는 기사 개수
MAX_ODD_AGE_SECONDS = 3 * 3600            # 홀수 기사가 3시간보다 오래되면 짝수는 새로 수집
SPLIT_MARK = "===SPLIT==="

# 텔레그램 한 메시지 한도는 4096자(태그와 링크 주소는 세지 않음). 여유를 둔 값
TELEGRAM_VISIBLE_LIMIT = 3900

# 수혜주 소제목 아이콘 (바꾸고 싶으면 여기만 고치세요)
ICON_KOSPI = "🔷"
ICON_KOSDAQ = "🔶"
ICON_LEADER = "🏆"    # 주도주 / 1등주
ICON_CHASER = "🚀"    # 추격주 / 파생주

# 각 종목명 앞에 붙는 작은 밝은색 아이콘 (바꾸고 싶으면 여기만 고치세요. 예: "⭐", "🔸", "🔹", "🟡", "🟢")
ICON_STOCK = "🔸"
# 종목 줄 하나의 최대 길이 (아이콘 포함). 길면 뒤를 '…'로 줄임
STOCK_LINE_MAX = 48

# 테마·섹터 제목 아이콘 (위에서부터 먼저 맞는 것을 사용, 바꾸고 싶으면 여기만 고치세요)
DEFAULT_THEME_ICON = "🔹"
THEME_ICON_RULES = [
    (("상장", "IPO"), "🆕"),
    (("비트코인", "가상자산", "코인", "토큰"), "🪙"),
    (("사이버", "보안", "해킹"), "🔐"),
    (("방산", "국방", "한국항공우주", "안보", "전쟁", "남북", "무기"), "🛡️"),
    (("반도체", "HBM", "하이닉스", "삼성전자", "엔비디아"), "💾"),
    (("AI", "인공지능", "생성형", "로봇", "데이터 센터", "데이터센터", "클라우드"), "🤖"),
    (("바이오", "제약", "헬스케어", "의료", "신약"), "🧬"),
    (("배터리", "2차전지", "이차전지"), "🔋"),
    (("자동차", "현대차", "기아", "자율주행", "전기차"), "🚗"),
    (("철강", "조선", "화학", "구리", "소재", "금속"), "🏭"),
    (("에너지", "유가", "석유", "원전", "전력", "가스"), "⚡"),
    (("부동산", "건설", "리츠"), "🏢"),
    (("금리", "FOMC", "연준", "환율", "금융", "증권", "주식", "은행", "금값"), "📊"),
    (("게임", "엔터", "콘텐츠", "미디어"), "🎮"),
    (("뷰티", "화장품", "화장", "패션"), "💄"),
    (("여행", "항공", "호텔", "관광"), "✈️"),
    (("통신", "네이버", "카카오", "플랫폼", "인터넷"), "📡"),
    (("외교", "정상회담", "무역", "관세", "트럼프"), "🌐"),
]


def mask_sensitive_info(text):
    if not text:
        return text
    for secret, label in (
        (TELEGRAM_BOT_TOKEN, "[SECRET_TOKEN]"),
        (GEMINI_API_KEY, "[SECRET_KEY]"),
        (OPENROUTER_API_KEY, "[SECRET_OPENROUTER]"),
    ):
        if secret and secret in text:
            text = text.replace(secret, label)
    return text


def load_run_count():
    if os.path.exists(RUN_COUNT_FILE):
        try:
            with open(RUN_COUNT_FILE, "r", encoding="utf-8") as f:
                return int(f.read().strip())
        except Exception:
            pass
    return 0


def save_run_count(count):
    try:
        with open(RUN_COUNT_FILE, "w", encoding="utf-8") as f:
            f.write(str(count))
    except Exception:
        pass


def load_sent_links():
    """전송 기록을 순서를 유지한 리스트로 불러옴 (중복 제거, 최근 것이 뒤쪽)"""
    if os.path.exists(SENT_LINKS_FILE):
        try:
            with open(SENT_LINKS_FILE, "r", encoding="utf-8") as f:
                lines = [line.strip() for line in f if line.strip()]
            return list(dict.fromkeys(lines))
        except Exception:
            pass
    return []


def save_sent_links(sent_links):
    """최근 MAX_SENT_LINKS개만 남기고 저장"""
    try:
        with open(SENT_LINKS_FILE, "w", encoding="utf-8") as f:
            for link in sent_links[-MAX_SENT_LINKS:]:
                f.write(f"{link}\n")
    except Exception:
        print("❌ 전송 기록 저장 오류 발생")


def save_odd_articles(articles, run_number):
    """홀수 회차에서 실제로 발송한 기사를 짝수 회차가 쓸 수 있게 저장"""
    try:
        payload = {
            "saved_at": datetime.now(timezone.utc).isoformat(),
            "run": run_number,
            "articles": articles,
        }
        with open(ODD_ARTICLES_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
        print(f"💾 홀수 기사 {len(articles)}건 저장 완료 (짝수 회차용)")
        return True
    except Exception as e:
        print(f"❌ 홀수 기사 저장 오류: {mask_sensitive_info(str(e))}")
        return False


def load_odd_articles():
    """저장된 홀수 기사와 저장 후 경과 시간(초)을 돌려줌. 없으면 (None, None)"""
    if not os.path.exists(ODD_ARTICLES_FILE):
        return None, None
    try:
        with open(ODD_ARTICLES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        articles = data.get("articles") or []
        if not articles:
            return None, None
        saved_at = datetime.fromisoformat(data["saved_at"])
        age = (datetime.now(timezone.utc) - saved_at).total_seconds()
        return articles, age
    except Exception as e:
        print(f"⚠️ 홀수 기사 파일 읽기 실패: {mask_sensitive_info(str(e))}")
        return None, None


def visible_len(text):
    """텔레그램이 세는 글자 수 (태그와 링크 주소는 빼고 계산)"""
    return len(html.unescape(re.sub(r"<[^>]+>", "", text)))


def html_to_plain(text):
    """HTML 메시지를 일반 텍스트로 바꿈 (링크는 '제목 주소' 형태로 남김)"""
    text = re.sub(r"<a href='([^']*)'>(.*?)</a>", r"\2 \1", text)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text)


def _telegram_post(text, use_html):
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "disable_web_page_preview": True
    }
    if use_html:
        payload["parse_mode"] = "HTML"

    data = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})

    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return True, ""
    except urllib.error.HTTPError as e:
        try:
            detail = e.read().decode('utf-8', errors='ignore')[:300]
        except Exception:
            detail = ""
        return False, f"HTTP {e.code} {detail}"
    except Exception as e:
        return False, str(e)


def send_telegram_msg(text):
    """HTML로 먼저 보내고, 실패하면 이유를 로그에 남긴 뒤 일반 텍스트로 다시 보냄"""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return False

    if visible_len(text) <= 4096:
        ok, err = _telegram_post(text, True)
        if ok:
            return True
        print(f"❌ 텔레그램 HTML 발송 오류: {mask_sensitive_info(err)}")
        print("↩️ 일반 텍스트로 다시 보냅니다.")
    else:
        print("⚠️ 메시지가 4096자를 넘어 일반 텍스트(줄임)로 보냅니다.")

    plain = html_to_plain(text)
    if len(plain) > 4000:
        plain = plain[:4000].rstrip() + "\n...(길어서 생략)"
    ok, err = _telegram_post(plain, False)
    if ok:
        return True
    print(f"❌ 텔레그램 일반 텍스트 발송 오류: {mask_sensitive_info(err)}")
    return False


def fetch_rss_news(keyword):
    encoded_keyword = urllib.parse.quote(keyword)
    rss_url = f"https://news.google.com/rss/search?q={encoded_keyword}&hl=ko&gl=KR&ceid=KR:ko"

    req = urllib.request.Request(rss_url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
    articles = []
    kst = timezone(timedelta(hours=9))
    now_kst = datetime.now(kst)

    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            xml_data = response.read().decode('utf-8')
            items = xml_data.split('<item>')

            for item in items[1:]:
                pub_date_str = ""
                if '<pubDate>' in item and '</pubDate>' in item:
                    pub_date_str = item.split('<pubDate>')[1].split('</pubDate>')[0].strip()

                is_within_time_range = False
                pub_formatted = ""

                if pub_date_str:
                    try:
                        dt = parsedate_to_datetime(pub_date_str).astimezone(kst)
                        pub_formatted = dt.strftime("%H:%M")
                        time_diff_seconds = (now_kst - dt).total_seconds()

                        # 최근 90분 이내 뉴스 수집
                        if 0 <= time_diff_seconds <= 5400:
                            is_within_time_range = True
                    except Exception:
                        pass

                if not is_within_time_range:
                    continue

                title = ""
                if '<title>' in item and '</title>' in item:
                    title = item.split('<title>')[1].split('</title>')[0]
                    title = title.replace('<![CDATA[', '').replace(']]>', '').strip()

                link = ""
                if '<link>' in item and '</link>' in item:
                    link = item.split('<link>')[1].split('</link>')[0].strip()

                source = "언론사 미상"
                if '<source' in item and '</source>' in item:
                    try:
                        source = item.split('<source')[1].split('>')[1].split('</source>')[0].strip()
                    except Exception:
                        pass

                if link:
                    articles.append({
                        'keyword': keyword,
                        'title': title,
                        'link': link,
                        'source': source,
                        'pub_time': pub_formatted
                    })
    except Exception as e:
        print(f"⚠️ [{keyword}] 뉴스 수집 지연/차단 무시: {mask_sensitive_info(str(e))}")

    return articles


def collect_articles(sent_set, include_sent=False, max_seconds=COLLECT_MAX_SECONDS):
    """키워드를 섞어서 돌며 키워드당 새 기사 1개씩 모으고, 모은 기사도 섞어서 돌려줌
    max_seconds를 넘기면 거기까지 모은 기사로 진행"""
    collected = []
    shuffled_keywords = list(KEYWORDS)
    random.shuffle(shuffled_keywords)
    start = time.time()

    # 429 방지를 위해 0.4초 간격
    for keyword in shuffled_keywords:
        if time.time() - start > max_seconds:
            print(f"⏱️ 수집 시간 {max_seconds}초 초과, 지금까지 모은 기사 {len(collected)}건으로 진행합니다.")
            break
        articles = fetch_rss_news(keyword)
        for article in articles:
            if include_sent or article['link'] not in sent_set:
                collected.append(article)
                break
        time.sleep(0.4)

    random.shuffle(collected)
    return collected


def build_prompt(articles_list):
    news_text_block = ""
    for idx, item in enumerate(articles_list[:15], 1):
        safe_src = html.escape(item['source'])
        news_text_block += f"{idx}. [{item['keyword']}] {item['title']} ({safe_src}, {item['pub_time']})\n"

    return f"""
다음은 직전 홀수 회차에서 텔레그램으로 발송된 실시간 뉴스 목록입니다. 이 뉴스들의 내용을 토대로 투자 브리핑을 작성해 주세요.

[뉴스 목록]
{news_text_block}

[작성 조건]
1. 먼저 "테마 및 섹터별 주요 동향"을 작성할 것. 위 뉴스에서 읽히는 테마/섹터별로 핵심 동향과 투자 포인트를 짧게 요약하고, 뉴스에 없는 내용은 지어내지 말 것. 각 테마/섹터 제목은 한 줄에 "■ 테마명" 형식(예: ■ 반도체)으로 쓰고(제목 앞에 이모지는 붙이지 말 것), 그 아래 줄에 "- "로 시작하는 핵심 동향과 투자 포인트를 1~2줄로 적을 것.
2. 동향 요약이 끝나면 한 줄에 {SPLIT_MARK} 만 단독으로 적고, 그 아래에 "시장 수혜주 추천 및 상세"를 작성할 것.
3. 시장 수혜주는 반드시 아래 4개 항목을 모두 포함하고, 각 항목마다 정확히 5종목씩 총 20종목을 적을 것:
   [코스피 수혜주]
   - 주도주 / 1등주 (5개)
   - 추격주 / 파생주 (5개)
   [코스닥 수혜주]
   - 주도주 / 1등주 (5개)
   - 추격주 / 파생주 (5개)
4. 각 종목은 한 줄로 "종목명 - 수혜 이유(위 뉴스와 연결, 25자 내외)" 형식으로 쓸 것. 줄 맨 앞에 번호, 별표, 불릿(-, •) 같은 기호는 붙이지 말고 종목명부터 바로 시작할 것. 종목코드는 정확하지 않을 수 있으니 쓰지 말 것.
5. 시가총액 상위 대형주는 제외하고, 성장성 있는 일반 중소형주 위주로 선정할 것.
6. 텔레그램 전송용이므로 분량이 너무 길어지지 않게 핵심만 압축해서 작성할 것.
7. 마크다운 기호(**, #, ```)와 HTML 태그는 쓰지 말고 일반 텍스트와 이모지, 줄바꿈만 사용할 것.
"""


def build_gemini_config():
    """답변이 오래 걸리는 '깊은 생각' 단계를 낮춰 시간 초과(504)를 줄임. 쓸 수 없는 환경이면 None"""
    if not GEMINI_THINKING_LEVEL:
        return None
    try:
        return types.GenerateContentConfig(
            thinking_config=types.ThinkingConfig(thinking_level=GEMINI_THINKING_LEVEL)
        )
    except Exception:
        return None


def call_gemini(client, model_name, prompt, deadline):
    """Gemini 호출. 503(서버 바쁨)이면 잠깐 쉬었다가 다시 시도, 404/429/504 등은 바로 다음 모델로.
    deadline(시각)을 넘기면 더 시도하지 않음"""
    config = build_gemini_config()
    attempt = 0
    while attempt < GEMINI_RETRIES:
        if time.time() > deadline:
            print(f"⏱️ AI 시간 예산 초과, 모델 {model_name} 시도를 중단합니다.")
            return None
        attempt += 1
        try:
            if config is not None:
                response = client.models.generate_content(model=model_name, contents=prompt, config=config)
            else:
                response = client.models.generate_content(model=model_name, contents=prompt)
            if response and response.text:
                return response.text
            print(f"⚠️ 모델 {model_name}: 빈 응답")
            return None
        except Exception as e:
            msg = str(e)
            print(f"⚠️ 모델 {model_name} 호출 실패 ({attempt}/{GEMINI_RETRIES}): {mask_sensitive_info(msg)}")

            # 이 모델이 '생각 단계 설정'을 거부하면(400) 설정 없이 바로 다시 시도 (시도 횟수에는 넣지 않음)
            if config is not None and ("400" in msg or "INVALID_ARGUMENT" in msg):
                print("   ↩️ 생각 단계 설정 없이 다시 시도합니다.")
                config = None
                attempt -= 1
                continue

            if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                print("   ⛔ 사용 한도가 찬 모델입니다. 다음 모델로 넘어갑니다.")
                return None
            if "504" in msg or "DEADLINE_EXCEEDED" in msg:
                print("   ⛔ 시간 안에 답이 안 끝났습니다. 다음 모델로 넘어갑니다.")
                return None

            is_busy = ("503" in msg) or ("UNAVAILABLE" in msg)
            if is_busy and attempt < GEMINI_RETRIES:
                wait = 5 * attempt
                print(f"   ⏳ 서버가 바쁩니다. {wait}초 뒤 다시 시도합니다.")
                time.sleep(wait)
                continue
            return None
    return None


def _model_version(name):
    """모델 이름 속 첫 숫자(버전)를 숫자로 바꿈. 예: gemini-3.7-flash -> 3.7"""
    nums = re.findall(r"\d+(?:\.\d+)?", name)
    return float(nums[0]) if nums else 0.0


def get_gemini_models(client):
    """지정한 모델 + 계정에서 실제로 쓸 수 있는 flash 모델을 자동으로 추가 (모델마다 하루 한도가 따로 있음)"""
    models = list(GEMINI_MODELS)
    try:
        # omni/preview/exp 계열은 무료 한도가 0인 경우가 많아 제외
        bad = ("image", "tts", "live", "audio", "embed", "native", "robotics",
               "computer", "vision", "imagen", "veo", "gemma", "learnlm",
               "omni", "preview", "exp")
        found = []
        for m in client.models.list():
            name = (getattr(m, "name", "") or "").replace("models/", "")
            actions = getattr(m, "supported_actions", None) or []
            if "flash" not in name or any(b in name for b in bad):
                continue
            if actions and "generateContent" not in actions:
                continue
            if name not in models:
                found.append(name)
        found.sort(key=lambda n: (_model_version(n), n), reverse=True)  # 버전 숫자가 큰(최신) 모델부터
        models += found[:GEMINI_AUTO_EXTRA]
        print(f"🔎 Gemini 시도 순서: {models}")
    except Exception as e:
        print(f"⚠️ Gemini 모델 목록 조회 실패(기본 목록만 사용): {mask_sensitive_info(str(e))}")
    return models


def get_openrouter_models():
    """OpenRouter에서 지금 쓸 수 있는 무료 텍스트 모델을 자동으로 고름 (직접 지정하면 그것을 우선 사용)
    별칭(~로 시작)은 같은 모델이 중복되므로 빼고, 제공사가 서로 다른 모델을 골라 한쪽이 막혀도 다른 쪽으로 넘어가게 함"""
    manual = (os.environ.get("OPENROUTER_MODEL") or "").strip()
    if manual:
        return [m.strip() for m in manual.split(",") if m.strip()]

    try:
        req = urllib.request.Request(
            "https://openrouter.ai/api/v1/models",
            headers={"User-Agent": "Mozilla/5.0 (compatible; NewsBot/1.0)"},
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode('utf-8'))

        all_ids = set()
        free_models = []
        for m in data.get("data", []):
            model_id = m.get("id", "")
            all_ids.add(model_id)
            if model_id.startswith("~"):
                continue
            pricing = m.get("pricing") or {}
            modality = (m.get("architecture") or {}).get("modality", "")
            is_free = str(pricing.get("prompt")) == "0" and str(pricing.get("completion")) == "0"
            bad_words = ("toolcall", "embed", "moderation", "guard", "safeguard", "tts", "image", "audio", "whisper", "rerank")
            if any(b in model_id.lower() for b in bad_words):
                continue
            if model_id.endswith(":free") and is_free and modality.endswith("->text"):
                free_models.append((m.get("context_length") or 0, model_id))

        free_models.sort(reverse=True)  # 문맥 길이가 큰 모델부터
        chosen = []
        seen_providers = set()
        for _, mid in free_models:
            provider = mid.split("/")[0]
            if provider in seen_providers:
                continue
            seen_providers.add(provider)
            chosen.append(mid)
            if len(chosen) >= OPENROUTER_AUTO_COUNT:
                break

        # OpenRouter가 목록에 무료 자동 선택 모델(openrouter/free)을 제공하면 마지막 예비로 추가
        if "openrouter/free" in all_ids and "openrouter/free" not in chosen:
            chosen.append("openrouter/free")

        print(f"🔎 OpenRouter 무료 모델 자동 선택: {chosen}")
        return chosen
    except Exception as e:
        print(f"⚠️ OpenRouter 모델 목록 조회 실패: {mask_sensitive_info(str(e))}")
        return []


def call_openrouter(prompt, model_name):
    body = json.dumps({
        "model": model_name,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.5,
    }).encode('utf-8')
    req = urllib.request.Request(
        "https://openrouter.ai/api/v1/chat/completions",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {OPENROUTER_API_KEY}",
            "User-Agent": "Mozilla/5.0 (compatible; NewsBot/1.0)",
            "X-Title": "News Briefing Bot",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=OPENROUTER_TIMEOUT) as resp:
            data = json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        # 오류 이유(본문)를 같이 보여줌
        try:
            detail = e.read().decode('utf-8', errors='ignore')[:300]
        except Exception:
            detail = ""
        raise RuntimeError(f"HTTP {e.code} {detail}")
    return data["choices"][0]["message"]["content"]


def generate_ai_integrated_report(articles_list):
    prompt = build_prompt(articles_list)
    deadline = time.time() + AI_TOTAL_BUDGET_SECONDS

    # 1단계: Gemini 모델들 순서대로 시도
    if GEMINI_API_KEY:
        client = genai.Client(
            api_key=GEMINI_API_KEY,
            http_options=types.HttpOptions(timeout=GEMINI_TIMEOUT_MS),
        )
        for model_name in get_gemini_models(client):
            if time.time() > deadline:
                break
            text = call_gemini(client, model_name, prompt, deadline)
            if text:
                print(f"✅ AI 생성 성공: {model_name}")
                return text
    else:
        print("⚠️ GEMINI_API_KEY가 비어 있어 Gemini를 건너뛰었습니다.")

    # 2단계: OpenRouter 예비 호출 (무료 모델 자동 선택)
    if OPENROUTER_API_KEY:
        for model_name in get_openrouter_models():
            if time.time() > deadline:
                print("⏱️ AI 시간 예산 초과, OpenRouter 시도를 중단합니다.")
                break
            for attempt in (1, 2):
                try:
                    text = call_openrouter(prompt, model_name)
                    if text:
                        print(f"✅ AI 생성 성공: OpenRouter {model_name}")
                        return text
                    print(f"⚠️ OpenRouter {model_name}: 빈 응답")
                    break
                except Exception as e:
                    msg = str(e)
                    print(f"⚠️ OpenRouter {model_name} 호출 실패 ({attempt}/2): {mask_sensitive_info(msg)}")
                    # 429(잠시 제한)는 잠깐 쉬었다가 한 번만 더 시도
                    if "429" in msg and attempt == 1 and time.time() < deadline:
                        print(f"   ⏳ {OPENROUTER_RETRY_WAIT}초 뒤 한 번 더 시도합니다.")
                        time.sleep(OPENROUTER_RETRY_WAIT)
                        continue
                    break
    else:
        print("⚠️ OPENROUTER_API_KEY가 비어 있어 OpenRouter를 건너뛰었습니다.")

    return None


def pick_theme_icon(title):
    """테마/섹터 이름에 맞는 아이콘을 고름 (맞는 것이 없으면 기본 아이콘)"""
    upper = title.upper()
    for words, icon in THEME_ICON_RULES:
        if any(w.upper() in upper for w in words):
            return icon
    return DEFAULT_THEME_ICON


def _guess_theme_title(raw, lines, idx):
    """'■' 표시가 없을 때만 쓰는 예비 방식: 짧고 문장이 아닌 줄을 제목으로 추정"""
    if not raw or raw.startswith(("-", "•", "·", "▪", "▫", "※", "* ")):
        return None
    plain = raw.replace("**", "").strip()
    plain = re.sub(r"^#+\s*", "", plain)
    plain = re.sub(r"^\d+[.)]\s*", "", plain)
    if not plain or len(plain) > 25:
        return None
    if "주요 동향" in plain or "수혜주" in plain or " - " in plain:
        return None
    if re.search(r"(?:[.!?。]|다|요|음)$", plain):
        return None
    nxt = next((l.strip() for l in lines[idx + 1:] if l.strip()), "")
    if not nxt:
        return None
    return plain


def decorate_theme_sections(text):
    """'테마 및 섹터별 주요 동향'의 테마 제목 앞에 아이콘을 붙이고 굵게 표시.
    AI가 '■ 테마명' 형식으로 쓰면 그 줄을, 아니면 짧은 제목 줄을 추정해서 처리 (본문 줄은 건드리지 않음)"""
    lines = text.split("\n")
    has_marker = any(l.strip().startswith("■") for l in lines)
    out = []
    for idx, line in enumerate(lines):
        raw = line.strip()
        title = None
        if raw.startswith("■"):
            title = raw.lstrip("■").strip()
        elif not has_marker:
            title = _guess_theme_title(raw, lines, idx)

        if title is not None:
            clean = title.replace("**", "").replace("[", "").replace("]", "").strip()
            clean = re.sub(r"^[^\w]+", "", clean)      # AI가 붙인 이모지/기호 제거
            clean = clean.rstrip(":：").strip()
            if clean:
                out.append(f"**{pick_theme_icon(clean)} {clean}**")
                continue
        out.append(line)
    return "\n".join(out)


def _heading_core(line):
    """소제목 판별용: 앞쪽 기호·이모지·번호·별표를 걷어낸 글자"""
    s = line.replace("**", "").strip()
    s = re.sub(r"^[^\w]+", "", s)
    s = re.sub(r"^\d+[.)]\s*", "", s)
    return s


def _stock_line_with_icon(line):
    """종목 줄('종목명 - 이유') 맨 앞의 번호/불릿을 걷어내고 작은 아이콘을 붙임.
    종목 줄이 아니면 None"""
    stripped = line.strip()
    if " - " not in stripped or stripped.startswith("**"):
        return None
    # AI가 붙인 불릿(-, *, •, ·, ▪, ▫)이나 '1.' 같은 번호 제거
    body = re.sub(r"^(?:[-*•·▪▫]+\s*|\d+[.)]\s+)", "", stripped)
    body = body.replace("**", "").strip()
    if not body or " - " not in body:
        return None
    return f"{ICON_STOCK} {body}"


def decorate_stock_sections(text):
    """수혜주 글의 소제목(코스피/코스닥 수혜주, 주도주, 추격주/파생주) 앞에 아이콘을 붙이고 굵게 표시.
    AI가 소제목을 조금 다르게 써도 같은 모양으로 맞추고, 각 종목 줄 앞에는 작은 아이콘을 붙임"""
    out = []
    for line in text.split("\n"):
        core = _heading_core(line)
        short = 0 < len(core) <= 40

        if short and core.startswith("코스피") and "수혜주" in core:
            out.append(f"**{ICON_KOSPI} [코스피 수혜주]**")
        elif short and core.startswith("코스닥") and "수혜주" in core:
            out.append(f"**{ICON_KOSDAQ} [코스닥 수혜주]**")
        elif short and core.startswith("주도주"):
            out.append(f"**{ICON_LEADER} 주도주 / 1등주 (5개)**")
        elif short and (core.startswith("추격주") or core.startswith("파생주")):
            out.append(f"**{ICON_CHASER} 추격주 / 파생주 (5개)**")
        else:
            stock = _stock_line_with_icon(line)
            out.append(stock if stock is not None else line)
    return "\n".join(out)


def widen_paragraph_spacing(text):
    """굵은 소제목 줄 앞과 종목 줄 사이에 빈 줄을 하나씩 넣어 간격을 넓힘 (연속된 빈 줄은 하나로 정리)"""
    out = []
    for line in text.strip().split("\n"):
        is_heading = line.startswith("**") and line.endswith("**") and len(line) > 4
        is_stock = line.startswith(ICON_STOCK)
        if not line.strip():
            if out and out[-1] != "":
                out.append("")
            continue
        if is_heading and out and out[-1] != "":
            out.append("")
        # 종목 줄이 바로 앞 종목 줄과 붙어 있으면 사이에 빈 줄 추가
        if is_stock and out and out[-1].startswith(ICON_STOCK):
            out.append("")
        out.append(line)
    return "\n".join(out)


def compact_stock_lines(text, max_line=STOCK_LINE_MAX):
    """너무 긴 종목 줄('종목명 - 이유')만 줄여서 20개 종목이 모두 들어가게 함 (소제목은 그대로)"""
    out = []
    for line in text.split("\n"):
        stripped = line.strip()
        if " - " in stripped and not stripped.startswith("**") and len(stripped) > max_line:
            line = stripped[:max_line - 1].rstrip() + "…"
        out.append(line)
    return "\n".join(out)


def to_telegram_html(text):
    """AI 결과를 텔레그램 HTML에 안전하게 변환 (이스케이프 → **굵게** 처리)"""
    text = html.escape(text.strip())
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"^#+\s*", "", text, flags=re.MULTILINE)
    return text


def fit_to_telegram_html(text, max_len):
    """변환 후 글자 수가 max_len 이하가 되도록 뒤쪽 줄부터 줄임 (태그가 중간에 잘리지 않음)"""
    text = text.strip()
    cut = False
    while True:
        body = text + ("\n...(길어서 생략)" if cut else "")
        converted = to_telegram_html(body)
        if visible_len(converted) <= max_len or not text:
            return converted
        idx = text.rfind("\n")
        text = text[:idx].rstrip() if idx > 0 else text[:int(len(text) * 0.8)]
        cut = True


def fit_stock_text(text, max_len):
    """수혜주 글 맞추기: 그대로 → 종목 줄 줄이기 → (그래도 길면) 뒤쪽 줄 생략 순서"""
    converted = to_telegram_html(text)
    if visible_len(converted) <= max_len:
        return converted
    compact = compact_stock_lines(text)
    converted = to_telegram_html(compact)
    if visible_len(converted) <= max_len:
        return converted
    return fit_to_telegram_html(compact, max_len)


def split_ai_report(ai_content):
    if SPLIT_MARK in ai_content:
        p1, p2 = ai_content.split(SPLIT_MARK, 1)
        return p1, p2
    idx = ai_content.find("[코스피 수혜주]")
    if idx != -1:
        return ai_content[:idx], ai_content[idx:]
    mid = len(ai_content) // 2
    return ai_content[:mid], ai_content[mid:]


def build_news_list_message(title_line, articles, limit=10):
    message = f"{title_line}\n\n"
    for item in articles[:limit]:
        safe_title = html.escape(item['title'])
        safe_kw = html.escape(item['keyword'])
        message += f"<b>[{safe_kw}]</b> {safe_title}\n🔗 <a href='{item['link']}'>기사 보기</a>\n\n"
    return message


def build_link_footer(articles, limit=5):
    footer = "\n\n<b>📌 분석에 사용한 주요 기사:</b>\n"
    for item in articles[:limit]:
        short_title = item['title'][:45] + ("…" if len(item['title']) > 45 else "")
        safe_title = html.escape(short_title)
        safe_kw = html.escape(item['keyword'])
        footer += f"• [{safe_kw}] <a href='{item['link']}'>{safe_title}</a>\n"
    footer += "\n※ AI가 뉴스 제목을 보고 정리한 참고용 의견이며 투자 판단과 책임은 본인에게 있습니다."
    return footer


def main():
    kst = timezone(timedelta(hours=9))
    now_kst = datetime.now(kst)
    current_total_minutes = now_kst.hour * 60 + now_kst.minute

    start_minutes = 4 * 60          # 새벽 4시
    end_minutes = 23 * 60 + 50      # 밤 11시 50분

    # 테스트(수동 odd/even)는 운영 시간과 관계없이 실행
    if not IS_TEST and not (start_minutes <= current_total_minutes <= end_minutes):
        print(f"😴 현재 시각({now_kst.strftime('%H:%M')})은 운영 시간(04:00 ~ 23:50)이 아닙니다. 대기합니다.")
        return

    print(f"🚀 실시간 뉴스 수집 봇 실행... (RUN_MODE={RUN_MODE})")
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("🚨 필수 보안 설정: TELEGRAM_BOT_TOKEN 또는 TELEGRAM_CHAT_ID 환경 변수가 설정되지 않았습니다.")
        return

    # 회차 결정: 테스트는 회차를 올리지 않고 선택한 모드로 고정
    if RUN_MODE == "even":
        current_run = load_run_count()
        is_odd = False
    elif RUN_MODE == "odd":
        current_run = load_run_count()
        is_odd = True
    else:
        current_run = load_run_count() + 1
        save_run_count(current_run)
        is_odd = (current_run % 2 != 0)

    run_label = "테스트" if IS_TEST else f"{current_run}회차"
    print(f"ℹ️ 실행: {run_label} ({'홀수: 순수 기사/링크 모음' if is_odd else '짝수: 홀수 기사 기반 AI 브리핑 + 수혜주'})")

    sent_links = load_sent_links()          # 순서 유지 리스트 (저장용)
    sent_set = set(sent_links)              # 빠른 중복 확인용

    # ------------------------------------------------------------------
    # [홀수 회차] 새 기사 수집 → 10개 발송 → 발송한 기사를 짝수 회차용으로 저장
    # ------------------------------------------------------------------
    if is_odd:
        collected = collect_articles(sent_set, include_sent=IS_TEST)

        if not collected:
            print("ℹ️ 수집된 신규 뉴스가 없습니다.")
            return

        shown = collected[:ODD_SEND_LIMIT]
        message = build_news_list_message(
            f"🚨 <b>[실시간 신규 뉴스 모음 ({run_label})]</b>",
            shown,
            limit=ODD_SEND_LIMIT
        )

        if send_telegram_msg(message):
            # 짝수 회차가 이 기사들을 쓰도록 저장 (테스트 odd도 저장)
            save_odd_articles(shown, current_run)

            # 실제로 보낸 기사만 '전송 완료'로 기록 (테스트는 기록하지 않음)
            if not IS_TEST:
                for item in shown:
                    if item['link'] not in sent_set:
                        sent_links.append(item['link'])
                        sent_set.add(item['link'])
                save_sent_links(sent_links)
            print(f"🎉 {run_label}(홀수) 발송 완료했습니다.")
        else:
            print("⚠️ 텔레그램 전송 중 오류가 발생했습니다.")
        return

    # ------------------------------------------------------------------
    # [짝수 회차] 홀수 회차 기사 불러오기 → AI 브리핑(1부) + 수혜주(2부) 발송
    # ------------------------------------------------------------------
    odd_articles, age = load_odd_articles()
    use_odd = False

    if odd_articles:
        if IS_TEST or age <= MAX_ODD_AGE_SECONDS:
            use_odd = True
        else:
            print(f"⚠️ 홀수 기사가 {int(age // 60)}분 전 것이라 오래되어 새로 수집합니다.")
    else:
        print("⚠️ 저장된 홀수 기사가 없어 새로 수집합니다.")

    if use_odd:
        articles = odd_articles
        basis_note = f"📰 직전 홀수 회차 뉴스 {len(articles)}건 기준"
        print(f"📥 홀수 회차 기사 {len(articles)}건 사용 (저장 후 {int(age // 60)}분 경과)")
    else:
        articles = collect_articles(sent_set, include_sent=IS_TEST)
        basis_note = f"📰 새로 수집한 뉴스 {len(articles)}건 기준 (홀수 기사 없음)"
        if not articles:
            print("ℹ️ 분석할 뉴스가 없습니다.")
            return

    ai_content = generate_ai_integrated_report(articles)

    if not ai_content:
        send_telegram_msg(f"⚠️ <b>[AI 일시 장애 ({run_label})]</b>\n이번 짝수 회차 브리핑은 건너뜁니다. 다음 홀수 회차에 새 기사가 이어서 발송됩니다.")
        print("⚠️ AI 생성 실패로 짝수 브리핑을 건너뛰었습니다.")
        return

    raw1, raw2 = split_ai_report(ai_content)
    raw1 = decorate_theme_sections(raw1)   # 테마/섹터 제목에 아이콘 붙이기
    raw2 = decorate_stock_sections(raw2)   # 수혜주 소제목 + 종목 줄 앞에 아이콘 붙이기
    raw1 = widen_paragraph_spacing(raw1)   # 테마 문단 사이 간격 넓히기
    raw2 = widen_paragraph_spacing(raw2)   # 수혜주 문단 사이 간격 넓히기

    # 점검용 로그 (왜 빠졌는지 바로 확인할 수 있게)
    theme_count = sum(1 for l in raw1.split("\n") if l.startswith("**") and l.endswith("**"))
    stock_heads = sum(1 for l in raw2.split("\n") if l.startswith("**") and l.endswith("**"))
    stock_lines = sum(1 for l in raw2.split("\n") if " - " in l and not l.startswith("**"))
    print(f"🧾 AI 결과 {len(ai_content)}자 | 분리표시 {'있음' if SPLIT_MARK in ai_content else '없음(대체 분리)'} "
          f"| 테마 제목 {theme_count}개 | 수혜주 소제목 {stock_heads}/6개 | 종목 줄 {stock_lines}/20개")
    if stock_lines < 20:
        print("⚠️ 종목 줄이 20개보다 적습니다. AI 응답이 짧게 끝났거나 형식이 달랐을 수 있습니다.")

    # 1부: 테마 및 섹터별 주요 동향
    header1 = (
        f"🤖 <b>[테마 및 섹터별 주요 동향 ({run_label} - 1/2부)]</b>\n"
        f"{html.escape(basis_note)}\n\n"
    )
    budget1 = max(500, TELEGRAM_VISIBLE_LIMIT - visible_len(header1))
    part1_text = header1 + fit_to_telegram_html(raw1, budget1)

    # 2부: 시장 수혜주 (뒤에 붙는 기사 링크 길이를 먼저 빼고 AI 글에 남은 자리를 줌)
    header2 = f"📈 <b>[시장 수혜주 추천 및 상세 ({run_label} - 2/2부)]</b>\n\n"
    footer2 = build_link_footer(articles)
    budget2 = max(800, TELEGRAM_VISIBLE_LIMIT - visible_len(header2) - visible_len(footer2))
    part2_text = header2 + fit_stock_text(raw2, budget2) + footer2
    print(f"📏 1부 {visible_len(part1_text)}자 / 2부 {visible_len(part2_text)}자 (한도 4096자)")

    print("📤 짝수 1부(테마/섹터 동향) 전송 중...")
    ok1 = send_telegram_msg(part1_text)
    time.sleep(1)
    print("📤 짝수 2부(수혜주) 전송 중...")
    ok2 = send_telegram_msg(part2_text)

    if ok1 and ok2:
        print(f"🎉 {run_label}(짝수) 발송 완료했습니다.")
    else:
        print(f"⚠️ 텔레그램 전송 중 오류가 발생했습니다. (1부 {'성공' if ok1 else '실패'}, 2부 {'성공' if ok2 else '실패'})")


if __name__ == '__main__':
    main()
