import csv
import glob
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
import requests

# ================= 설정 =================
ORDER_TYPE = "view"        # 'view'(조회순), 'user'(인기순), 'star'(별점순)
TOP_N_PER_DAY = 10         # 요일별 상위 N개만 수집 (전체 수집 시 None 입력)
REQUEST_DELAY = 0.4        # 요청 간 대기 시간(초) - 차단 방지용
# ========================================

KST = timezone(timedelta(hours=9))
os.makedirs("data/daily", exist_ok=True)

WEEKDAY_KEYS = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]
DAY_MAP = {
    "MONDAY": "월", "TUESDAY": "화", "WEDNESDAY": "수",
    "THURSDAY": "목", "FRIDAY": "금", "SATURDAY": "토", "SUNDAY": "일",
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Referer": "https://comic.naver.com/webtoon",
}

FIELDNAMES = [
    "titleId", "title", "day", "dayRank", "prevTotalRank",
    "likes", "ratingCount", "comments", "interestDelta",
    "favoriteCount", "latestNo",
]


def load_previous_week_data() -> dict:
    """직전 주간 CSV에서 titleId별 지난주 관심웹툰 수와 회차 번호(latestNo)를 불러옵니다."""
    existing_csvs = sorted(glob.glob("data/webtoon_metrics_*.csv"))
    if not existing_csvs:
        return {}

    prev_map = {}
    with open(existing_csvs[-1], mode="r", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            try:
                prev_map[str(row["titleId"])] = {
                    "favoriteCount": int(row.get("favoriteCount", 0)),
                    "latestNo": int(row.get("latestNo", 0)),
                }
            except (ValueError, KeyError):
                continue
    return prev_map


def get_title_info(session: requests.Session, title_id: int) -> int:
    url = f"https://comic.naver.com/api/article/list/info?titleId={title_id}"
    try:
        res = session.get(url, timeout=10)
        res.raise_for_status()
        return int(res.json().get("favoriteCount", 0))
    except Exception:
        return 0


def get_latest_episode(session: requests.Session, title_id: int) -> tuple[int, int]:
    url = f"https://comic.naver.com/api/article/list?titleId={title_id}&page=1"
    try:
        res = session.get(url, timeout=10)
        res.raise_for_status()
        articles = res.json().get("articleList", [])
        if not articles:
            return 0, 0
        latest = articles[0]
        return int(latest.get("no", 0)), int(latest.get("starScoreCount", 0))
    except Exception:
        return 0, 0


def get_episode_likes(session: requests.Session, title_id: int, no: int) -> int:
    if not no:
        return 0
    url = "https://common.like.naver.com/v1/search/contents"
    try:
        res = session.get(url, params={"q": f"COMIC[{title_id}_{no}]"}, timeout=10)
        res.raise_for_status()
        contents = res.json().get("contents", [])
        if contents and contents[0].get("reactions"):
            for r in contents[0]["reactions"]:
                if r.get("reactionType") == "like":
                    return int(r.get("count", 0))
        return 0
    except Exception:
        return 0


def get_episode_comments(session: requests.Session, title_id: int, no: int) -> int:
    if not no:
        return 0
    url = "https://apis.naver.com/commentBox/cbox/web_naver_list_jsonp.json"
    params = {
        "ticket": "comic", "pool": "cbox3", "lang": "ko", "country": "KR",
        "objectId": f"{title_id}_{no}", "pageSize": 1, "page": 1,
    }
    headers = {**HEADERS, "Referer": f"https://comic.naver.com/webtoon/detail?titleId={title_id}&no={no}"}
    try:
        res = session.get(url, params=params, headers=headers, timeout=10)
        res.raise_for_status()
        text = res.text.strip()
        json_str = text[text.find("(") + 1 : text.rfind(")")]
        data = json.loads(json_str)
        return int(data.get("result", {}).get("count", {}).get("total", 0))
    except Exception:
        return 0


def collect_daily():
    """매일 자정(00:00 KST): 방금 지나간 요일의 '이번 주 신규 연재작'만 수집"""
    now_kst = datetime.now(KST)
    target_eng_day = WEEKDAY_KEYS[(now_kst - timedelta(hours=1)).weekday()]
    kor_day = DAY_MAP[target_eng_day]

    session = requests.Session()
    session.headers.update(HEADERS)
    prev_data = load_previous_week_data()

    res = session.get(
        "https://comic.naver.com/api/webtoon/titlelist/weekday",
        params={"order": ORDER_TYPE},
        timeout=15,
    )
    res.raise_for_status()
    webtoons = res.json().get("titleListMap", {}).get(target_eng_day, [])

    # 휴재작 제외
    active_webtoons = [w for w in webtoons if not w.get("rest", False)]
    if TOP_N_PER_DAY:
        active_webtoons = active_webtoons[:TOP_N_PER_DAY]

    print(f"[{now_kst.strftime('%Y-%m-%d %H:%M KST')}] {kor_day}요웹툰({target_eng_day}) {len(active_webtoons)}개 수집 시작...")

    rows = []
    for rank, item in enumerate(active_webtoons, start=1):
        title_id = item.get("titleId")
        title_name = item.get("titleName", "").strip()

        latest_no, rating_count = get_latest_episode(session, title_id)
        prev_info = prev_data.get(str(title_id))

        # 지난주와 회차 번호가 같으면 이번 주 신규 회차가 없으므로 누적치 혼입 방지를 위해 건너뜀
        if prev_info and prev_info["latestNo"] == latest_no:
            print(f"  - [제외] {title_name}: 이번 주 신규 회차 없음 (회차 {latest_no} 동일)")
            continue

        fav_count = get_title_info(session, title_id)
        likes = get_episode_likes(session, title_id, latest_no)
        comments = get_episode_comments(session, title_id, latest_no)
        time.sleep(REQUEST_DELAY)

        # 관심웹툰은 누적치가 아닌 '1주일 순증가량'만 반영 (첫 주는 기준값이 없으므로 0)
        interest_delta = (fav_count - prev_info["favoriteCount"]) if prev_info else 0
