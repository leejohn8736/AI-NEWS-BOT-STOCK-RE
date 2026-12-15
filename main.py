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
GEMINI_TIMEOUT_MS = 60000   # Gemini 1회 호출 최대 대기 시간 (밀리초, 60초)
GEMINI_AUTO_EXTRA = 3       # 위 목록이 모두 실패하면 계정에서 쓸 수 있는 flash 모델을 자동으로 최대 몇 개 더 시도할지
OPENROUTER_AUTO_COUNT = 3   # OpenRouter 무료 모델을 자동으로 몇 개까지 시도할지
OPENROUTER_TIMEOUT = 45     # OpenRouter 1회 호출 최대 대기 시간 (초)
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

# 수혜주 소제목 아이콘 (바꾸고 싶으면 여기만 고치세요)
ICON_KOSPI = "🔷"
ICON_KOSDAQ = "🔶"
ICON_LEADER = "🏆"    # 주도주 / 1등주
ICON_CHASER = "🚀"    # 추격주 / 파생주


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


def send_telegram_msg(text):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return False

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"

    # 안전장치: 각 메시지는 미리 길이를 맞추므로 보통 여기서 잘리지 않음
    if len(text) > 4000:
        text = text[:4000]

    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True
    }

    data = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})

    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return True
    except Exception as e:
        print(f"❌ 텔레그램 발송 오류: {mask_sensitive_info(str(e))}")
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
1. 먼저 "테마 및 섹터별 주요 동향"을 작성할 것. 위 뉴스에서 읽히는 테마/섹터별로 핵심 동향과 투자 포인트를 짧게 요약하고, 뉴스에 없는 내용은 지어내지 말 것.
2. 동향 요약이 끝나면 한 줄에 {SPLIT_MARK} 만 단독으로 적고, 그 아래에 "시장 수혜주 추천 및 상세"를 작성할 것.
3. 시장 수혜주는 반드시 아래 4개 항목을 모두 포함하고, 각 항목마다 정확히 5종목씩 총 20종목을 적을 것:
   [코스피 수혜주]
   - 주도주 / 1등주 (5개)
   - 추격주 / 파생주 (5개)
   [코스닥 수혜주]
   - 주도주 / 1등주 (5개)
   - 추격주 / 파생주 (5개)
