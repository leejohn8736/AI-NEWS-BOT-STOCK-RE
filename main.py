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
    if os.path.exists(SENT_LINKS_FILE):
        try:
            with open(SENT_LINKS_FILE, "r", encoding="utf-8") as f:
                return set(line.strip() for line in f if line.strip())
        except Exception:
            pass
    return set()


def save_sent_links(sent_links):
    try:
        with open(SENT_LINKS_FILE, "w", encoding="utf-8") as f:
            for link in sent_links:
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

    req = urllib.request.Request(rss_url, headers={'User-Agent':
