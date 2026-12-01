import os
import json
import html
import random
import re
import time
import urllib.request
import urllib.parse
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from google import genai

# 1. 환경 변수에서 설정값 불러오기
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY")  # 없으면 OpenRouter 단계는 건너뜀

# 실행 모드: auto(회차 자동 홀/짝) | odd(기사 모음 테스트) | even(AI 브리핑+수혜주 테스트)
RUN_MODE = (os.environ.get("RUN_MODE") or "auto").strip().lower()
IS_TEST = RUN_MODE in ("odd", "even")

# AI 모델 설정 (모델명은 각 콘솔/사이트에서 사용 가능한 이름인지 확인 후 바꾸세요)
GEMINI_MODELS = ['gemini-3.6-flash', 'gemini-2.5-flash']
OPENROUTER_MODELS = [
    "meta-llama/llama-3.3-70b-instruct:free",
    "google/gemini-2.0-flash-exp:free",
]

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
]

KEYWORDS = list(dict.fromkeys(BASE_KEYWORDS))

SENT_LINKS_FILE = "sent_links.txt"
RUN_COUNT_FILE = "run_count.txt"
MAX_SENT_LINKS = 2000   # 전송 기록은 최근 2000개만 유지 (파일이 계속 커지는 것 방지)
SPLIT_MARK = "===SPLIT==="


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


def send_telegram_msg(text):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return False

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"

    # 안전장치: 각 메시지는 아래 함수들에서 미리 길이를 맞추므로 보통 여기서 잘리지 않음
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


def build_prompt(articles_list):
    news_text_block = ""
    for idx, item in enumerate(articles_list[:15], 1):
        safe_src = html.escape(item['source'])
        news_text_block += f"{idx}. [{item['keyword']}] {item['title']} ({safe_src}, {item['pub_time']})\n"

    return f"""
다음은 다양한 분야에서 수집된 실시간 시장 뉴스 목록입니다. 이 데이터를 바탕으로 간결하고 핵심만 담긴 투자 브리핑 리포트를 작성해 주세요.

[뉴스 목록]
{news_text_block}

[작성 조건]
1. 특정 테마에 치우치지 말고 AI, 반도체, 바이오, 방산, 철강, 사이버보안, 증권 등 다양한 분야의 핵심 이슈를 골고루 [테마] 및 [섹터]별 동향과 포인트를 요약할 것.
2. 테마/섹터 요약이 끝나면 한 줄에 {SPLIT_MARK} 만 단독으로 적고, 그 아래에 [시장 수혜주 추천] 섹션을 작성할 것.
3. 시가총액 상위 대형주는 철저히 제외하고, 성장성 있는 일반 중소형주 위주로 선정할 것:
   - [코스피 수혜주] (주도주/1등주 5개, 추격주/파생주 5개)
   - [코스닥 수혜주] (주도주/1등주 5개, 추격주/파생주 5개)
4. 텔레그램 전송용이므로 분량이 너무 길어지지 않게 핵심만 압축해서 작성할 것.
5. 마크다운 기호(**, #, ```)와 HTML 태그는 쓰지 말고 일반 텍스트와 이모지, 줄바꿈만 사용할 것.
"""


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
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = json.loads(resp.read().decode('utf-8'))
    return data["choices"][0]["message"]["content"]