4. 각 종목은 한 줄로 "종목명 - 수혜 이유(위 뉴스와 연결, 25자 내외)" 형식으로 쓸 것. 종목코드는 정확하지 않을 수 있으니 쓰지 말 것.
5. 시가총액 상위 대형주는 제외하고, 성장성 있는 일반 중소형주 위주로 선정할 것.
6. 텔레그램 전송용이므로 분량이 너무 길어지지 않게 핵심만 압축해서 작성할 것.
7. 마크다운 기호(**, #, ```)와 HTML 태그는 쓰지 말고 일반 텍스트와 이모지, 줄바꿈만 사용할 것.
"""


def call_gemini(client, model_name, prompt, deadline):
    """Gemini 호출. 503(서버 바쁨)이면 잠깐 쉬었다가 다시 시도, 404 등은 바로 포기.
    deadline(시각)을 넘기면 더 시도하지 않음"""
    for attempt in range(1, GEMINI_RETRIES + 1):
        if time.time() > deadline:
            print(f"⏱️ AI 시간 예산 초과, 모델 {model_name} 시도를 중단합니다.")
            return None
        try:
            response = client.models.generate_content(model=model_name, contents=prompt)
            if response and response.text:
                return response.text
            print(f"⚠️ 모델 {model_name}: 빈 응답")
            return None
        except Exception as e:
            msg = str(e)
            print(f"⚠️ 모델 {model_name} 호출 실패 ({attempt}/{GEMINI_RETRIES}): {mask_sensitive_info(msg)}")
            is_busy = ("503" in msg) or ("UNAVAILABLE" in msg)
            if is_busy and attempt < GEMINI_RETRIES:
                wait = 5 * attempt
                print(f"   ⏳ 서버가 바쁩니다. {wait}초 뒤 다시 시도합니다.")
                time.sleep(wait)
                continue
            return None
    return None


def get_gemini_models(client):
    """지정한 모델 + 계정에서 실제로 쓸 수 있는 flash 모델을 자동으로 추가 (모델마다 하루 한도가 따로 있음)"""
    models = list(GEMINI_MODELS)
    try:
        bad = ("image", "tts", "live", "audio", "embed", "native", "robotics",
               "computer", "vision", "imagen", "veo", "gemma", "learnlm")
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
        found.sort(reverse=True)  # 이름이 큰(최신) 모델부터
        models += found[:GEMINI_AUTO_EXTRA]
        print(f"🔎 Gemini 시도 순서: {models}")
    except Exception as e:
        print(f"⚠️ Gemini 모델 목록 조회 실패(기본 목록만 사용): {mask_sensitive_info(str(e))}")
    return models


def get_openrouter_models():
    """OpenRouter에서 지금 쓸 수 있는 무료 텍스트 모델을 자동으로 고름 (직접 지정하면 그것을 우선 사용)"""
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

        free_models = []
        for m in data.get("data", []):
            model_id = m.get("id", "")
            pricing = m.get("pricing") or {}
            modality = (m.get("architecture") or {}).get("modality", "")
            is_free = str(pricing.get("prompt")) == "0" and str(pricing.get("completion")) == "0"
            bad_words = ("toolcall", "embed", "moderation", "guard", "safeguard", "tts", "image", "audio", "whisper", "rerank")
            if any(b in model_id.lower() for b in bad_words):
                continue
            if model_id.endswith(":free") and is_free and modality.endswith("->text"):
                free_models.append((m.get("context_length") or 0, model_id))

        free_models.sort(reverse=True)  # 문맥 길이가 큰 모델부터
        chosen = [mid for _, mid in free_models[:OPENROUTER_AUTO_COUNT]]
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
            try:
                text = call_openrouter(prompt, model_name)
                if text:
                    print(f"✅ AI 생성 성공: OpenRouter {model_name}")
                    return text
                print(f"⚠️ OpenRouter {model_name}: 빈 응답")
            except Exception as e:
                print(f"⚠️ OpenRouter {model_name} 호출 실패: {mask_sensitive_info(str(e))}")
                time.sleep(1)
    else:
        print("⚠️ OPENROUTER_API_KEY가 비어 있어 OpenRouter를 건너뛰었습니다.")

    return None


def decorate_stock_sections(text):
    """수혜주 글의 소제목(코스피/코스닥 수혜주, 주도주, 추격주/파생주) 앞에 아이콘을 붙이고 굵게 표시.
    AI가 소제목을 조금 다르게 써도 같은 모양으로 맞춤 (종목 줄은 건드리지 않음)"""
    out = []
    for line in text.split("\n"):
        # 앞쪽 마크다운 기호/목록 기호/별표 제거한 비교용 문자열
        s = re.sub(r"^[\s\-\*•·▪️▫️#>]+", "", line).strip()
        s = s.replace("**", "").strip()

        # 소제목은 짧고, 종목 줄("종목명 - 이유")이 아니어야 함
        is_heading = (0 < len(s) <= 40) and (" - " not in s)

        if is_heading and "코스피" in s and "수혜주" in s:
            out.append(f"**{ICON_KOSPI} [코스피 수혜주]**")
        elif is_heading and "코스닥" in s and "수혜주" in s:
            out.append(f"**{ICON_KOSDAQ} [코스닥 수혜주]**")
        elif is_heading and "주도주" in s:
            out.append(f"**{ICON_LEADER} 주도주 / 1등주 (5개)**")
        elif is_heading and ("추격주" in s or "파생주" in s):
            out.append(f"**{ICON_CHASER} 추격주 / 파생주 (5개)**")
        else:
            out.append(line)
    return "\n".join(out)


def to_telegram_html(text, max_len=3000):
    """AI 결과를 텔레그램 HTML에 안전하게 변환 (길이 제한 → 이스케이프 → **굵게** 처리)"""
    text = text.strip()
    if len(text) > max_len:
        text = text[:max_len].rstrip() + "\n...(길어서 생략)"
    text = html.escape(text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"^#+\s*", "", text, flags=re.MULTILINE)
    return text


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
        send_telegram_msg(f"⚠️ <b>[AI 일시 장애 ({run_label})]</b>\n이번 짝수 회차 브리핑은 건너뜁니다. 다음 회차에 다시 시도합니다.")
        print("⚠️ AI 생성 실패로 짝수 브리핑을 건너뛰었습니다.")
        return

    raw1, raw2 = split_ai_report(ai_content)
    raw2 = decorate_stock_sections(raw2)   # 수혜주 소제목에 아이콘 붙이기
    part1_text = (
        f"🤖 <b>[테마 및 섹터별 주요 동향 ({run_label} - 1/2부)]</b>\n"
        f"{html.escape(basis_note)}\n\n"
        f"{to_telegram_html(raw1, 3300)}"
    )
    # 2부는 뒤에 기사 링크가 붙으므로 AI 글을 먼저 줄여서 총 길이를 맞춤
    part2_text = (
        f"📈 <b>[시장 수혜주 추천 및 상세 ({run_label} - 2/2부)]</b>\n\n"
        f"{to_telegram_html(raw2, 2500)}"
    )
    part2_text += build_link_footer(articles)

    print("📤 짝수 1부(테마/섹터 동향) 전송 중...")
    if send_telegram_msg(part1_text):
        time.sleep(1)
        print("📤 짝수 2부(수혜주) 전송 중...")
        if send_telegram_msg(part2_text):
            print(f"🎉 {run_label}(짝수) 발송 완료했습니다.")
            return

    print("⚠️ 텔레그램 전송 중 오류가 발생했습니다.")


if __name__ == '__main__':
    main()