def generate_ai_integrated_report(articles_list):
    prompt = build_prompt(articles_list)

    # 1단계: Gemini 모델들 순서대로 시도
    if GEMINI_API_KEY:
        client = genai.Client(api_key=GEMINI_API_KEY)
        for model_name in GEMINI_MODELS:
            try:
                response = client.models.generate_content(model=model_name, contents=prompt)
                if response and response.text:
                    print(f"✅ AI 생성 성공: {model_name}")
                    return response.text
            except Exception as e:
                print(f"⚠️ 모델 {model_name} 호출 실패: {mask_sensitive_info(str(e))}")
                time.sleep(1)

    # 2단계: OpenRouter 예비 호출 (모델 목록 순서대로)
    if OPENROUTER_API_KEY:
        for model_name in OPENROUTER_MODELS:
            try:
                text = call_openrouter(prompt, model_name)
                if text:
                    print(f"✅ AI 생성 성공: OpenRouter {model_name}")
                    return text
            except Exception as e:
                print(f"⚠️ OpenRouter {model_name} 호출 실패: {mask_sensitive_info(str(e))}")
                time.sleep(1)

    return None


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
    idx = ai_content.find("[시장 수혜주 추천]")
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
    footer = "\n\n<b>📌 주요 기사 링크:</b>\n"
    for item in articles[:limit]:
        safe_title = html.escape(item['title'])
        safe_kw = html.escape(item['keyword'])
        footer += f"• [{safe_kw}] <a href='{item['link']}'>{safe_title}</a>\n"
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
    print(f"ℹ️ 실행: {run_label} ({'홀수: 순수 기사/링크 모음' if is_odd else '짝수: AI 브리핑 + 수혜주 2분할 발송'})")

    sent_links = load_sent_links()          # 순서 유지 리스트 (저장용)
    sent_set = set(sent_links)              # 빠른 중복 확인용
    collected_articles = []

    # 키워드 셔플
    shuffled_keywords = list(KEYWORDS)
    random.shuffle(shuffled_keywords)

    # 429 방지를 위해 0.4초 간격
    for keyword in shuffled_keywords:
        articles = fetch_rss_news(keyword)
        for article in articles:
            # 테스트 모드는 이미 보낸 기사도 포함해서 확인 가능하게 함
            if IS_TEST or article['link'] not in sent_set:
                collected_articles.append(article)
                break
        time.sleep(0.4)

    if not collected_articles:
        print("ℹ️ 수집된 신규 뉴스가 없습니다.")
        return

    # 기사 셔플
    random.shuffle(collected_articles)
    success_all = False

    if is_odd:
        message = build_news_list_message(
            f"🚨 <b>[실시간 신규 뉴스 모음 ({run_label})]</b>",
            collected_articles
        )
        success_all = send_telegram_msg(message)
    else:
        ai_content = generate_ai_integrated_report(collected_articles)

        if ai_content:
            raw1, raw2 = split_ai_report(ai_content)
            part1_text = f"🤖 <b>[AI 실시간 뉴스 & 테마/섹터 분석 ({run_label} - 1/2부)]</b>\n\n{to_telegram_html(raw1, 3500)}"
            # 2부는 뒤에 기사 링크가 붙으므로 AI 글을 먼저 줄여서 총 길이를 맞춤
            part2_text = f"📈 <b>[시장 수혜주 추천 및 상세 ({run_label} - 2/2부)]</b>\n\n{to_telegram_html(raw2, 2700)}"
            part2_text += build_link_footer(collected_articles)

            print("📤 짝수 1부(브리핑) 전송 중...")
            res1 = send_telegram_msg(part1_text)
            if res1:
                time.sleep(1)
                print("📤 짝수 2부(수혜주) 전송 중...")
                res2 = send_telegram_msg(part2_text)
                if res2:
                    success_all = True
        else:
            message = build_news_list_message(
                f"🚨 <b>[실시간 신규 뉴스 모음 (AI 일시 장애 대체 / {run_label})]</b>",
                collected_articles
            )
            message += build_link_footer(collected_articles)
            success_all = send_telegram_msg(message)

    if success_all:
        # 테스트 모드는 전송 기록을 저장하지 않음 (실제 운영 기사 소진 방지)
        if not IS_TEST:
            for item in collected_articles:
                if item['link'] not in sent_set:
                    sent_links.append(item['link'])
                    sent_set.add(item['link'])
            save_sent_links(sent_links)   # 저장할 때 최근 2000개만 남김
        print(f"🎉 {run_label}({'홀수' if is_odd else '짝수'}) 발송 완료했습니다.")
    else:
        print("⚠️ 텔레그램 전송 중 오류가 발생했습니다.")


if __name__ == '__main__':
    main()
